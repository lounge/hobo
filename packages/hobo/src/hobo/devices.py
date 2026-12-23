"""Connects to the home's devices and gathers the tools the LLM can use.

Each system is kept alike, though each finds out in its own way that it has gone: what is
wrong with it is said through `Home.note` (as it is found out: `PlejdClient.reached`,
`Calendars.on_read`), and what keeps it goes in `Home.jobs`, which Hobo runs for as long as
it does. Not one interface for all: Hue and Plejd are one set of light tools (`Combined`),
and the Bluetooth mesh, the bridge, the speakers and iCloud are each kept as they need.

Hue and the Sonos speakers may come and go while Hobo runs. A bridge that did not answer
at startup, or has been lost since, is connected to again (`_keep_hue`), and the speakers
are looked for again (`_keep_sonos`, `Sonos.look_again`). The tools and the description
the model is given follow what is there (`Home.follow`). The calendar's copy of the coming
week is read again (`Calendars.run`); Plejd keeps its own connection (`_keep_alive`).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from .config import Config, config_dir
from .telegram import Bot
from .timers import Timers
from .tools.base import Tool, reason
from .tools.calendars import WAIT_S, Calendars, ICloud
from .tools.hue import AiohueClient, find_bridge
from .tools.info import Info
from .tools.lights import Combined, LightClient, Lights
from .tools.phone import Phone
from .tools.plejd import PlejdClient, load_site
from .tools.sonos import Sonos, discover

log = logging.getLogger(__name__)

# The longest a Hue bridge is given to answer as it is connected to. One that is there
# answers in a second or two, with all its lights and scenes.
HUE_CONNECT_S = 10.0
# How often a Hue bridge that is set up but not there is tried again: one that did not
# answer at startup, or that has been out of reach for this long. aiohue tries the address
# it had meanwhile, less and less often (up to every ten minutes), and never another:
# this finds one given a new address by DHCP too (`_open_hue`).
HUE_AGAIN_S = 30.0
# How often the Sonos speakers are looked for again, so that one plugged in, woken, or
# given a new address is found without being asked for. A room asked for that no speaker
# known is in is looked for at once (`Sonos._call`).
SONOS_AGAIN_S = 300.0


@dataclass
class Home:
    tools: list[Tool] = field(default_factory=list)
    description: str = ""
    notes: list[str] = field(default_factory=list)  # what is wrong, each "System: ..."
    timers: Timers | None = None  # the pretend home's; the real one's are Hobo's to add
    # The lights and the speakers, real or pretend, for the dashboard to show the
    # state of: nothing is switched through these.
    lights: LightClient | None = None
    music: Sonos | None = None
    # The calendar, whose copy of the coming week the dashboard shows and Hobo keeps
    # (`Calendars.run`). None without [icloud].
    calendar: Calendars | None = None
    # "Send that to my phone", for Hobo to give the camera's pictures to (`build_engine`).
    phone: Phone | None = None
    # Hobo's Telegram bot, which `phone` sends through, for Hobo to take the user's texts
    # from too (`telegram.Chat`, run by `serve`). None without [telegram].
    telegram: Bot | None = None
    # Told when the tools or the description have changed (`follow`): Hobo gives them
    # to the conversations it holds then.
    changed: Callable[[], None] | None = None
    # What keeps the systems that come and go, each with what it does: for Hobo to run
    # for as long as it does (`supervised`). `hobo-cli` is gone too soon to need them.
    jobs: list[tuple[str, Callable[[], Awaitable[None]]]] = field(default_factory=list)
    _clients: list = field(default_factory=list)  # the light systems, to close
    # The light tools and the Sonos tools, made once and offered while there is something
    # for them (`follow`), and the speakers' rooms as they were last asked.
    _lighting: Lights | None = None
    _light_tools: list[Tool] = field(default_factory=list)
    _music_tools: list[Tool] = field(default_factory=list)
    _music_description: str = ""
    _offered: list[Tool] = field(default_factory=list)

    async def close(self) -> None:
        # Each one, even if another fails to close. The bot is not one of `_clients`:
        # that list is the lights' own (`Combined`), which asked it for its lights.
        closing = [*self._clients, *([self.telegram] if self.telegram else [])]
        await asyncio.gather(*(c.close() for c in closing), return_exceptions=True)

    def note(self, system: str, text: str = "") -> bool:
        """Say what is wrong with `system`, in place of what was said of it before, or with
        no text that nothing is now. True if nothing was said of it before."""
        mine = f"{system}:"
        said = any(n.startswith(mine) for n in self.notes)
        self.notes[:] = [n for n in self.notes if not n.startswith(mine)]
        if text:
            self.notes.append(f"{mine} {text}")
        return not said

    def follow(self) -> None:
        """Offer the model the light tools while a light system has lights, the Sonos tools
        while a speaker is known, and the description of those. In front, where they always
        were, and the other tools after them as they are: Hobo adds its own there
        (`build_engine`).

        Nothing is changed, nor anyone told, unless what is there has: the model server
        keeps the prompt cached from its start, and each change costs a command the time
        to read it all again."""
        offered, parts = [], []
        if self._lighting and self._lighting.client.targets():
            offered += self._light_tools
            parts.append(self._lighting.describe())
        if self.music and self.music.speakers:
            offered += self._music_tools
            parts.append(self._music_description)
        description = "\n".join(parts)
        if offered == self._offered and description == self.description:
            return
        before = {id(t) for t in self._offered}
        self.tools = offered + [t for t in self.tools if id(t) not in before]
        self._offered, self.description = offered, description
        if self.changed:
            self.changed()

    async def _speakers_looked_for(self) -> None:
        """The speakers have been looked for again (`Sonos.look_again`): their rooms, as
        they are called now. Asked in a thread, as SoCo may ask each speaker."""
        assert self.music is not None
        described = await asyncio.to_thread(self.music.describe)
        if described != self._music_description:
            log.info("%s", described.splitlines()[0])
        self._music_description = described
        self.note("Sonos")
        self.follow()


async def _open_hue(cfg: Config, hue: AiohueClient) -> None:
    """Connect `hue` to the bridge: where it last answered, or failing that where mDNS
    finds it now."""
    host = hue.host or cfg.hue.host
    try:
        await asyncio.wait_for(hue.open(host, cfg.hue.app_key), HUE_CONNECT_S)
    except Exception:
        # The bridge gets its address by DHCP; look it up again before giving up.
        found = await find_bridge(cfg.hue.bridge_id) if cfg.hue.bridge_id else None
        if not found or found == host:
            raise
        log.warning("Hue bridge moved from %s to %s", host, found)
        await asyncio.wait_for(hue.open(found, cfg.hue.app_key), HUE_CONNECT_S)


async def _keep_hue(cfg: Config, hue: AiohueClient, home: Home) -> None:
    while True:
        await asyncio.sleep(HUE_AGAIN_S)
        await _look_at_hue(cfg, hue, home)


async def _look_at_hue(cfg: Config, hue: AiohueClient, home: Home) -> None:
    """Connect to the bridge if it has not answered, or not for a while, and offer the
    model what it has: its lights and scenes once it first answers, and its rooms and
    scenes as they are after a change made in the Hue app."""
    if hue.away_for() > HUE_AGAIN_S:
        try:
            await _open_hue(cfg, hue)
        except Exception as e:  # noqa: BLE001 - tried again in a while
            said = (f"could not connect ({reason(e)}); it is tried again "
                    f"every {HUE_AGAIN_S:.0f} s.")
            if home.note("Hue", said):  # said when it is lost, not each time it is tried
                log.warning("Hue: %s", said)
        else:
            log.info("Hue bridge connected at %s", hue.host)
            home.note("Hue")
    home.follow()


async def _keep_sonos(sonos: Sonos) -> None:
    while True:
        await asyncio.sleep(SONOS_AGAIN_S)
        await sonos.look_again()


async def connect_home(cfg: Config) -> Home:
    home = Home()
    systems: dict[str, object] = {}  # light systems set up, whether or not they answer

    async def hue() -> None:
        if not cfg.hue.app_key:
            home.notes.append("Hue: not paired yet, run `uv run hobo-hue-setup`.")
            return
        client = systems["hue"] = AiohueClient()
        # Kept whether it answers now or not: one that does may be lost later.
        home.jobs.append(("keeping the Hue bridge connected",
                          lambda: _keep_hue(cfg, client, home)))
        try:
            await _open_hue(cfg, client)
        except Exception as e:  # noqa: BLE001 - any failure means: carry on without Hue
            home.notes.append(f"Hue: could not connect ({reason(e)}).")

    async def plejd() -> None:
        try:
            site = load_site(config_dir())
        except (OSError, ValueError) as e:  # e.g. cut off half-way: carry on without Plejd
            home.note("Plejd", f"the saved site cannot be read ({e}); run `uv run "
                               "hobo-plejd-setup` again.")
            return
        if not site:
            return  # not set up; `uv run hobo-plejd-setup` does that
        try:
            client = systems["plejd"] = await PlejdClient.connect(site)
        except Exception as e:  # noqa: BLE001 - carry on without Plejd
            home.note("Plejd", f"could not start ({reason(e)}).")
            return
        # Said again as the keep-alive finds them lost or back: the note of "not in range"
        # at startup stayed on the dashboard after it connected.
        client.reached = lambda trouble: home.note("Plejd", trouble)
        if not client.connected:  # its lights stay known, and it keeps trying
            home.note("Plejd", "no device in Bluetooth range yet.")

    async def sonos() -> None:
        # Sonos has nothing to set up: the speakers are looked for whatever is found now,
        # and again later.
        try:
            s = await Sonos.connect(cfg.music)
        except Exception as e:  # noqa: BLE001 - carry on without Sonos for now
            home.notes.append(f"Sonos: could not connect ({reason(e)}).")
            s = Sonos([], links=cfg.music, find_speakers=discover)
        else:
            if not s.speakers:
                home.notes.append("Sonos: no speakers found.")
        home.music = s
        home._music_tools = s.tools()
        s.found = home._speakers_looked_for
        home.jobs.append(("looking for the Sonos speakers", lambda: _keep_sonos(s)))
        if s.speakers:
            home._music_description = await asyncio.to_thread(s.describe)

    async def calendar() -> None:
        icloud = cfg.icloud
        if not icloud.configured:
            return
        home.calendar = Calendars(ICloud(icloud.user, icloud.password), icloud,
                                  clock=cfg.timers.clock)
        # Said again at each read: a failure at startup stayed after the calendar was read.
        home.calendar.on_read = lambda failed: home.note("Calendar", failed)
        home.jobs.append(("reading the calendar", home.calendar.run))
        # Read once now, for the dashboard and to say at the start what is wrong. The tools
        # are there whatever came of it: they ask again, as `run` does.
        try:
            await asyncio.wait_for(home.calendar.refresh(), 2 * WAIT_S)
        except TimeoutError:
            home.note("Calendar", "iCloud did not answer in time; it is asked again in the "
                                  "background.")

    await asyncio.gather(hue(), plejd(), sonos(), calendar())
    home._clients = [systems[name] for name in ("hue", "plejd") if name in systems]
    if home._clients:
        home.lights = Combined(home._clients)
        home._lighting = Lights(home.lights)
        home._light_tools = home._lighting.tools()
    # Last, after the tools that act on the home: those are what is asked for most.
    if not cfg.weather.configured:
        home.notes.append("Weather: set latitude and longitude under [weather] in the config.")
    info = Info(cfg.weather, cfg.news)
    home.tools += info.tools()
    if home.calendar:
        home.tools += home.calendar.tools()
    if not cfg.icloud.configured:
        home.notes.append("iCloud: run `uv run hobo-icloud-setup` for the calendar.")
    if cfg.telegram.configured:
        home.telegram = Bot(cfg.telegram.token)
        home.phone = Phone(cfg.telegram.user, send=home.telegram.send, link=info.read_last)
        home.tools += home.phone.tools()
    else:
        home.notes.append("Telegram: run `uv run hobo-telegram-setup` to write to Hobo from "
                          "the phone, and for sending to it.")
    home.follow()  # the lights and the speakers that answered, in front
    return home


def fake_home() -> tuple[Home, list]:
    """A pretend home that records actions instead of performing them."""
    from .fakes import (
        FAVORITES,
        FakeHue,
        FakeSpotify,
        fake_calendars,
        fake_info,
        fake_intercom,
        fake_phone,
        fake_sonos,
        fake_timers,
        fake_vision,
    )

    hue = FakeHue()
    # As a real home has them, behind `Combined`: what it does to them is tried here too.
    systems = Combined([hue])
    lights = Lights(systems)
    sonos = fake_sonos(hue.log, FAVORITES, spotify=FakeSpotify())
    description = f"{lights.describe()}\n{sonos.describe()}"
    timers, timer_tools = fake_timers(hue.log)
    info, info_tools = fake_info(hue.log)
    calendar, calendar_tools = fake_calendars(hue.log)
    phone, phone_tools = fake_phone(hue.log, info.read_last)
    vision, vision_tools = fake_vision(hue.log)
    phone.pictures = vision.taken
    # In the order a real home has them, the timers aside: Hobo adds those after.
    tools = (lights.tools() + sonos.tools() + info_tools + calendar_tools + phone_tools
             + timer_tools + vision_tools + fake_intercom(hue.log))
    return Home(tools=tools, description=description, timers=timers, lights=systems,
                music=sonos, calendar=calendar, phone=phone,
                jobs=[("reading the calendar", calendar.run)]), hue.log
