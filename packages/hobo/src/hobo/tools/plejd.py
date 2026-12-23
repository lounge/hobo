"""Plejd lights over their Bluetooth mesh.

Plejd has no local pairing. The mesh key comes from the Plejd account once
(`hobo-plejd-setup`) and is kept in config/plejd_site.json; after that the
lights are controlled over Bluetooth only, through whichever Plejd device has
the strongest signal. This machine therefore has to be within Bluetooth range
of at least one of them.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path

from .base import ToolError, reason
from .lights import COLOUR_KEYS, LightState, PartlyDone, Scene, Target, Unsupported

log = logging.getLogger(__name__)
# It warns on every connection that this system cannot tune the connection speed.
logging.getLogger("bleak_retry_connector").setLevel(logging.ERROR)

SITE_FILE = "plejd_site.json"
PLEJD_COMPANY = 0x0377  # Bluetooth company id in a Plejd device's advertisement
SCAN_SECONDS = 6.0
CONFIRM_SECONDS = 2.5  # how long a light may take to report the state asked for
REPORT_WAIT_SECONDS = 0.15  # then the lights are asked to report again
KEEPALIVE_SECONDS = 60
# How long a connected mesh is given to answer, and to be disconnected from: it answers
# in well under a second, and Bluetooth gives up on a link itself after 8 s. bleak on
# macOS waits for ever for an answer that never comes (`_ask`).
ANSWER_SECONDS = 10.0
# How long connecting and the first ping may take: bleak_retry_connector gives each device
# two tries of up to 20 s, the best first. The keep-alive tries again a minute later.
CONNECT_SECONDS = 60.0
# How long a command waits for the mesh, connecting included, before it says that the
# lights could not be reached: the keep-alive may be connecting to devices out of range,
# or finding out that a connection no longer answers. Once it has found them out of
# reach, commands are refused at once (`_away`).
REACH_SECONDS = 15.0


def load_site(config_dir: Path) -> dict | None:
    path = config_dir / SITE_FILE
    return json.loads(path.read_text()) if path.exists() else None


def _percent(dim: int) -> int:
    return max(1, round(dim / 255 * 100))


def _dim(percent: float) -> int:
    return max(1, min(255, round(percent * 255 / 100)))


class PlejdClient:
    """A LightClient for the dimmers and relays of one Plejd site."""

    def __init__(self, manager, lights: list) -> None:
        self._m = manager
        self._lights = lights
        self._linking = asyncio.Lock()
        self._keepalive: asyncio.Task | None = None
        # Found out of reach by the keep-alive, or at startup: commands are refused at once
        # until the keep-alive reaches the lights again, as Hue's are while its bridge is
        # away. Each one tried to connect, to the devices last seen at home, for 15 s.
        self._away = False
        # Told what keeps the lights out of reach as they are lost, and "" as they are back:
        # the home's note of it (`connect_home`), which said "not in range" for good.
        self.reached: Callable[[str], object] = lambda trouble: None

    @classmethod
    async def connect(cls, site: dict) -> PlejdClient:
        import pyplejd

        manager = pyplejd.PlejdManager("", "", site["site"]["siteId"])

        async def offline() -> None:  # the saved site is all that is needed
            raise pyplejd.ConnectionError

        manager.cloud.get_details = offline
        await manager.init(site)
        lights = [d for d in manager.devices if d.outputType in ("LIGHT", "RELAY")]
        self = cls(manager, lights)
        try:
            if await self._link():
                await self._first_states()
        except Exception as e:  # noqa: BLE001 - e.g. Bluetooth is switched off
            log.warning("Plejd lights cannot be reached yet: %s", reason(e))
        self._away = not self.connected  # said by `connect_home`
        # Started only now that the client is certain to be returned, and so closed.
        self._keepalive = asyncio.create_task(self._keep_alive())
        return self

    @property
    def connected(self) -> bool:
        return bool(self._m.connected)

    async def close(self) -> None:
        if self._keepalive:
            self._keepalive.cancel()
        # Within a time: after Bluetooth was reset, bleak's disconnect waited for ever, and
        # Hobo with it as it shut down.
        await self._disconnect()

    # -- connection ---------------------------------------------------------

    async def _scan(self) -> None:
        """Tell the mesh which of the site's devices are in range.

        The mesh's encryption uses the address of the device connected to.
        macOS hides Bluetooth addresses, but a Plejd device also sends its own
        in its advertisement, which is used to recognise it on any system.
        """
        from bleak import BleakScanner
        from bleak.backends.device import BLEDevice
        from pyplejd import PLEJD_SERVICE

        want = {hw.BLEaddress for hw in self._m.hardware.values() if hw.connectable}
        seen: set[str] = set()
        all_seen = asyncio.Event()

        def on_advertisement(device, adv) -> None:
            if PLEJD_SERVICE.lower() not in (u.lower() for u in adv.service_uuids):
                return
            sent = adv.manufacturer_data.get(PLEJD_COMPANY, b"")
            address = next((a for a in want if bytes.fromhex(a)[::-1] in sent), None)
            address = address or device.address.replace(":", "").upper()
            if address in want:
                self._m.add_mesh_device(BLEDevice(address, device.name, device.details), adv.rssi)
                seen.add(address)
                if seen == want:
                    all_seen.set()

        async with BleakScanner(on_advertisement):
            try:
                await asyncio.wait_for(all_seen.wait(), SCAN_SECONDS)
            except TimeoutError:
                pass
        log.debug("Plejd devices in range: %d of %d", len(seen), len(want))

    async def _link(self) -> bool:
        """Connect if needed, and check that the connection is alive."""
        async with self._linking:
            if await self._ask():
                return True
            await self._scan()
            return await self._ask()

    async def _ask(self) -> bool:
        """Ping the mesh, connecting to it first if need be: whether it answered.

        bleak on macOS waits for ever for an answer that never comes, and none comes once
        Bluetooth was reset under the connection, as over a sleep: CoreBluetooth says
        nothing of the connection lost then. The mesh went on as connected, the lights as
        last reported, and the keep-alive waited holding it, so that commands waited for
        ever too and nothing connected again. A connection that does not answer in time,
        or answers wrong, is let go of, to be made again.
        """
        try:
            async with asyncio.timeout(ANSWER_SECONDS if self.connected else CONNECT_SECONDS):
                if await self._m.ping(retry=False):
                    return True
        except TimeoutError:
            pass
        if self.connected:  # also one just made, whose first ping failed
            await self._let_go()
        return False

    async def _disconnect(self) -> None:
        """Disconnect from the mesh, waiting `ANSWER_SECONDS` at most: bleak waits for ever
        on a connection that is gone to stop its notifications and to disconnect, as
        `_ask` says."""
        try:
            async with asyncio.timeout(ANSWER_SECONDS):
                await self._m.disconnect()
        except Exception as e:  # noqa: BLE001 - let go of whatever went wrong
            log.debug("Plejd: could not disconnect: %s", reason(e))

    async def _let_go(self) -> None:
        """Disconnect from the mesh, or at least forget the connection."""
        await self._disconnect()
        mesh = self._m.mesh
        if mesh.connected:  # pyplejd forgets it only once disconnected, and has no other way
            mesh._client = None
            self._m.connect_callback(False)

    async def _first_states(self) -> None:
        for _ in range(20):  # the lights report their state right after connecting
            if all("state" in light._state for light in self._lights):
                return
            await asyncio.sleep(0.05)

    async def _keep_alive(self) -> None:
        # Said when they are lost and when they are back, not each minute while away: a
        # Mac taken out of the house is out of reach for hours.
        while True:
            await asyncio.sleep(KEEPALIVE_SECONDS)
            try:
                reached, why = await self._link(), "out of reach"
            except Exception as e:  # noqa: BLE001 - try again next time
                reached, why = False, reason(e)
            if reached and self._away:
                log.info("Plejd lights are back")
                self.reached("")
            elif not reached and not self._away:
                log.warning("Plejd lights cannot be reached (%s); tried again every minute",
                            why)
                self.reached(f"the lights cannot be reached ({why}); tried again every "
                             "minute.")
            self._away = not reached

    @contextlib.asynccontextmanager
    async def _reached(self) -> AsyncIterator[None]:
        """Hold the mesh for one command, connected and with nothing else asking it,
        waiting REACH_SECONDS at most for that."""
        unreachable = ToolError(
            "The Plejd lights could NOT be reached over Bluetooth, so they were not changed.",
            final=True,
        )
        if self._away and not self.connected:
            raise unreachable
        try:
            async with asyncio.timeout(REACH_SECONDS):
                if not self.connected:
                    await self._link()
                await self._linking.acquire()
        except TimeoutError:
            raise unreachable from None
        try:
            if not self.connected:  # also when let go of while this waited
                raise unreachable
            yield
        finally:
            self._linking.release()

    # -- LightClient --------------------------------------------------------

    def _devices(self, target: Target) -> list:
        if target.kind == "home":
            return list(self._lights)
        if target.kind == "room":
            return [d for d in self._lights if d.room == target.id]
        return [d for d in self._lights if d.device_identifier == target.id]

    def targets(self) -> list[Target]:
        out = [Target(d.name, "light", d.device_identifier, d.room) for d in self._lights]
        out += [Target(room, "room", room) for room in sorted({d.room for d in self._lights})]
        if self._lights:
            out.append(Target("all", "home", "plejd"))
        return out

    def scenes(self) -> list[Scene]:
        return []

    def states(self, target: Target) -> list[LightState]:
        return [
            LightState(
                d.name,
                bool(d._state["state"]) if self._known(d) else None,
                _percent(d._state["dim"]) if self._dimmable(d) and "dim" in d._state else None,
            )
            for d in self._devices(target)
        ]

    def _known(self, device) -> bool:
        """Whether the light's state is current: only while the mesh is connected."""
        return self.connected and "state" in device._state

    @staticmethod
    def _dimmable(device) -> bool:
        return bool(getattr(device, "dimmable", False))

    async def set_state(self, target: Target, **state) -> None:
        if COLOUR_KEYS & state.keys():
            # Also when a brightness came with it: doing half would be reported as done.
            raise Unsupported(f"{target.name} cannot change colour.")
        on, brightness = state.get("on") is True, state.get("brightness")
        # A light switched off reports no new level, so one asked with "off" would never
        # be confirmed: it is left for the next time the light is switched on.
        dim = None if brightness is None or not on else _dim(brightness)
        await self._apply([(d, on, dim) for d in self._devices(target)])

    def snapshot(self, target: Target) -> list:
        return [
            (d, bool(d._state["state"]), d._state.get("dim"))
            for d in self._devices(target) if self._known(d)
        ]

    async def restore(self, snapshot: list) -> None:
        if snapshot:  # empty when the lights were out of reach: nothing to put back
            await self._apply([(d, on, dim if on else None) for d, on, dim in snapshot])

    async def _apply(self, wanted: list[tuple]) -> None:
        """Switch each (light, on, dim) and wait until every light reports that state."""
        wanted = [(d, on, dim if self._dimmable(d) else None) for d, on, dim in wanted]

        def unconfirmed() -> list:
            # A light that has never reported is not taken to be off: only its report counts.
            return [d for d, on, dim in wanted
                    if "state" not in d._state or bool(d._state["state"]) != on
                    or (dim is not None and abs(d._state.get("dim", -99) - dim) > 2)]

        reported = asyncio.Event()
        # One light and one request to the mesh at a time, also against the keep-alive:
        # overlapping requests can leave one waiting for ever.
        async with self._reached():
            listeners = [d.subscribe(lambda _state: reported.set()) for d, _, _ in wanted]
            try:
                async with asyncio.timeout(CONFIRM_SECONDS + 0.3 * len(wanted)):
                    for device, on, dim in wanted:
                        if not on:
                            await device.turn_off()
                        elif dim is None:
                            await device.turn_on()
                        else:
                            await device.turn_on(dim)
                    # A write that did not get through is not reported by the mesh, and a
                    # light takes a second to announce a change by itself. So the lights
                    # are asked for their state, which is the only proof that it changed.
                    while unconfirmed():
                        reported.clear()
                        await self._m.mesh.poll()
                        try:
                            await asyncio.wait_for(reported.wait(), REPORT_WAIT_SECONDS)
                        except TimeoutError:
                            pass
                        if unconfirmed():  # reported, but not there yet: give it a moment
                            await asyncio.sleep(0.05)
            except TimeoutError:
                missing = unconfirmed()
                names = ", ".join(d.name for d in missing) or "The lights"
                if len(missing) < len(wanted):
                    # The others did change: "undo" is to put them back, not undo the change
                    # before this one, as it did when this was said as nothing done.
                    raise PartlyDone(f"{names} did NOT confirm the change; the other lights did.",
                                     final=True) from None
                raise ToolError(f"{names} did NOT confirm the change.", final=True) from None
            finally:
                for stop_listening in listeners:
                    stop_listening()

    async def recall_scene(self, scene: Scene) -> None:
        raise ToolError("Plejd scenes are not supported.")
