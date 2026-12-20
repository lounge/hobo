"""Connects to the home's devices and gathers the tools the LLM can use."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from .config import Config, config_dir
from .timers import Timers
from .tools.base import Tool
from .tools.hue import AiohueClient, find_bridge
from .tools.info import Info
from .tools.lights import Combined, LightClient, Lights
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

    await asyncio.gather(hue(), plejd(), sonos())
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
    home.tools += Info(cfg.weather, cfg.news).tools()
    return home


def fake_home() -> tuple[Home, list]:
    """A pretend home that records actions instead of performing them."""
    from .fakes import (
        FAVORITES,
        FakeHue,
        FakeSpotify,
        fake_info,
        fake_intercom,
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
    tools = (lights.tools() + sonos.tools() + fake_info(hue.log) + timer_tools
             + fake_vision(hue.log) + fake_intercom(hue.log))
    return Home(tools=tools, description=description, timers=timers, lights=systems,
                music=sonos), hue.log
