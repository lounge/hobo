"""Connects to the home's devices and gathers the tools the LLM can use."""

from __future__ import annotations

import asyncio
import logging
import sys
from dataclasses import dataclass, field

from .config import Config, config_dir
from .timers import Timers
from .tools.base import Tool
from .tools.calendars import WAIT_S, Calendars, ICloud
from .tools.hue import AiohueClient, find_bridge
from .tools.info import Info
from .tools.lights import Combined, LightClient, Lights
from .tools.messages import Phone
from .tools.plejd import PlejdClient, load_site
from .tools.sonos import Sonos

log = logging.getLogger(__name__)


@dataclass
class Home:
    tools: list[Tool] = field(default_factory=list)
    description: str = ""
    notes: list[str] = field(default_factory=list)  # what could not be connected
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
    _clients: list = field(default_factory=list)  # connections to close

    async def close(self) -> None:
        # Each one, even if another fails to close.
        await asyncio.gather(*(c.close() for c in self._clients), return_exceptions=True)


async def _connect_hue(cfg: Config) -> AiohueClient:
    try:
        return await asyncio.wait_for(AiohueClient.connect(cfg.hue.host, cfg.hue.app_key), 10)
    except Exception:
        # The bridge gets its address by DHCP; look it up again before giving up.
        host = await find_bridge(cfg.hue.bridge_id) if cfg.hue.bridge_id else None
        if not host or host == cfg.hue.host:
            raise
        log.warning("Hue bridge moved from %s to %s", cfg.hue.host, host)
        return await asyncio.wait_for(AiohueClient.connect(host, cfg.hue.app_key), 10)


async def connect_home(cfg: Config) -> Home:
    home = Home()
    parts: list[str] = []
    systems: dict[str, object] = {}  # light systems that could be reached

    async def hue() -> None:
        if not cfg.hue.app_key:
            home.notes.append("Hue: not paired yet, run `uv run hobo-hue-setup`.")
            return
        try:
            systems["hue"] = await _connect_hue(cfg)
        except Exception as e:  # noqa: BLE001 - any failure means: carry on without Hue
            home.notes.append(f"Hue: could not connect ({e}).")

    async def plejd() -> None:
        try:
            site = load_site(config_dir())
        except (OSError, ValueError) as e:  # e.g. cut off half-way: carry on without Plejd
            home.notes.append(f"Plejd: the saved site cannot be read ({e}); "
                              "run `uv run hobo-plejd-setup` again.")
            return
        if not site:
            return  # not set up; `uv run hobo-plejd-setup` does that
        try:
            client = systems["plejd"] = await PlejdClient.connect(site)
        except Exception as e:  # noqa: BLE001 - carry on without Plejd
            home.notes.append(f"Plejd: could not start ({str(e) or type(e).__name__}).")
            return
        if not client.connected:  # its lights stay known, and it keeps trying
            home.notes.append("Plejd: no device in Bluetooth range yet.")

    async def sonos() -> None:
        try:
            s = await Sonos.connect(cfg.music)
        except Exception as e:  # noqa: BLE001 - carry on without Sonos
            home.notes.append(f"Sonos: could not connect ({str(e) or type(e).__name__}).")
            return
        if not s.speakers:
            home.notes.append("Sonos: no speakers found.")
            return
        home.music = s
        home.tools += s.tools()
        parts.append(s.describe())

    async def calendar() -> None:
        icloud = cfg.icloud
        if not icloud.configured:
            return
        home.calendar = Calendars(ICloud(icloud.user, icloud.password), icloud,
                                  clock=cfg.timers.clock)
        # Read once now, for the dashboard and to say at the start what is wrong. The tools
        # are there whatever came of it: they ask again, as `run` does.
        try:
            await asyncio.wait_for(home.calendar.refresh(), 2 * WAIT_S)
        except TimeoutError:
            home.notes.append("Calendar: iCloud did not answer in time; it is asked again "
                              "in the background.")
            return
        if home.calendar.failed:
            home.notes.append(f"Calendar: {home.calendar.failed}")

    await asyncio.gather(hue(), plejd(), sonos(), calendar())
    home._clients = [systems[name] for name in ("hue", "plejd") if name in systems]
    if home._clients:
        home.lights = Combined(home._clients)
        lights = Lights(home.lights)
        home.tools = lights.tools() + home.tools
        parts.insert(0, lights.describe())
    home.description = "\n".join(parts)
    # Last, after the tools that act on the home: those are what is asked for most.
    if not cfg.weather.configured:
        home.notes.append("Weather: set latitude and longitude under [weather] in the config.")
    info = Info(cfg.weather, cfg.news)
    home.tools += info.tools()
    if home.calendar:
        home.tools += home.calendar.tools()
    if not cfg.icloud.configured and not cfg.icloud.phone:
        home.notes.append("iCloud: run `uv run hobo-icloud-setup` for the calendar, and for "
                          "sending to the phone.")
    if cfg.icloud.phone:
        if sys.platform == "darwin":
            home.phone = Phone(cfg.icloud.phone, link=info.read_last)
            home.tools += home.phone.tools()
        else:
            home.notes.append("Phone: sending to it takes Messages, on a Mac.")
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
                music=sonos, calendar=calendar, phone=phone), hue.log
