"""Philips Hue control over the bridge's local API v2."""

from __future__ import annotations

import asyncio

from .lights import LightState, Scene, Target


class AiohueClient:
    """A LightClient backed by a live bridge. State is kept fresh by the bridge's event stream."""

    def __init__(self, bridge) -> None:
        self._b = bridge

    @classmethod
    async def connect(cls, host: str, app_key: str) -> AiohueClient:
        from aiohue.v2 import HueBridgeV2

        bridge = HueBridgeV2(host, app_key)
        try:
            await bridge.initialize()
        except BaseException:  # also a timeout's cancellation: do not leave its session open
            await bridge.close()
            raise
        return cls(bridge)

    async def close(self) -> None:
        await self._b.close()

    def targets(self) -> list[Target]:
        b = self._b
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
        """False for a bulb the bridge has lost, typically one switched off at the wall."""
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
