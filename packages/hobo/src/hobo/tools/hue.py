"""Philips Hue control over the bridge's local API v2."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable

from .base import ToolError
from .lights import LightState, Scene, Target

# How long the bridge's event stream may be gone before the bridge is taken to be away.
# aiohue connects it again 2 s after it drops, and 4 s after that: a bridge not back by
# then is away, and a command is refused at once, not left to wait on a connection that
# fails only after half a minute.
AWAY_AFTER_S = 10.0
# The longest a command waits for the bridge's answer. One that answers does in well under
# a second, every light at once too; aiohttp would wait five minutes for one that does not.
ANSWER_WITHIN_S = 10.0
AWAY = "The Hue bridge could NOT be reached, so its lights were not changed."
NO_ANSWER = "The Hue bridge did NOT answer: its lights may not have changed."
UNPAIRED = ("The Hue bridge no longer takes Hobo's key, so its lights were not changed: it "
            "is to be paired again with hobo-hue-setup.")
BUSY = "The Hue bridge was too busy to answer, so its lights were not changed."


class AiohueClient:
    """A LightClient backed by a live bridge. State is kept fresh by the bridge's event stream.

    Made before the bridge has answered, it has no lights until it does (`open`), and
    is connected again in the same way when the bridge has been lost for a while
    (`devices._keep_hue`). Its lights stay known meanwhile, as Plejd's do: asked for,
    they are said to be out of reach, not unknown to the home.
    """

    def __init__(self, bridge=None) -> None:
        self._b = bridge
        self.host = ""  # where the bridge last answered
        self._lost_at: float | None = None  # when its event stream dropped, if it has

    async def open(self, host: str, app_key: str) -> None:
        """Connect to the bridge at `host`, in place of the connection before, if there is
        one: to a bridge lost for a while, or found at another address."""
        from aiohue.v2 import HueBridgeV2
        from aiohue.v2.controllers.events import EventType

        bridge = HueBridgeV2(host, app_key)
        try:
            await bridge.initialize()
        except BaseException:  # also a timeout's cancellation: do not leave its session open
            await bridge.close()
            raise
        old, self._b, self._lost_at, self.host = self._b, bridge, None, host
        bridge.events.subscribe(lambda kind, _: self._linked(bridge, kind),
                                (EventType.CONNECTED, EventType.RECONNECTED,
                                 EventType.DISCONNECTED))
        if old is not None:
            await old.close()

    def _linked(self, bridge, kind) -> None:
        """The event stream dropped, or is back. aiohue connects it again by itself, and it
        is how the bridge is known to be there: each change is sent on it."""
        from aiohue.v2.controllers.events import EventType

        if bridge is not self._b:
            return  # of a connection replaced since
        if kind is not EventType.DISCONNECTED:
            self._lost_at = None
        elif self._lost_at is None:  # said again after each try that fails
            self._lost_at = time.monotonic()

    def away_for(self) -> float:
        """How long the bridge has been out of reach, in seconds: 0 while it is there, and
        for ever until it has first answered."""
        if self._b is None:
            return math.inf
        return 0.0 if self._lost_at is None else time.monotonic() - self._lost_at

    @property
    def reachable(self) -> bool:
        """Whether a command is sent: the bridge has answered, and its event stream has not
        been gone for longer than aiohue takes to get it back (`AWAY_AFTER_S`)."""
        return self._b is not None and (
            self._lost_at is None or time.monotonic() - self._lost_at < AWAY_AFTER_S)

    async def close(self) -> None:
        if self._b is not None:
            await self._b.close()

    async def _send(self, request: Callable[[], Awaitable]) -> None:
        """Send the bridge a command: refused at once while it is away, said not to have
        been answered if it fails or takes too long, and, if the bridge says no, refused
        with why. Each is final, as nothing the model tries next would do better. A no
        from the bridge got to the model as a tool that broke, to be tried again: its key
        not taken, or its asking too often (429, which aiohue tries again three times)."""
        from aiohttp import ClientError, ClientResponseError
        from aiohue.errors import AiohueException, BridgeBusy, Unauthorized

        if not self.reachable:
            raise ToolError(AWAY, final=True)
        try:
            async with asyncio.timeout(ANSWER_WITHIN_S):
                await request()
        except Unauthorized as e:
            raise ToolError(UNPAIRED, final=True) from e
        except BridgeBusy as e:
            raise ToolError(BUSY, final=True) from e
        except (AiohueException, ClientResponseError) as e:
            # The bridge's own words, or its HTTP status: not the address, which aiohttp puts
            # in what it says.
            why = f"HTTP {e.status}" if isinstance(e, ClientResponseError) else str(e)
            raise ToolError(f"The Hue bridge refused it ({why or type(e).__name__}): its "
                            "lights were not changed.", final=True) from e
        except (ClientError, OSError, TimeoutError) as e:
            raise ToolError(NO_ANSWER, final=True) from e

    def targets(self) -> list[Target]:
        b = self._b
        if b is None:  # it has not answered yet
            return []
        room_of = {light.id: room.metadata.name
                   for room in b.groups.room for light in b.groups.room.get_lights(room.id)}
        out = [Target(light.metadata.name, "light", light.id, room_of.get(light.id, ""))
               for light in b.lights]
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
        if b is None:
            return []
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
        return b.groups.grouped_light.get_lights(target.id)  # of its room or zone

    def _reachable(self, light) -> bool:
        """False for a bulb the bridge has lost, typically one switched off at the wall,
        and for every bulb while the bridge itself is away."""
        if not self.reachable:
            return False
        link = self._b.devices.get_zigbee_connectivity(light.owner.rid)
        return link is None or link.status.value != "connectivity_issue"

    def states(self, target: Target) -> list[LightState]:
        return [
            LightState(
                light.metadata.name,
                # The bridge keeps showing the last state of a bulb it cannot reach.
                light.on.on if self._reachable(light) else None,
                max(1, round(light.dimming.brightness)) if light.dimming else None,
            )
            for light in self._lights(target)
        ]

    async def set_state(self, target: Target, **state) -> None:
        if target.kind == "light":
            await self._send(lambda: self._b.lights.set_state(target.id, **state))
        else:
            await self._send(lambda: self._b.groups.grouped_light.set_state(target.id, **state))

    async def recall_scene(self, scene: Scene) -> None:
        await self._send(lambda: self._b.scenes.scene.recall(scene.id))

    def snapshot(self, target: Target) -> list:
        if not self.reachable:  # its last state may be old: nothing to put back
            return []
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
        if snapshot:  # empty when the bridge was away: nothing to put back
            await self._send(lambda: asyncio.gather(
                *(self._b.lights.set_state(id, **state) for id, state in snapshot)))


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
        wanted = not want or props.get("bridgeid", "").lower() == want
        if addresses and wanted and not found.done():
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
        for task in tasks:
            task.cancel()
        await browser.async_cancel()
        await azc.async_close()
