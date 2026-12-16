"""Connects to the home's devices and gathers the tools the LLM can use."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from .config import Config
from .tools.base import Tool
from .tools.hue import AiohueClient, Hue, find_bridge
from .tools.sonos import Sonos

log = logging.getLogger(__name__)


@dataclass
class Home:
    tools: list[Tool] = field(default_factory=list)
    description: str = ""
    notes: list[str] = field(default_factory=list)  # what could not be connected
    _hue_client: AiohueClient | None = None

    async def close(self) -> None:
        if self._hue_client:
            await self._hue_client.close()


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

    async def hue() -> None:
        if not cfg.hue.app_key:
            home.notes.append("Hue: not paired yet, run `uv run brain-hue-pair`.")
            return
        try:
            home._hue_client = await _connect_hue(cfg)
        except Exception as e:  # noqa: BLE001 - any failure means: carry on without Hue
            home.notes.append(f"Hue: could not connect ({e}).")
            return
        h = Hue(home._hue_client)
        home.tools += h.tools()
        parts.append(h.describe())

    async def sonos() -> None:
        s = await Sonos.connect(cfg.music)
        if not s.speakers:
            home.notes.append("Sonos: no speakers found.")
            return
        home.tools += s.tools()
        parts.append(s.describe())

    await asyncio.gather(hue(), sonos())
    home.description = "\n".join(parts)
    return home


def fake_home() -> tuple[Home, list]:
    """A pretend home that records actions instead of performing them."""
    from .fakes import FAVORITES, FakeHue, FakeSpotify, fake_favorite, fake_speakers

    fake_hue = FakeHue()
    log = fake_hue.log
    h = Hue(fake_hue)
    def add_tracks(speaker, ids: list[str]) -> None:
        log.append(("queue", speaker.player_name, ids[0], len(ids)))

    s = Sonos(fake_speakers(log), [fake_favorite(t) for t in FAVORITES],
              spotify=FakeSpotify(), add_tracks=add_tracks, background=False)
    return Home(tools=h.tools() + s.tools(), description=f"{h.describe()}\n{s.describe()}"), log
