"""The Hue client, over a stand-in for aiohue's bridge with the parts of it the client uses,
and the bridge kept connected to as it comes and goes."""

import asyncio
import contextlib
import math
from types import SimpleNamespace as NS

import aiohttp
import pytest
from aiohue.errors import AiohueException, BridgeBusy, Unauthorized
from aiohue.v2.controllers.events import EventType
from hobo.config import Config
from hobo.devices import connect_home
from hobo.fakes import FakeHue
from hobo.tools.base import ToolError
from hobo.tools.hue import AiohueClient
from hobo.tools.lights import Combined, Lights, PartlyDone, Scene, Target


class Resources(list):
    """One of the bridge's lists of things (lights, rooms, ...), which can also be asked
    for one by id, and records what it is told to do."""

    def __init__(self, items=(), lights_of=None):
        super().__init__(items)
        self._lights_of = lights_of or {}
        self.told: list = []

    def __getitem__(self, key):
        if isinstance(key, str):
            return next(item for item in self if item.id == key)
        return super().__getitem__(key)

    def get_lights(self, id):
        return self._lights_of[id]

    async def set_state(self, id, **state):
        self.told.append((id, state))

    async def recall(self, id):
        self.told.append(("recall", id))


def _light(id, name, on=True, brightness=None, mirek=None, xy=None):
    return NS(
        id=id, metadata=NS(name=name), owner=NS(rid=f"device-{id}"), on=NS(on=on),
        dimming=NS(brightness=brightness) if brightness is not None else None,
        color_temperature=NS(mirek=mirek, mirek_valid=mirek is not None) if mirek else None,
        color=NS(xy=NS(x=xy[0], y=xy[1])) if xy else None,
    )


class Events:
    """The bridge's event stream, as far as the client listens to it: aiohue says when it
    drops, after each try to get it back that fails, and when it is back."""

    def __init__(self):
        self._listeners: list = []

    def subscribe(self, callback, event_filter=None):
        self._listeners.append((callback, event_filter))

    def emit(self, kind):
        for callback, wanted in self._listeners:
            if wanted is None or kind in wanted:
                callback(kind, None)


def _bridge(lost=()):
    """A kitchen with a white ceiling light and a colour strip, a hallway with a plain
    dimmer, a zone of the two, and a bulb in no room. `lost` the bridge cannot reach."""
    ceiling = _light("l1", "Ceiling", brightness=40.4, mirek=300, xy=(0.4, 0.4))
    strip = _light("l2", "Strip", brightness=0.3, xy=(0.6, 0.3))
    spot = _light("l3", "Spot", on=False, brightness=80)
    loose = _light("l4", "Garden")
    kitchen = NS(id="r1", metadata=NS(name="Kitchen"), grouped_light="g1")
    hallway = NS(id="r2", metadata=NS(name="Hallway"), grouped_light="g2")
    unlit = NS(id="r3", metadata=NS(name="Attic"), grouped_light=None)  # no lights yet
    downstairs = NS(id="z1", metadata=NS(name="Downstairs"), grouped_light="g3")
    home = NS(id="g0", owner=NS(rtype=NS(value="bridge_home")))
    groups = [home] + [NS(id=g, owner=NS(rtype=NS(value="room"))) for g in ("g1", "g2", "g3")]

    def connectivity(rid):
        if rid in {f"device-{id}" for id in lost}:
            return NS(status=NS(value="connectivity_issue"))
        return NS(status=NS(value="connected")) if rid != "device-l4" else None

    return NS(
        lights=Resources([ceiling, strip, spot, loose]),
        groups=NS(
            room=Resources([kitchen, hallway, unlit],
                           {"r1": [ceiling, strip], "r2": [spot], "r3": []}),
            zone=Resources([downstairs]),
            grouped_light=Resources(groups, {"g1": [ceiling, strip], "g2": [spot],
                                             "g3": [ceiling, strip, spot]}),
        ),
        scenes=NS(scene=Resources([
            NS(id="s1", metadata=NS(name="Cooking"), group=NS(rid="r1")),
            NS(id="s2", metadata=NS(name="Evening"), group=NS(rid="z1")),
        ])),
        devices=NS(get_zigbee_connectivity=connectivity),
        events=Events(),
    )


class Bridges:
    """aiohue's HueBridgeV2, made for an address as aiohue makes one: `_bridge()`'s, which
    answers if its address is in `answering`. Each made is kept, and says if it is closed."""

    def __init__(self, *answering):
        self.answering = set(answering)
        self.made: list = []

    def __call__(self, host, app_key):
        bridge = _bridge()
        bridge.host, bridge.closed = host, False

        async def initialize():
            if host not in self.answering:
                raise ConnectionRefusedError(f"{host} does not answer")

        async def close():
            bridge.closed = True

        bridge.initialize, bridge.close = initialize, close
        self.made.append(bridge)
        return bridge


def test_lights_rooms_zones_and_the_home_are_what_can_be_switched():
    client = AiohueClient(_bridge())
    assert client.targets() == [
        Target("Ceiling", "light", "l1", "Kitchen"), Target("Strip", "light", "l2", "Kitchen"),
        Target("Spot", "light", "l3", "Hallway"), Target("Garden", "light", "l4", ""),
        Target("Kitchen", "room", "g1"), Target("Hallway", "room", "g2"),
        Target("Downstairs", "zone", "g3"), Target("all", "home", "g0"),
    ]  # a room with no lights has nothing to switch


def test_a_scene_is_known_by_its_room_or_zone():
    assert AiohueClient(_bridge()).scenes() == [
        Scene("Cooking", "Kitchen", "s1"), Scene("Evening", "Downstairs", "s2")]


def test_states_say_on_or_off_and_how_bright():
    client = AiohueClient(_bridge(lost={"l2"}))
    kitchen = client.states(Target("Kitchen", "room", "g1"))
    # The bridge keeps showing the last state of a bulb it has lost: not known, then.
    assert [(s.name, s.on, s.brightness) for s in kitchen] == [
        ("Ceiling", True, 40), ("Strip", None, 1)]  # dimmed all the way is still lit
    home = client.states(Target("all", "home", "g0"))
    assert [(s.name, s.on) for s in home] == [
        ("Ceiling", True), ("Strip", None), ("Spot", False), ("Garden", True)]
    assert client.states(Target("Garden", "light", "l4"))[0].brightness is None


async def test_a_light_is_set_by_itself_and_a_group_through_its_grouped_light():
    bridge = _bridge()
    client = AiohueClient(bridge)
    await client.set_state(Target("Spot", "light", "l3"), on=True)
    await client.set_state(Target("Kitchen", "room", "g1"), brightness=50.0)
    assert bridge.lights.told == [("l3", {"on": True})]
    assert bridge.groups.grouped_light.told == [("g1", {"brightness": 50.0})]
    await client.recall_scene(Scene("Cooking", "Kitchen", "s1"))
    assert bridge.scenes.scene.told == [("recall", "s1")]


async def test_undo_puts_back_each_light_as_it_was_white_or_colour():
    bridge = _bridge()
    client = AiohueClient(bridge)
    before = client.snapshot(Target("Downstairs", "zone", "g3"))
    assert before == [
        ("l1", {"on": True, "brightness": 40.4, "color_temp": 300}),  # showing a white
        ("l2", {"on": True, "brightness": 0.3, "color_xy": (0.6, 0.3)}),
        ("l3", {"on": False}),  # off: nothing more to put back
    ]
    await client.restore(before)
    assert bridge.lights.told == before


async def test_a_bridge_that_fails_to_start_is_closed(monkeypatch):
    closed = []

    class Bridge:
        def __init__(self, host, app_key):
            pass

        async def initialize(self):
            raise TimeoutError

        async def close(self):
            closed.append(True)

    monkeypatch.setattr("aiohue.v2.HueBridgeV2", Bridge)
    client = AiohueClient()
    with pytest.raises(TimeoutError):
        await client.open("192.168.0.2", "key")
    assert closed == [True]  # its connection is not left open
    assert client.targets() == [] and client.away_for() == math.inf  # nothing known yet


KITCHEN = Target("Kitchen", "room", "g1")


async def test_a_bridge_away_refuses_at_once_and_is_back_with_its_event_stream(monkeypatch):
    bridges = Bridges("192.168.0.2")
    monkeypatch.setattr("aiohue.v2.HueBridgeV2", bridges)
    client = AiohueClient()
    await client.open("192.168.0.2", "key")
    bridge = bridges.made[0]
    bridge.events.emit(EventType.DISCONNECTED)
    assert client.reachable  # aiohue gets a stream that dropped back in a few seconds
    monkeypatch.setattr("hobo.tools.hue.AWAY_AFTER_S", 0.0)
    with pytest.raises(ToolError, match="could NOT be reached") as e:
        await client.set_state(KITCHEN, on=False)
    assert e.value.final and bridge.groups.grouped_light.told == []
    with pytest.raises(ToolError, match="could NOT be reached"):
        await client.recall_scene(Scene("Cooking", "Kitchen", "s1"))
    # Its lights stay known, as they were last heard of: out of reach, nothing to undo.
    assert [s.on for s in client.states(KITCHEN)] == [None, None]
    assert client.snapshot(KITCHEN) == [] and KITCHEN in client.targets()
    await client.restore([])
    bridge.events.emit(EventType.DISCONNECTED)  # aiohue tried again and failed
    bridge.events.emit(EventType.RECONNECTED)
    await client.set_state(KITCHEN, on=False)
    assert bridge.groups.grouped_light.told == [("g1", {"on": False})]
    assert client.away_for() == 0


async def test_a_command_the_bridge_does_not_answer_is_said_so(monkeypatch):
    bridge = _bridge()
    client = AiohueClient(bridge)

    async def hang(id, **state):
        await asyncio.Event().wait()

    async def gone(id, **state):
        raise aiohttp.ServerDisconnectedError()

    bridge.lights.set_state, bridge.groups.grouped_light.set_state = hang, gone
    monkeypatch.setattr("hobo.tools.hue.ANSWER_WITHIN_S", 0.01)
    for target in (Target("Spot", "light", "l3"), KITCHEN):
        with pytest.raises(ToolError, match="did NOT answer") as e:
            await client.set_state(target, on=True)
        assert e.value.final


@pytest.mark.parametrize("refusal, says", [
    (Unauthorized(), "no longer takes Hobo's key"),
    (BridgeBusy("3 requests to the bridge failed"), "too busy to answer"),
    (AiohueException("device (light) is not reachable"),
     r"refused it \(device \(light\) is not reachable\)"),
    (aiohttp.ClientResponseError(NS(real_url="https://192.168.0.2/clip/v2"), (), status=500,
                                 message="Internal Server Error"), r"refused it \(HTTP 500\)"),
    (aiohttp.ClientPayloadError("cut off"), "did NOT answer"),
])
async def test_a_command_the_bridge_refuses_is_said_so_with_why(refusal, says):
    # Each got to the model as a tool that broke, to be tried again, with a traceback in
    # the log: one bridge asked too often (429) for every light put back at once.
    bridge = _bridge()
    client = AiohueClient(bridge)

    async def refuse(id, **state):
        raise refusal

    bridge.lights.set_state = bridge.groups.grouped_light.set_state = refuse
    for target in (Target("Spot", "light", "l3"), KITCHEN):
        with pytest.raises(ToolError, match=says) as e:
            await client.set_state(target, on=True)
        assert e.value.final
    with pytest.raises(ToolError, match=says):
        await client.restore([("l1", {"on": True}), ("l2", {"on": False})])


async def test_a_bridge_connected_to_again_takes_the_place_of_the_one_before(monkeypatch):
    bridges = Bridges("192.168.0.2", "192.168.0.9")
    monkeypatch.setattr("aiohue.v2.HueBridgeV2", bridges)
    client = AiohueClient()
    await client.open("192.168.0.2", "key")
    bridges.made[0].events.emit(EventType.DISCONNECTED)
    assert client.away_for() > 0
    await client.open("192.168.0.9", "key")
    first, second = bridges.made
    assert first.closed and not second.closed and client.host == "192.168.0.9"
    first.events.emit(EventType.DISCONNECTED)  # the one replaced is not listened to
    assert client.away_for() == 0
    await client.set_state(KITCHEN, on=True)
    assert second.groups.grouped_light.told == [("g1", {"on": True})]
    await client.close()
    assert second.closed


async def test_lights_of_another_system_still_change_while_the_bridge_is_away(monkeypatch):
    bridges = Bridges("192.168.0.2")
    monkeypatch.setattr("aiohue.v2.HueBridgeV2", bridges)
    hue, other = AiohueClient(), FakeHue({"Kitchen": ["Taklampa"]})
    await hue.open("192.168.0.2", "key")
    bridge = bridges.made[0]
    lights = Lights(Combined([hue, other]))
    monkeypatch.setattr("hobo.tools.hue.AWAY_AFTER_S", 0.0)
    bridge.events.emit(EventType.DISCONNECTED)
    with pytest.raises(PartlyDone, match="could NOT be reached") as e:
        await lights.set_lights("kitchen", on=False)
    assert e.value.final and other.log == [("set_state", "Kitchen", {"on": False})]
    assert "Kitchen restored" in await lights.undo_lights()  # what did change
    assert other.log[-1] == ("restore", "Kitchen") and bridge.groups.grouped_light.told == []
    with pytest.raises(ToolError, match="could NOT be reached"):  # Hue's alone
        await lights.set_lights("hallway", on=False)


@pytest.fixture
def home_of(tmp_path, monkeypatch):
    """Connects to a home with Hue set up at 192.168.0.2, over the stand-ins, where the
    bridge answers at the addresses given: no Plejd, no Sonos. Returns the home, which
    notes what it would tell the model (`told`), and the bridges made."""
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr("hobo.tools.sonos.discover", list)  # no speakers
    monkeypatch.setattr("hobo.devices.HUE_AGAIN_S", 0.01)

    async def connect(*answering, telegram=False, **hue):
        bridges = Bridges(*answering)
        monkeypatch.setattr("aiohue.v2.HueBridgeV2", bridges)
        cfg = Config()
        cfg.hue.host, cfg.hue.app_key = "192.168.0.2", "key"
        if telegram:
            cfg.telegram.token, cfg.telegram.user = "123:abc", 4242
        for key, value in hue.items():
            setattr(cfg.hue, key, value)
        home = await connect_home(cfg)
        home.told = []
        home.changed = lambda: home.told.append((home.description, list(home.tools)))
        return home, bridges

    return connect


@contextlib.asynccontextmanager
async def _keeping(home):
    """The job that keeps the bridge connected, running as Hobo runs it."""
    task = asyncio.create_task(dict(home.jobs)["keeping the Hue bridge connected"]())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _until(check, seconds=2.0):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.005)


def _names(tools) -> list[str]:
    return [t.name for t in tools]


async def test_the_lights_are_offered_beside_the_telegram_bot(home_of):
    # The bot went in with the light systems, and was asked for its lights: Hobo would not
    # start.
    home, _ = await home_of("192.168.0.2", telegram=True)
    try:
        assert home.telegram and home.lights.targets()
        assert {"set_lights", "send_to_phone"} <= set(_names(home.tools))
    finally:
        await home.close()


async def test_a_bridge_that_fails_at_startup_is_tried_again_until_it_answers(home_of):
    home, bridges = await home_of()  # restarting: it does not answer yet
    assert "set_lights" not in _names(home.tools) and home.description == ""
    assert any(n.startswith("Hue: could not connect (192.168.0.2 does not answer)")
               for n in home.notes)
    async with _keeping(home):
        await _until(lambda: len(bridges.made) >= 3)  # tried, and tried again
        assert home.told == []
        bridges.answering.add("192.168.0.2")
        await _until(lambda: home.told)
    # Its tools come first, where they would have been, and its rooms are described.
    assert _names(home.tools)[:4] == ["set_lights", "activate_scene", "undo_lights",
                                      "get_lights"]
    assert "Light rooms: Hallway, Kitchen" in home.description
    assert home.told == [(home.description, home.tools)]  # told once, of what changed
    assert not any(n.startswith("Hue:") for n in home.notes)
    await Lights(home.lights).set_lights("kitchen", on=True)
    assert bridges.made[-1].groups.grouped_light.told == [("g1", {"on": True})]


async def test_a_bridge_lost_for_a_while_is_found_again_where_it_has_moved(home_of,
                                                                           monkeypatch):
    async def find_bridge(bridge_id):
        return "192.168.0.9" if bridge_id == "0017" else None

    monkeypatch.setattr("hobo.devices.find_bridge", find_bridge)
    home, bridges = await home_of("192.168.0.2", bridge_id="0017")
    first = bridges.made[0]
    assert "set_lights" in _names(home.tools)
    async with _keeping(home):
        await asyncio.sleep(0.05)
    assert bridges.made == [first]  # one that is there is left alone
    # It restarts, and DHCP gives it another address: aiohue tries the old one in vain.
    bridges.answering = {"192.168.0.9"}
    monkeypatch.setattr("hobo.tools.hue.AWAY_AFTER_S", 0.0)
    first.events.emit(EventType.DISCONNECTED)
    lights = Lights(home.lights)
    with pytest.raises(ToolError, match="could NOT be reached"):
        await lights.set_lights("kitchen", on=False)
    async with _keeping(home):
        await _until(lambda: first.closed)
    hue = home.lights.clients[0]
    assert hue.host == "192.168.0.9" and hue.reachable
    await lights.set_lights("kitchen", on=False)
    assert bridges.made[-1].groups.grouped_light.told == [("g1", {"on": False})]
    # Its lights were offered all along: the model is told nothing.
    assert home.told == []


async def test_a_bridge_that_is_not_set_up_is_not_tried(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr("hobo.tools.sonos.discover", list)  # no speakers
    bridges = Bridges("192.168.0.2")
    monkeypatch.setattr("aiohue.v2.HueBridgeV2", bridges)
    home = await connect_home(Config())  # no key: never paired
    assert bridges.made == [] and home.lights is None
    assert "keeping the Hue bridge connected" not in dict(home.jobs)
    assert any(n.startswith("Hue: not paired yet") for n in home.notes)
