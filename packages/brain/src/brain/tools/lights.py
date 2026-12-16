"""The light tools, and what a light system has to offer for them to work on it."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol

from .base import Tool, ToolError, match_name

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
WHITES: dict[str, int] = {"warm": 400, "neutral": 285, "cool": 200, "daylight": 160}


UNDO_DEPTH = 10


@dataclass(frozen=True)
class Target:
    """Something that can be switched: a single light, a room, a zone, or the whole home."""

    name: str
    kind: str  # "light" | "room" | "zone" | "home"
    id: str  # light id, or grouped_light id for groups
    room: str = ""  # for a light: the room it is in, which tells same-named lights apart


@dataclass(frozen=True)
class Scene:
    name: str
    group: str  # room or zone name
    id: str


@dataclass(frozen=True)
class LightState:
    name: str
    on: bool | None  # None: the light cannot be reached, so its state is not known
    brightness: int | None


class Unsupported(ToolError):
    """The lights asked cannot do this at all, such as a colour on a plain dimmer."""


class LightClient(Protocol):
    """One light system. `Lights` offers the tools on top of it."""

    def targets(self) -> list[Target]: ...
    def scenes(self) -> list[Scene]: ...
    def states(self, target: Target) -> list[LightState]: ...
    async def set_state(self, target: Target, **state) -> None: ...
    async def recall_scene(self, scene: Scene) -> None: ...
    def snapshot(self, target: Target) -> list:
        """The current state of every light in the target, for `restore`."""
    async def restore(self, snapshot: list) -> None: ...


def _key(target: Target) -> tuple[str, str, str]:
    if target.kind == "home":
        return "home", "", ""
    return target.kind, target.name.casefold().strip(), target.room.casefold().strip()


class Combined:
    """Several light systems seen as one. Rooms and lights that share a name act together."""

    def __init__(self, clients: list[LightClient]) -> None:
        self.clients = clients

    def _parts(self, target: Target) -> list[tuple[LightClient, Target]]:
        key = _key(target)
        return [(c, t) for c in self.clients for t in c.targets() if _key(t) == key]

    def targets(self) -> list[Target]:
        merged: dict[tuple[str, str], Target] = {}
        for client in self.clients:
            for t in client.targets():
                merged.setdefault(_key(t), t)
        return list(merged.values())

    def scenes(self) -> list[Scene]:
        return [s for c in self.clients for s in c.scenes()]

    def states(self, target: Target) -> list[LightState]:
        return [s for c, t in self._parts(target) for s in c.states(t)]

    async def set_state(self, target: Target, **state) -> None:
        results = await asyncio.gather(
            *(c.set_state(t, **state) for c, t in self._parts(target)), return_exceptions=True
        )
        errors = [r for r in results if isinstance(r, BaseException)]
        # A system that cannot do this is skipped when another one can, so "make the
        # kitchen red" still works there. A real failure is always reported.
        real = [e for e in errors if not isinstance(e, Unsupported)]
        if real:
            raise real[0]
        if errors and len(errors) == len(results):
            raise errors[0]

    async def recall_scene(self, scene: Scene) -> None:
        for client in self.clients:
            if scene in client.scenes():
                return await client.recall_scene(scene)
        raise ToolError(f"The scene {scene.name} no longer exists.")

    def snapshot(self, target: Target) -> list:
        return [(c, c.snapshot(t)) for c, t in self._parts(target)]

    async def restore(self, snapshot: list) -> None:
        await asyncio.gather(*(c.restore(s) for c, s in snapshot))


class Lights:
    """The light tools offered to the LLM."""

    def __init__(self, client: LightClient) -> None:
        self.client = client
        self._undo: list[tuple[str, list]] = []  # (what was changed, lights before)

    def _remember(self, target: Target, before: list) -> None:
        """Note how the lights were, once a change has really been made."""
        self._undo.append((target.name, before))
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
        if found and found.kind == "light":
            rooms = sorted(t.room for t in targets
                           if t.kind == "light" and t.name.casefold() == found.name.casefold())
            if len(rooms) > 1:  # the room has to be said, or the wrong one gets switched
                found = self._light_in_room(name, targets)
                if not found:
                    raise ToolError(f"There is a light called '{name}' in each of "
                                    f"{', '.join(rooms)}. Which room?", final=True)
        found = found or self._light_in_room(name, targets)
        if not found:
            known = ", ".join(sorted({t.name for t in targets}))
            raise ToolError(f"No light or room called '{name}'. Known names: {known}")
        return found

    def _light_in_room(self, name: str, targets: list[Target]) -> Target | None:
        """'Kitchen Roof' is the light called Roof in the room called Kitchen."""
        said = name.lower()
        for room in targets:
            if room.kind != "room" or room.name.lower() not in said:
                continue
            rest = said.replace(room.name.lower(), " ").strip()
            lights = [t for t in targets
                      if t.kind == "light" and t.room.casefold() == room.name.casefold()]
            if rest and (found := match_name(rest, lights, lambda t: t.name)):
                return found
        return None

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
        before = self.client.snapshot(t)
        await self.client.set_state(t, **state)
        self._remember(t, before)
        done = [f"{k}={v}" for k, v in (("on", on), ("brightness", brightness), ("color", color))
                if v is not None]
        return f"OK: {t.name} ({t.kind}) {' '.join(done)}"

    async def activate_scene(self, scene: str, room: str | None = None) -> str:
        scenes = self.client.scenes()
        if room:
            in_room = match_name(room, scenes, lambda s: s.group)
            if not in_room:
                known = ", ".join(sorted({s.group for s in scenes}))
                raise ToolError(f"'{room}' has no scenes. Rooms with scenes: {known}")
            scenes = [s for s in scenes if s.group == in_room.group]
        found = match_name(scene, scenes, lambda s: s.name)
        if not found:
            known = ", ".join(sorted({s.name for s in scenes}))
            raise ToolError(f"No scene called '{scene}'. Known scenes: {known}")
        group = next((t for t in self.client.targets()
                      if t.kind in ("room", "zone") and t.name == found.group), None)
        before = self.client.snapshot(group) if group else None
        await self.client.recall_scene(found)
        if group:
            self._remember(group, before)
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
            f"{s.name}: "
            + ("UNKNOWN, it cannot be reached right now" if s.on is None
               else "on" if s.on else "off")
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
        # Listed by room, so "the kitchen ceiling lamp" is looked for in the kitchen.
        by_room: dict[str, list[str]] = {}
        for t in targets:
            if t.kind == "light":
                by_room.setdefault(t.room, []).append(t.name)
        for room, names in sorted(by_room.items(), key=lambda item: (not item[0], item[0])):
            lines.append(f"Individual lights in {room or 'no room'}: {', '.join(sorted(names))}")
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
                            "enum": [*COLORS, *WHITES],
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
