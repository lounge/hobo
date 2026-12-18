"""The Hue client, over a stand-in for aiohue's bridge with the parts of it the client uses."""

from types import SimpleNamespace as NS

import pytest
from hobo.tools.hue import AiohueClient
from hobo.tools.lights import Scene, Target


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
    )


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
    with pytest.raises(TimeoutError):
        await AiohueClient.connect("192.168.0.2", "key")
    assert closed == [True]  # its connection is not left open
