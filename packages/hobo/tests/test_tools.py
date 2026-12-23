"""The tools' shared helpers (`tools/base.py`) and the lights (`tools/lights.py`), over
the pretend Hue bridge."""


import pytest
from hobo.fakes import (
    FakeHue,
)
from hobo.tools.base import ToolError, cap, match_name
from hobo.tools.lights import Lights
from hobo_rig import room


@pytest.fixture
def hue():
    return Lights(FakeHue())


def test_text_cut_short_ends_at_a_sentence_or_a_word_and_says_it_goes_on():
    assert cap("Short.", 10) == "Short."
    assert cap("One sentence here. Two sentences there.", 30) == "One sentence here."
    assert cap("a long run of words without any stop", 20) == "a long run of ..."
    assert len(cap("x" * 50, 20)) <= 20


@pytest.mark.parametrize("said", ["living room", "the living room lights", "Livingroom",
                                  "living rom"])
def test_match_name_tolerates_wording(said):
    assert match_name(said, ["Kitchen", "Living Room", "Bedroom"], str) == "Living Room"


@pytest.mark.parametrize(("said", "meant"), [("tvroom", "TV Room"), ("bed room", "Bedroom"),
                                             ("desklamp", "Desk Lamp")])
def test_match_name_ignores_how_the_words_are_spaced(said, meant):
    # "Bed" is there too: "bed room" must not lose its "room" and end up on it.
    assert match_name(said, ["Bed", "TV Room", "Bedroom", "Desk Lamp"], str) == meant


def test_match_name_rejects_unrelated():
    assert match_name("garage", ["Kitchen", "Living Room"], str) is None


def test_a_number_is_not_a_spelling_mistake():
    # Close in spelling, but another room: one that may only be missing from this system.
    assert match_name("bedroom 2", ["Bedroom", "Kitchen", "TV Room"], str) is None
    assert match_name("bedroom 2", ["Bedroom 1", "Bedroom 3"], str) is None
    assert match_name("bedside one", ["Bedside 1", "Bedside 2"], str) == "Bedside 1"


def _home(rooms: dict[str, list[str]]) -> Lights:
    return Lights(FakeHue(rooms=rooms))


async def test_a_room_inside_a_longer_name_is_not_that_room():
    hue = _home({"Hall": ["Ceiling", "Mirror"], "Hallway": ["Ceiling", "Spot"]})
    await hue.set_lights("hallway ceiling", on=False)
    assert [(t.room, t.name) for t in hue.client.changed] == [("Hallway", "Ceiling")]


async def test_a_light_named_with_a_long_room_name_is_that_light_not_the_room():
    hue = _home({"Bedroom": ["Ceiling", "Bedside"], "Guest Bedroom": ["Ceiling", "Reading Lamp"],
                 "Upstairs Hallway": ["Spot", "Ceiling"]})
    await hue.set_lights("guest bedroom ceiling", on=False)
    await hue.set_lights("upstairs hallway spot", on=False)
    assert [(t.kind, t.room, t.name) for t in hue.client.changed] == [
        ("light", "Guest Bedroom", "Ceiling"), ("light", "Upstairs Hallway", "Spot")]


async def test_a_light_the_room_does_not_have_is_asked_about_not_the_whole_room():
    hue = _home({"Guest Bedroom": ["Ceiling", "Reading Lamp"]})
    with pytest.raises(ToolError, match=r"no light called 'spot' in Guest Bedroom\. Its lights: "
                                        "Ceiling, Reading Lamp"):
        await hue.set_lights("guest bedroom spot", on=False)
    assert hue.client.log == []
    # A stray letter is not a light's name: this is still the whole room.
    await hue.set_lights("the guest bedroom's lights", on=False)
    assert hue.client.log == [("set_state", "Guest Bedroom", {"on": False})]


async def test_a_scene_in_several_rooms_asks_which_room(hue):
    with pytest.raises(ToolError,
                       match=r"'Relax' in each of Bedroom, Living Room\. Which room") as e:
        await hue.activate_scene("relax")
    assert e.value.final and hue.client.log == []
    await hue.activate_scene("nightlight")  # only the bedroom has it
    assert hue.client.log == [("recall_scene", "Bedroom", "Nightlight")]


async def test_a_scene_in_several_rooms_is_that_of_the_room_it_is_asked_for_in(hue):
    room("bedroom")
    await hue.activate_scene("relax")
    await hue.activate_scene("relax", room="living room")  # a room that is named is meant
    await hue.activate_scene("movie")  # the bedroom has none: the one room that has
    assert hue.client.log == [("recall_scene", "Bedroom", "Relax"),
                              ("recall_scene", "Living Room", "Relax"),
                              ("recall_scene", "Living Room", "Movie")]
    room("office")  # no help: it has no scene of that name
    with pytest.raises(ToolError, match="Which room"):
        await hue.activate_scene("relax")


async def test_a_failed_undo_is_tried_again_next_time(hue):
    await hue.set_lights("kitchen", on=False)
    await hue.set_lights("bedroom", on=False)
    working = hue.client.restore

    async def out_of_order(snapshot):
        raise ToolError("the bridge did not answer", final=True)

    hue.client.restore = out_of_order
    with pytest.raises(ToolError):
        await hue.undo_lights()
    hue.client.restore = working
    assert "Bedroom restored" in await hue.undo_lights()
    assert "Kitchen restored" in await hue.undo_lights()


@pytest.mark.parametrize(("on", "meant"), [("false", False), ("False", False), ("off", False),
                                           ("true", True), (1, True), (0, False)])
async def test_on_written_as_text_means_what_it_says(hue, on, meant):
    await hue.set_lights("kitchen", on=on)
    assert hue.client.log == [("set_state", "Kitchen", {"on": meant})]


async def test_on_that_is_neither_true_nor_false_is_refused(hue):
    with pytest.raises(ToolError, match="'on' must be true or false"):
        await hue.set_lights("kitchen", on="dim")
    assert hue.client.log == []


async def test_get_lights_with_no_target_given_as_null_means_all(hue):
    assert await hue.get_lights(None) == await hue.get_lights("all")


async def test_brightness_turns_group_on(hue):
    await hue.set_lights("the living room", brightness=30)
    assert hue.client.log == [("set_state", "Living Room", {"brightness": 30.0, "on": True})]


async def test_zero_brightness_means_off(hue):
    await hue.set_lights("kitchen", brightness=0)
    assert hue.client.log == [("set_state", "Kitchen", {"on": False})]


async def test_color_and_white(hue):
    await hue.set_lights("bedroom", color="blue")
    await hue.set_lights("bedroom", color="warm")
    assert hue.client.log[0][2] == {"color_xy": (0.153, 0.06), "on": True}
    assert hue.client.log[1][2] == {"color_temp": 400, "on": True}


async def test_all_and_single_light(hue):
    await hue.set_lights("all", on=False)
    await hue.set_lights("desk lamp", on=True)
    assert [entry[1] for entry in hue.client.log] == ["all", "Desk Lamp"]


async def test_a_light_named_with_its_room_is_found_in_that_room(hue):
    await hue.set_lights("Kitchen Ceiling", on=False)
    await hue.set_lights("the living room sofa light", on=True)
    assert [entry[1] for entry in hue.client.log] == ["Ceiling", "Sofa Light"]


async def test_unknown_target_lists_names(hue):
    with pytest.raises(ToolError, match="Living Room"):
        await hue.set_lights("garage", on=True)


async def test_scene_is_scoped_to_room(hue):
    await hue.activate_scene("relax", room="bedroom")
    assert hue.client.log == [("recall_scene", "Bedroom", "Relax")]


async def test_undo_restores_most_recent_change_first(hue):
    await hue.set_lights("kitchen", on=False)
    await hue.activate_scene("movie", room="living room")
    await hue.undo_lights()
    await hue.undo_lights()
    assert hue.client.log[2:] == [("restore", "Living Room"), ("restore", "Kitchen")]
    with pytest.raises(ToolError, match="no earlier"):
        await hue.undo_lights()


async def test_a_change_that_failed_is_not_what_undo_puts_back(hue):
    await hue.set_lights("kitchen", on=False)

    async def out_of_order(target, **state):
        raise ToolError("the bridge did not answer")

    working, hue.client.set_state = hue.client.set_state, out_of_order
    with pytest.raises(ToolError):
        await hue.set_lights("bedroom", on=True)
    hue.client.set_state = working
    assert "Kitchen restored" in await hue.undo_lights()


async def test_a_scene_is_not_looked_for_in_another_room(hue):
    with pytest.raises(ToolError, match="'office' has no scenes"):
        await hue.activate_scene("relax", room="office")
    assert hue.client.log == []


async def test_get_lights_for_the_whole_home(hue):
    assert (await hue.get_lights("all")).count(": on 60%") == 8


async def test_get_lights(hue):
    assert await hue.get_lights("office") == "Desk Lamp: on 60%"
