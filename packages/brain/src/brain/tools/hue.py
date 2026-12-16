"""Philips Hue control over the bridge's local API v2."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Protocol

from .base import Tool, ToolError, match_name

log = logging.getLogger(__name__)

# CIE xy coordinates for colour names the LLM may pass.
COLORS: dict[str, tuple[float, float]] = {
    "red": (0.675, 0.322),
    "orange": (0.58, 0.39),
    "yellow": (0.48, 0.47),
    "green": (0.25, 0.65),
    "cyan": (0.17, 0.34),
    "blue": (0.153, 0.06),
    "purple": (0.25, 0.1),
    "pink": (0.42, 0.2),
    "magenta": (0.38, 0.16),
    "white": (0.3227, 0.329),
}
# Colour temperatures in mirek (lower is cooler).
WHITES: dict[str, int] = {"warm": 400, "warm white": 400, "neutral": 285, "cool": 200,
                          "cool white": 200, "daylight": 160}


UNDO_DEPTH = 10


@dataclass(frozen=True)
class Target:
    """Something that can be switched: a single light, a room, a zone, or the whole home."""

    name: str
    kind: str  # "light" | "room" | "zone" | "home"
    id: str  # light id, or grouped_light id for groups


@dataclass(frozen=True)
class Scene:
    name: str
    group: str  # room or zone name
    id: str


@dataclass(frozen=True)
class LightState:
    name: str
    on: bool
    brightness: int | None


class HueClient(Protocol):
    def targets(self) -> list[Target]: ...
    def scenes(self) -> list[Scene]: ...
    def states(self, target: Target) -> list[LightState]: ...
    async def set_state(self, target: Target, **state) -> None: ...
    async def recall_scene(self, scene: Scene) -> None: ...
    def snapshot(self, target: Target) -> list:
        """The current state of every light in the target, for `restore`."""
    async def restore(self, snapshot: list) -> None: ...


class AiohueClient:
    """HueClient backed by a live bridge. State is kept fresh by the bridge's event stream."""

    def __init__(self, bridge) -> None:
        self._b = bridge

    @classmethod
    async def connect(cls, host: str, app_key: str) -> AiohueClient:
        from aiohue.v2 import HueBridgeV2

        bridge = HueBridgeV2(host, app_key)
        await bridge.initialize()
        return cls(bridge)

    async def close(self) -> None:
        await self._b.close()

    def targets(self) -> list[Target]:
        b = self._b
        out = [Target(light.metadata.name, "light", light.id) for light in b.lights]
        for kind, ctrl in (("room", b.groups.room), ("zone", b.groups.zone)):
            for group in ctrl:
                if gl := group.grouped_light:
                    out.append(Target(group.metadata.name, kind, gl))
        for gl in b.groups.grouped_light:
            if gl.owner.rtype.value == "bridge_home":
                out.append(Target("all", "home", gl.id))
        return out

    def scenes(self) -> list[Scene]:
        b = self._b
        names = {g.id: g.metadata.name for ctrl in (b.groups.room, b.groups.zone) for g in ctrl}
        return [
            Scene(s.metadata.name, names.get(s.group.rid, ""), s.id) for s in b.scenes.scene
        ]

    def _lights(self, target: Target) -> list:
        b = self._b
        if target.kind == "light":
            return [b.lights[target.id]]
        if target.kind == "home":
            return list(b.lights)
        for ctrl in (b.groups.room, b.groups.zone):
            for group in ctrl:
                if group.grouped_light == target.id:
                    return ctrl.get_lights(group.id)
        return []

    def states(self, target: Target) -> list[LightState]:
        return [
            LightState(
                light.metadata.name,
                light.on.on,
                round(light.dimming.brightness) if light.dimming else None,
            )
            for light in self._lights(target)
        ]

    async def set_state(self, target: Target, **state) -> None:
        if target.kind == "light":
            await self._b.lights.set_state(target.id, **state)
        else:
            await self._b.groups.grouped_light.set_state(target.id, **state)

    async def recall_scene(self, scene: Scene) -> None:
        await self._b.scenes.scene.recall(scene.id)

    def snapshot(self, target: Target) -> list:
        out = []
        for light in self._lights(target):
            state: dict = {"on": light.on.on}
            if light.on.on:
                if light.dimming:
                    state["brightness"] = light.dimming.brightness
                ct = light.color_temperature
                if ct and ct.mirek_valid and ct.mirek:
                    state["color_temp"] = ct.mirek  # the light is showing a white
                elif light.color:
                    state["color_xy"] = (light.color.xy.x, light.color.xy.y)
            out.append((light.id, state))
        return out

    async def restore(self, snapshot: list) -> None:
        await asyncio.gather(*(self._b.lights.set_state(id, **state) for id, state in snapshot))


class Hue:
    """The Hue tools offered to the LLM."""

    def __init__(self, client: HueClient) -> None:
        self.client = client
        self._undo: list[tuple[str, list]] = []  # (what was changed, lights before)

    def _remember(self, target: Target) -> None:
        self._undo.append((target.name, self.client.snapshot(target)))
        del self._undo[:-UNDO_DEPTH]

    def _target(self, name: str) -> Target:
        targets = self.client.targets()
        if name.lower().strip() in ("all", "everything", "all lights", "home", "house"):
            for t in targets:
                if t.kind == "home":
                    return t
        # Prefer rooms and zones over a single light with a similar name.
        order = {"room": 0, "zone": 1, "home": 2, "light": 3}
        found = match_name(name, sorted(targets, key=lambda t: order[t.kind]), lambda t: t.name)
        if not found:
            known = ", ".join(sorted({t.name for t in targets}))
            raise ToolError(f"No light or room called '{name}'. Known names: {known}")
        return found

    async def set_lights(
        self,
        target: str,
        on: bool | None = None,
        brightness: int | None = None,
        color: str | None = None,
    ) -> str:
        t = self._target(target)
        state: dict = {}
        if brightness is not None:
            brightness = max(0, min(100, int(brightness)))
            if brightness == 0:
                on = False
            else:
                state["brightness"] = float(brightness)
                on = True if on is None else on
        if color:
            c = color.lower().strip()
            if c in WHITES:
                state["color_temp"] = WHITES[c]
            elif c in COLORS:
                state["color_xy"] = COLORS[c]
            else:
                raise ToolError(
                    f"Unknown colour '{color}'. Use one of: {', '.join([*COLORS, *WHITES])}"
                )
            on = True if on is None else on
        if on is not None:
            state["on"] = on
        if not state:
            raise ToolError("Nothing to change: give on, brightness or color.")
        self._remember(t)
        await self.client.set_state(t, **state)
        done = [f"{k}={v}" for k, v in (("on", on), ("brightness", brightness), ("color", color))
                if v is not None]
        return f"OK: {t.name} ({t.kind}) {' '.join(done)}"

    async def activate_scene(self, scene: str, room: str | None = None) -> str:
        scenes = self.client.scenes()
        if room:
            group = match_name(room, scenes, lambda s: s.group)
            scenes = [s for s in scenes if group and s.group == group.group] or scenes
        found = match_name(scene, scenes, lambda s: s.name)
        if not found:
            known = ", ".join(sorted({s.name for s in scenes}))
            raise ToolError(f"No scene called '{scene}'. Known scenes: {known}")
        group = next((t for t in self.client.targets()
                      if t.kind in ("room", "zone") and t.name == found.group), None)
        if group:
            self._remember(group)
        await self.client.recall_scene(found)
        return f"OK: scene {found.name} in {found.group}"

    async def undo_lights(self) -> str:
        if not self._undo:
            raise ToolError("There is no earlier light change to undo.")
        name, snapshot = self._undo.pop()
        await self.client.restore(snapshot)
        return f"OK: {name} restored to how it was before the last change"

    async def get_lights(self, target: str = "all") -> str:
        t = self._target(target)
        states = self.client.states(t)
        if not states:
            return f"{t.name} has no lights."
        return "; ".join(
            f"{s.name}: {'on' if s.on else 'off'}"
            + (f" {s.brightness}%" if s.on and s.brightness is not None else "")
            for s in states
        )

    def describe(self) -> str:
        """Names for the system prompt, so the LLM picks real rooms and scenes."""
        targets = self.client.targets()
        by_kind = lambda k: ", ".join(sorted(t.name for t in targets if t.kind == k))
        scenes: dict[str, list[str]] = {}
        for s in self.client.scenes():
            scenes.setdefault(s.group, []).append(s.name)
        lines = [f"Light rooms: {by_kind('room')}"]
        if by_kind("zone"):
            lines.append(f"Light zones: {by_kind('zone')}")
        lines.append(f"Individual lights: {by_kind('light')}")
        for group, names in sorted(scenes.items()):
            lines.append(f"Scenes in {group}: {', '.join(sorted(names))}")
        return "\n".join(lines)

    def tools(self) -> list[Tool]:
        return [
            Tool(
                "set_lights",
                "Turn lights on or off, dim them, or change colour. "
                "Target is a room, zone or light name, or 'all'.",
                {
                    "type": "object",
                    "properties": {
                        "target": {"type": "string"},
                        "on": {"type": "boolean"},
                        "brightness": {"type": "integer", "description": "0-100 percent"},
                        "color": {
                            "type": "string",
                            "enum": [*COLORS, "warm", "neutral", "cool", "daylight"],
                        },
                    },
                    "required": ["target"],
                },
                self.set_lights,
            ),
            Tool(
                "activate_scene",
                "Activate a saved light scene by name.",
                {
                    "type": "object",
                    "properties": {
                        "scene": {"type": "string"},
                        "room": {"type": "string", "description": "Room the scene belongs to"},
                    },
                    "required": ["scene"],
                },
                self.activate_scene,
            ),
            Tool(
                "undo_lights",
                "Undo the most recent light change, putting the lights back as they were "
                "before it. Use for 'undo', 'reset', 'change it back', 'as it was'.",
                {"type": "object", "properties": {}},
                self.undo_lights,
            ),
            Tool(
                "get_lights",
                "Report which lights are on and how bright, for a room, zone, light or 'all'.",
                {"type": "object", "properties": {"target": {"type": "string"}}},
                self.get_lights,
            ),
        ]


async def find_bridge(bridge_id: str, timeout: float = 4.0) -> str | None:
    """Locate the bridge on the LAN by mDNS, for when its DHCP address has changed."""
    from zeroconf import ServiceStateChange
    from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

    want = bridge_id.lower()
    found: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    tasks: set[asyncio.Task] = set()

    async def resolve(zc, service_type: str, name: str) -> None:
        info = AsyncServiceInfo(service_type, name)
        if not await info.async_request(zc, 2000):
            return
        props = {k.decode(): (v or b"").decode() for k, v in info.properties.items()}
        addresses = info.parsed_addresses()
        if addresses and (not want or props.get("bridgeid", "").lower() == want) and not found.done():
            found.set_result(addresses[0])

    def on_change(zeroconf, service_type, name, state_change) -> None:
        if state_change is ServiceStateChange.Added:
            task = asyncio.ensure_future(resolve(zeroconf, service_type, name))
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    azc = AsyncZeroconf()
    browser = AsyncServiceBrowser(azc.zeroconf, "_hue._tcp.local.", handlers=[on_change])
    try:
        return await asyncio.wait_for(found, timeout)
    except TimeoutError:
        return None
    finally:
        await browser.async_cancel()
        await azc.async_close()
