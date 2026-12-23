import asyncio
import logging

import pytest
from hobo.fakes import FakeHue
from hobo.tools.base import ToolError
from hobo.tools.lights import Combined, Lights, PartlyDone
from hobo.tools.plejd import PlejdClient


class FakeLight:
    """A Plejd dimmer. A deaf one accepts commands without acting on them."""

    def __init__(self, name: str, room: str, log: list, deaf: bool = False) -> None:
        self.name, self.room, self.device_identifier = name, room, name
        self.dimmable, self.deaf, self.log = True, deaf, log
        self._state = {"state": True, "dim": 255}
        self._listeners: set = set()

    def subscribe(self, listener):
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    async def turn_on(self, dim=None):
        self.log.append(("on", self.name, dim))
        if not self.deaf:
            self._state.update({"state": True} | ({} if dim is None else {"dim": dim}))

    async def turn_off(self):
        self.log.append(("off", self.name))
        if not self.deaf:
            self._state["state"] = False


class FakeManager:
    """pyplejd's manager and its mesh. A connection gone silent, as one is when Bluetooth
    was reset under it over a sleep, leaves every request to it waiting for ever, as bleak
    does on macOS. Once it is not connected, a ping connects only to a device in range."""

    def __init__(self, lights: list) -> None:
        self.connected, self.mesh, self._lights, self.polling = True, self, lights, False
        self.silent, self.in_range = False, False
        self.forgotten = False  # by setting pyplejd's own `_client`, its disconnect stuck

    async def _request(self):
        assert not self.polling, "two requests to the mesh at once"
        self.polling = True
        await asyncio.sleep(0)
        self.polling = False
        if self.connected and self.silent:
            await asyncio.Event().wait()

    async def poll(self):  # the mesh reports every light's state
        await self._request()
        for light in self._lights:
            for listener in list(light._listeners):
                listener(light._state)

    async def ping(self, retry=True):
        await self._request()
        self.connected = self.connected or self.in_range
        return self.connected

    async def disconnect(self):
        await self._request()
        self.connected = False

    def connect_callback(self, connected: bool):
        pass

    @property
    def _client(self):
        return object() if self.connected else None

    @_client.setter
    def _client(self, client):
        self.connected, self.forgotten = client is not None, True


def _plejd(**kw) -> PlejdClient:
    log: list = []
    lights = [FakeLight("Taklampa", "Kitchen", log, **kw), FakeLight("Spotlights", "Kitchen", log)]
    client = PlejdClient(FakeManager(lights), lights)
    client.log = log
    return client


async def test_brightness_is_sent_as_a_dim_level_and_read_back():
    plejd = _plejd()
    lights = Lights(plejd)
    assert await lights.set_lights("taklampa", brightness=50) == (
        "OK: Taklampa (light) on=True brightness=50")
    assert plejd.log == [("on", "Taklampa", 128)]
    assert await lights.get_lights("kitchen") == "Taklampa: on 50%; Spotlights: on 100%"


async def test_a_room_switches_every_light_in_it_and_undo_puts_them_back():
    plejd = _plejd()
    lights = Lights(plejd)
    await lights.set_lights("kitchen", on=False)
    await lights.undo_lights()
    assert plejd.log == [("off", "Taklampa"), ("off", "Spotlights"),
                         ("on", "Taklampa", 255), ("on", "Spotlights", 255)]


@pytest.fixture
def quick_confirm(monkeypatch):
    monkeypatch.setattr("hobo.tools.plejd.CONFIRM_SECONDS", 0.05)
    monkeypatch.setattr("hobo.tools.plejd.REPORT_WAIT_SECONDS", 0.01)


async def test_a_light_that_does_not_confirm_is_reported(quick_confirm):
    with pytest.raises(ToolError, match="Taklampa did NOT confirm") as e:
        await Lights(_plejd(deaf=True)).set_lights("taklampa", on=False)
    assert e.value.final


async def test_a_room_some_of_whose_lights_changed_is_said_so_and_can_be_undone(quick_confirm):
    # Said as nothing done, it was not remembered, and "undo" put back the change before it.
    plejd = _plejd(deaf=True)
    lights = Lights(plejd)
    await lights.set_lights("spotlights", brightness=50)
    with pytest.raises(PartlyDone, match="Taklampa did NOT confirm the change; the other") as e:
        await lights.set_lights("kitchen", on=False)
    assert e.value.final
    assert "Kitchen restored" in await lights.undo_lights()
    assert plejd._lights[1]._state == {"state": True, "dim": 128}  # as it was before "off"


async def test_one_request_to_the_mesh_at_a_time(quick_confirm):
    # Two changes the LLM asked for at once, and the keep-alive's check on the connection:
    # overlapping requests can leave one waiting for ever on a real mesh.
    plejd = _plejd(deaf=True)
    plejd._lights[1].deaf = True  # both keep the mesh busy asking until they give up
    lights = Lights(plejd)
    results = await asyncio.gather(lights.set_lights("taklampa", on=False),
                                   lights.set_lights("spotlights", on=False),
                                   plejd._link(), return_exceptions=True)
    assert [type(r) for r in results] == [ToolError, ToolError, bool]


async def test_a_light_that_has_never_reported_is_not_taken_to_be_off(quick_confirm):
    plejd = _plejd(deaf=True)
    plejd._lights[0]._state = {}  # Taklampa has not said how it is since Hobo started
    with pytest.raises(ToolError, match="Taklampa did NOT confirm"):
        await Lights(plejd).set_lights("taklampa", on=False)


async def test_off_with_a_brightness_is_confirmed_by_the_light_going_off(quick_confirm):
    plejd = _plejd()
    assert await Lights(plejd).set_lights("taklampa", on=False, brightness=50)
    assert plejd.log == [("off", "Taklampa")]


async def test_off_written_as_text_switches_the_lights_off():
    plejd = _plejd()
    await Lights(plejd).set_lights("kitchen", on="false")
    assert plejd.log == [("off", "Taklampa"), ("off", "Spotlights")]


async def test_nothing_is_sent_when_the_mesh_is_out_of_reach():
    plejd = _plejd()
    plejd._m.connected = False

    async def no_scan():
        pass

    plejd._scan = no_scan
    with pytest.raises(ToolError, match="could NOT be reached") as e:
        await Lights(plejd).set_lights("kitchen", on=False)
    assert e.value.final and plejd.log == []


async def test_state_is_unknown_rather_than_off_when_out_of_reach():
    plejd = _plejd()
    plejd._m.connected = False
    assert "Taklampa: UNKNOWN" in await Lights(plejd).get_lights("taklampa")


@pytest.fixture
def quick_answers(monkeypatch):
    monkeypatch.setattr("hobo.tools.plejd.ANSWER_SECONDS", 0.05)
    monkeypatch.setattr("hobo.tools.plejd.REACH_SECONDS", 0.5)


def _gone_silent() -> PlejdClient:
    """Connected as far as pyplejd knows, after a sleep that reset Bluetooth, and away
    from home: no device in range to connect to again."""
    plejd = _plejd()
    plejd._m.silent = True

    async def nothing_in_range():
        pass

    plejd._scan = nothing_in_range
    return plejd


async def test_a_connection_gone_silent_is_let_go_of(quick_answers):
    # The lights stayed as last reported, and the keep-alive waited for ever on its ping.
    plejd = _gone_silent()
    async with asyncio.timeout(1):
        assert await plejd._link() is False
    assert not plejd.connected and plejd._m.forgotten  # its disconnect waited too
    assert "Taklampa: UNKNOWN" in await Lights(plejd).get_lights("taklampa")


async def test_closing_does_not_wait_for_ever_on_a_connection_gone_silent(quick_answers):
    # After Bluetooth was reset, bleak's disconnect waited for ever, and Hobo's shutdown.
    plejd = _gone_silent()
    async with asyncio.timeout(1):
        await plejd.close()


async def test_a_command_behind_a_connection_gone_silent_is_refused(quick_answers):
    # It waited for ever behind the keep-alive, and the bindle with it.
    plejd = _gone_silent()
    keep_alive = asyncio.create_task(plejd._link())
    await asyncio.sleep(0)  # the keep-alive asks the mesh first
    async with asyncio.timeout(1):
        with pytest.raises(ToolError, match="could NOT be reached") as e:
            await Lights(plejd).set_lights("kitchen", on=False)
    assert e.value.final and plejd.log == []
    assert await keep_alive is False


async def test_a_command_waits_for_the_mesh_only_so_long(monkeypatch):
    monkeypatch.setattr("hobo.tools.plejd.REACH_SECONDS", 0.05)
    plejd = _gone_silent()
    keep_alive = asyncio.create_task(plejd._link())  # waits ANSWER_SECONDS, 10 s
    await asyncio.sleep(0)
    async with asyncio.timeout(1):
        with pytest.raises(ToolError, match="could NOT be reached"):
            await Lights(plejd).set_lights("kitchen", on=False)
    assert plejd.log == []
    keep_alive.cancel()


async def test_a_command_is_refused_at_once_while_the_lights_are_away():
    # Each tried first to connect to the devices last seen at home, for 15 s.
    plejd = _plejd()
    plejd._m.connected, plejd._away = False, True  # as the keep-alive found them
    plejd._m.in_range = True  # back, but connecting again is the keep-alive's to do
    with pytest.raises(ToolError, match="could NOT be reached") as e:
        await Lights(plejd).set_lights("kitchen", on=False)
    assert e.value.final and not plejd.connected and plejd.log == []


async def test_out_of_reach_is_said_once_and_back_once(monkeypatch, caplog, quick_answers):
    # Away from home it was said every minute, for hours.
    monkeypatch.setattr("hobo.tools.plejd.KEEPALIVE_SECONDS", 0)
    caplog.set_level(logging.INFO, "hobo.tools.plejd")
    plejd = _gone_silent()
    notes: list[str] = []
    plejd.reached = notes.append  # the home's note of it, on the dashboard
    keep_alive = asyncio.create_task(plejd._keep_alive())

    def said() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name == "hobo.tools.plejd"]

    async with asyncio.timeout(2):
        while not said():
            await asyncio.sleep(0.01)
        for _ in range(50):  # keep-alives while away
            await asyncio.sleep(0)
        plejd._m.silent, plejd._m.in_range = False, True  # home again
        while len(said()) < 2:
            await asyncio.sleep(0.01)
    keep_alive.cancel()
    assert said() == [
        "Plejd lights cannot be reached (out of reach); tried again every minute",
        "Plejd lights are back",
    ]
    assert notes == ["the lights cannot be reached (out of reach); tried again every minute.",
                     ""]
    assert plejd.connected and "Taklampa: on" in await Lights(plejd).get_lights("taklampa")


async def test_a_plain_dimmer_refuses_a_colour():
    with pytest.raises(ToolError, match="cannot change colour"):
        await Lights(_plejd()).set_lights("taklampa", color="red")


async def test_a_colour_with_a_brightness_is_refused_whole():
    # Dimming and then answering "brightness=50 color=red" would claim a red light.
    plejd = _plejd()
    with pytest.raises(ToolError, match="cannot change colour"):
        await Lights(plejd).set_lights("taklampa", color="red", brightness=50)
    assert plejd.log == []


async def test_undo_is_not_stopped_by_lights_that_were_out_of_reach():
    hue, plejd = FakeHue(), _plejd()
    plejd._m.connected = False
    lights = Lights(Combined([hue, plejd]))
    await lights.activate_scene("cooking", room="kitchen")  # only Hue can be remembered
    assert "Kitchen restored" in await lights.undo_lights()
    assert hue.log[-1] == ("restore", "Kitchen") and plejd.log == []


def _two_taklampor() -> tuple[Lights, list]:
    log: list = []
    lamps = [FakeLight("Taklampa", "Kitchen", log), FakeLight("Taklampa", "Hallway", log)]
    for lamp in lamps:
        lamp.device_identifier = f"{lamp.room}:{lamp.name}"
    return Lights(Combined([FakeHue(), PlejdClient(FakeManager(lamps), lamps)])), lamps


async def test_lights_with_the_same_name_are_told_apart_by_room():
    lights, (kitchen, hallway) = _two_taklampor()
    await lights.set_lights("hallway taklampa", on=False)
    assert kitchen._state["state"] is True and hallway._state["state"] is False
    await lights.set_lights("kitchen taklampa", brightness=50)
    assert kitchen._state["dim"] == 128 and hallway._state["state"] is False


async def test_a_name_shared_by_two_rooms_asks_which_room():
    lights, lamps = _two_taklampor()
    with pytest.raises(ToolError, match=r"Hallway, Kitchen\. Which room") as e:
        await lights.set_lights("taklampa", on=False)
    assert e.value.final and all(lamp._state["state"] for lamp in lamps)


def _both() -> tuple[Lights, FakeHue, PlejdClient]:
    hue, plejd = FakeHue(), _plejd()
    return Lights(Combined([hue, plejd])), hue, plejd


async def test_a_room_in_two_systems_is_one_room():
    lights, hue, plejd = _both()
    assert [t.name for t in lights.client.targets() if t.kind == "room"].count("Kitchen") == 1
    await lights.set_lights("kitchen", brightness=50)
    assert hue.log == [("set_state", "Kitchen", {"brightness": 50.0, "on": True})]
    assert plejd.log == [("on", "Taklampa", 128), ("on", "Spotlights", 128)]
    await lights.undo_lights()
    assert hue.log[-1] == ("restore", "Kitchen") and plejd.log[-1] == ("on", "Spotlights", 255)


async def test_all_reaches_every_system():
    lights, hue, plejd = _both()
    await lights.set_lights("all", on=False)
    assert hue.log == [("set_state", "all", {"on": False})]
    assert plejd.log == [("off", "Taklampa"), ("off", "Spotlights")]


async def test_a_colour_goes_to_the_lights_that_have_colour():
    lights, hue, plejd = _both()
    await lights.set_lights("kitchen", color="red")
    assert len(hue.log) == 1 and plejd.log == []


async def test_a_brightness_with_a_colour_still_reaches_the_lights_without_colour():
    # "OK: Kitchen brightness=20 color=red" must be true of the brightness everywhere.
    lights, hue, plejd = _both()
    await lights.set_lights("kitchen", brightness=20, color="red")
    assert hue.log == [("set_state", "Kitchen",
                        {"brightness": 20.0, "color_xy": (0.675, 0.322), "on": True})]
    assert plejd.log == [("on", "Taklampa", 51), ("on", "Spotlights", 51)]


async def test_a_failure_in_one_system_is_not_hidden_by_the_other(quick_confirm):
    hue, plejd = FakeHue(), _plejd(deaf=True)
    with pytest.raises(ToolError, match="did NOT confirm"):
        await Lights(Combined([hue, plejd])).set_lights("kitchen", on=False)


async def test_a_change_made_in_one_system_only_is_said_so_and_can_be_undone(quick_confirm):
    hue, plejd = FakeHue(), _plejd(deaf=True)
    lights = Lights(Combined([hue, plejd]))
    with pytest.raises(ToolError, match="Only some of the lights in Kitchen changed") as e:
        await lights.set_lights("kitchen", on=False)
    assert e.value.final  # as the failure itself was: nothing else is to be tried
    assert hue.log == [("set_state", "Kitchen", {"on": False})]
    assert "Kitchen restored" in await lights.undo_lights()
    assert hue.log[-1] == ("restore", "Kitchen")


async def test_scenes_still_work_through_the_combined_systems():
    lights, hue, _ = _both()
    await lights.activate_scene("relax", room="bedroom")
    assert hue.log == [("recall_scene", "Bedroom", "Relax")]


async def test_a_colour_whose_brightness_failed_elsewhere_is_said_so_and_undone(quick_confirm):
    # The colour changed in Hue, and Plejd's lamps, which have none, then failed to take the
    # brightness: still a change made, which "undo" is to put back.
    hue, plejd = FakeHue(), _plejd(deaf=True)
    lights = Lights(Combined([hue, plejd]))
    with pytest.raises(ToolError, match="Only some of the lights in Kitchen changed"):
        await lights.set_lights("kitchen", brightness=20, color="red")
    assert "Kitchen restored" in await lights.undo_lights()
    assert hue.log[-1] == ("restore", "Kitchen")


async def test_undo_puts_back_what_it_can_when_one_system_fails():
    lights, hue, plejd = _both()
    await lights.set_lights("kitchen", brightness="50%")
    assert plejd.log[-1] == ("on", "Spotlights", 128)

    async def unreachable(snapshot):
        raise ToolError("the bridge did not answer")

    hue.restore = unreachable
    with pytest.raises(ToolError, match="bridge did not answer"):
        await lights.undo_lights()
    assert plejd.log[-1] == ("on", "Spotlights", 255)  # Plejd's own were still put back
