import asyncio
import logging
import threading
from types import SimpleNamespace

import pytest
import requests
from hobo.fakes import (
    FAVORITES,
    FakeDiscovery,
    FakeHue,
    FakeSpeaker,
    FakeSpotify,
    fake_favorite,
    fake_sonos,
    fake_speakers,
)
from hobo.tools.base import ToolError, cap, here, match_name, turn_number, utterance
from hobo.tools.lights import Lights
from hobo.tools.sonos import Sonos


@pytest.fixture
def hue():
    return Lights(FakeHue())


@pytest.fixture
def sonos():
    log: list = []
    s = fake_sonos(log, FAVORITES)
    s.log = log
    return s


def room(name: str, said: str = "") -> None:
    """Say which room the bindle that is spoken to is in, and what was said to it. For
    the test that calls it only: each runs as a task, with context variables of its own."""
    here.set(name)
    utterance.set(said)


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
    with pytest.raises(ToolError, match="no light called 'spot' in Guest Bedroom. Its lights: "
                                        "Ceiling, Reading Lamp"):
        await hue.set_lights("guest bedroom spot", on=False)
    assert hue.client.log == []
    # A stray letter is not a light's name: this is still the whole room.
    await hue.set_lights("the guest bedroom's lights", on=False)
    assert hue.client.log == [("set_state", "Guest Bedroom", {"on": False})]


async def test_a_scene_in_several_rooms_asks_which_room(hue):
    with pytest.raises(ToolError, match="'Relax' in each of Bedroom, Living Room. Which room") as e:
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


async def test_control_without_room_uses_what_is_playing(sonos):
    await sonos.sonos_control("pause")
    assert sonos.log == [("pause", "Kitchen")]


async def test_stop_means_pause_so_it_can_resume(sonos):
    assert await sonos.sonos_control("stop", room="kitchen") == "OK: music paused in Kitchen"
    assert await sonos.sonos_control("play", room="kitchen") == "OK: play in Kitchen"
    assert sonos.log == [("pause", "Kitchen"), ("play", "Kitchen")]


async def test_shuffle_is_turned_on_and_off_where_the_music_plays(sonos):
    assert await sonos.sonos_control("shuffle") == "OK: shuffle is on in Kitchen"
    assert await sonos.sonos_control("shuffle_off", room="kitchen") == (
        "OK: shuffle is off in Kitchen")
    assert sonos.log == [("shuffle", "Kitchen", True), ("shuffle", "Kitchen", False)]


async def test_repeat_is_set_for_the_queue_or_one_song_and_leaves_shuffle_alone(sonos):
    kitchen = sonos.speakers[1]
    await sonos.sonos_control("shuffle")
    assert await sonos.sonos_control("repeat") == "OK: repeat is on in Kitchen"
    assert kitchen.play_mode == "SHUFFLE"  # Sonos' name for shuffle with repeat
    assert await sonos.sonos_control("repeat_one") == (
        "OK: the song now playing repeats in Kitchen")
    assert await sonos.sonos_control("repeat_off") == "OK: repeat is off in Kitchen"
    assert kitchen.play_mode == "SHUFFLE_NOREPEAT"
    assert sonos.log[1:] == [("repeat", "Kitchen", True), ("repeat", "Kitchen", "ONE"),
                             ("repeat", "Kitchen", False)]


async def test_shuffle_goes_where_the_music_is_not_to_a_silent_room_nobody_said(sonos):
    token = utterance.set("Put the playlist in shuffle.")
    try:  # the model names a room for this, and the kitchen is what plays
        assert await sonos.sonos_control("shuffle", room="bedroom") == (
            "OK: shuffle is on in Kitchen")
        utterance.set("Put the playlist in the bedroom in shuffle.")
        assert await sonos.sonos_control("shuffle", room="bedroom") == (
            "OK: shuffle is on in Bedroom")
        # A room from earlier in the conversation, where music plays, is kept.
        utterance.set("Shuffle it.")
        sonos.speakers[0].state = "PLAYING"
        assert await sonos.sonos_control("shuffle", room="bedroom") == (
            "OK: shuffle is on in Bedroom")
    finally:
        utterance.reset(token)


async def test_shuffle_that_the_speaker_refuses_is_said_not_to_be_on(sonos):
    sonos.speakers[1].fixed_order = True  # a radio station
    with pytest.raises(ToolError, match="the speaker in Kitchen refuses shuffle") as e:
        await sonos.sonos_control("shuffle")
    assert e.value.final and sonos.log == []


async def test_source_that_cannot_pause_is_stopped(sonos):
    sonos.speakers[1].can_pause = False
    await sonos.sonos_control("pause", room="kitchen")
    assert sonos.log == [("stop", "Kitchen")]


async def test_play_that_does_not_start_is_reported(sonos, monkeypatch):
    monkeypatch.setattr("hobo.tools.sonos_queue.PLAY_CHECK_SECONDS", 0.0)
    speaker = sonos.speakers[2]
    speaker.can_resume = False
    speaker.track_uri = "x-sonos-vli:RINCON_1:2,spotify:abc"
    with pytest.raises(ToolError, match="did NOT start in Living Room.*Spotify"):
        await sonos.sonos_control("play", room="living room")
    speaker.track_uri = ""
    with pytest.raises(ToolError, match="nothing is queued"):
        await sonos.sonos_control("play", room="living room")


async def test_without_a_room_uses_what_was_just_paused(sonos):
    await sonos.sonos_control("pause")
    await sonos.sonos_control("play")
    assert sonos.log == [("pause", "Kitchen"), ("play", "Kitchen")]


async def test_without_a_room_asks_when_two_groups_are_paused(sonos):
    for speaker in sonos.speakers[:2]:
        speaker.state = "PAUSED_PLAYBACK"
    with pytest.raises(ToolError, match="Which room"):
        await sonos.sonos_control("play")


async def test_music_is_started_in_the_room_it_is_asked_for_in():
    s, _ = _spotify_sonos()
    room("the living room")  # the kitchen is playing, and is not what "play" is about
    assert await s.sonos_play_music("jazz") == (
        "OK: playing the playlist Jazz Classics in Living Room")
    assert "in Bedroom" in await s.sonos_play_music("jazz", room="bedroom")  # named: meant
    room("garage")  # no speaker there: as for a bindle that has no room
    with pytest.raises(ToolError, match="Which room"):  # music is on in two by now
        await s.sonos_play_music("jazz")


async def test_what_is_playing_is_the_music_meant_in_the_users_room_first(sonos):
    _, kitchen, living = sonos.speakers
    room("living room")
    await sonos.sonos_control("pause")  # nothing plays here: the kitchen's is meant
    await sonos.sonos_volume(change=5)  # ...and what was just paused, when nothing plays
    assert sonos.log == [("pause", "Kitchen"), ("volume", "Kitchen", 25)]
    del sonos.log[:]
    kitchen.state = living.state = "PLAYING"  # in both: the one the user hears
    await sonos.sonos_control("next")
    await sonos.sonos_volume(level=40)
    assert sonos.log == [("next", "Living Room"), ("volume", "Living Room", 40)]
    room("bedroom")  # in two rooms and not in this one: which is not known
    with pytest.raises(ToolError, match="Which room"):
        await sonos.sonos_control("pause")


async def test_play_is_not_about_music_that_plays_in_another_room(sonos):
    bedroom, _, living = sonos.speakers
    room("living room")
    living.state = "PAUSED_PLAYBACK"
    await sonos.sonos_control("play")  # the kitchen plays on; this room's is put back on
    assert sonos.log == [("play", "Living Room")]
    living.state, bedroom.state = "STOPPED", "PAUSED_PLAYBACK"
    await sonos.sonos_control("play")  # nothing to put back on here: what was paused
    assert sonos.log[-1] == ("play", "Bedroom")


async def test_with_no_music_anywhere_the_users_room_is_the_one_meant(sonos):
    sonos.speakers[1].state = "STOPPED"
    with pytest.raises(ToolError, match="Which room"):
        await sonos.sonos_volume(level=20)
    room("bedroom")
    await sonos.sonos_volume(level=20)
    assert sonos.log == [("volume", "Bedroom", 20)]


class _Away:
    """What a speaker that is unplugged, asleep or off the network does when asked."""

    def __get__(self, speaker, owner):
        raise ConnectionError(f"{speaker._name} does not answer")

    def __set__(self, speaker, value):  # a data descriptor: above what the fake holds
        pass


async def test_a_speaker_that_does_not_answer_does_not_hide_the_music_in_the_others(sonos):
    bedroom = sonos.speakers[0]
    bedroom._name = bedroom.player_name
    bedroom.__class__ = type("AwaySpeaker", (type(bedroom),),
                             {"group": _Away(), "player_name": _Away()})
    bedroom._player_name = "Bedroom"  # what SoCo last heard it called
    room("kitchen", "Pause the music.")
    assert await sonos.sonos_control("pause") == "OK: music paused in Kitchen"
    await sonos.sonos_volume(change=5)
    assert sonos.log == [("pause", "Kitchen"), ("volume", "Kitchen", 25)]
    assert (await sonos.sonos_status()).startswith("Bedroom: not answering; Kitchen: paused")
    with pytest.raises(ToolError, match="Sonos error"):  # unless it is the one asked about
        await sonos.sonos_status(room="bedroom")


def _away(speaker) -> None:
    """Unplug the speaker: from now on it answers nothing (`_Away`)."""
    speaker._name = speaker._player_name = speaker.player_name
    speaker.__class__ = type("AwaySpeaker", (type(speaker),),
                             {"group": _Away(), "player_name": _Away()})


def test_a_speaker_that_does_not_answer_does_not_hide_what_the_others_play(sonos):
    # SoCo asks the speaker itself its name, and whether it is a room, when it has not
    # lately: the dashboard heard nothing of any room while the first one was away.
    bedroom = sonos.speakers[0]
    _away(bedroom)
    type(bedroom).is_visible = _Away()
    assert [(r["room"], r["state"]) for r in sonos.playing()] == [
        ("Bedroom", "not answering"), ("Kitchen", "playing"), ("Living Room", "stopped")]


async def test_the_tv_and_a_line_in_are_named_though_sonos_gives_them_no_title(sonos):
    # A TV into the soundbar takes it over, from music too; it was "No title" playing.
    living_room, bedroom = sonos.speakers[2], sonos.speakers[0]
    living_room.state = bedroom.state = "PLAYING"
    living_room.track_uri = "x-sonos-htastream:RINCON_X01400:spdif"
    bedroom.track_uri = "x-rincon-stream:RINCON_Y01400"
    playing = {r["room"]: (r["title"], r["artist"]) for r in sonos.playing()}
    assert playing == {"Bedroom": ("Line-in", ""), "Kitchen": ("Blue in Green", "Miles Davis"),
                       "Living Room": ("TV", "")}
    assert (await sonos.sonos_status(room="living room")) == "Living Room: playing, volume 20, TV"


async def test_what_is_done_in_every_room_is_said_beside_what_failed(sonos):
    kitchen = sonos.speakers[1]
    kitchen.can_pause = False  # and its stop fails too: a speaker that has just gone
    kitchen.stop = lambda: (_ for _ in ()).throw(ConnectionError("Kitchen does not answer"))
    sonos.speakers[2].state = "PLAYING"
    answer = await sonos.sonos_control("pause", "everywhere")
    assert answer == ("Done only in part: music paused in Living Room. "
                      "NOT done in Kitchen (Kitchen does not answer).")
    assert sonos.log == [("pause", "Living Room")]
    sonos.speakers[2].state = "STOPPED"
    with pytest.raises(ToolError, match="NOT done in any room") as failed:
        await sonos.sonos_control("pause", "everywhere")
    assert failed.value.final


async def test_one_room_that_does_not_answer_does_not_stop_the_others_in_every_room(sonos):
    _away(sonos.speakers[0])
    assert await sonos.sonos_volume(room="all rooms", level=30) == (
        "Done only in part: Kitchen volume 30, Living Room volume 30; Bedroom did not answer")
    s, log = _link_sonos()
    _away(s.speakers[0])  # the room the others joined, before
    assert await s.sonos_play_music("musik", "playlist", room="all") == (
        "OK: playing musik in all rooms but Bedroom, which did not answer")
    assert log[0] == ("join", "Living Room", "Kitchen")


class _NotOnTheLoop:
    """A speaker's name, which SoCo may ask the network for: asked on the event loop, it
    would hold up every bindle while one speaker is slow to answer. Noted, not raised:
    `_name_of` takes an error for a speaker that is away."""

    def __init__(self) -> None:
        self.asked_on_the_loop: list[str] = []

    def __get__(self, speaker, owner):
        try:
            asyncio.get_running_loop()
            self.asked_on_the_loop.append(speaker._name)
        except RuntimeError:
            pass
        return speaker._name

    def __set__(self, speaker, value):
        speaker._name = value


async def test_the_speakers_are_not_asked_anything_on_the_event_loop(sonos):
    name = _NotOnTheLoop()
    for speaker in sonos.speakers:
        speaker._name = speaker.player_name
        speaker.__class__ = type("Slow", (type(speaker),), {"player_name": name})
    room("kitchen", "Pause the music in the kitchen and turn it up.")
    await sonos.sonos_control("pause", room="kitchen")
    await sonos.sonos_control("next", room="everywhere")
    await sonos.sonos_volume(room="kitchen", change=5)
    await sonos.sonos_volume(room="all", change=5)
    room("kitchen", "Play some music.")
    await sonos.sonos_play_music("music")
    assert ("pause", "Kitchen") in sonos.log and ("play", "Kitchen") in sonos.log
    assert name.asked_on_the_loop == []


@pytest.mark.parametrize("change, level, volume", [("+10", None, 30), ("-5", None, 15),
                                                   (None, "40%", 40), (None, 55.0, 55)])
async def test_a_volume_given_as_text_is_taken_as_the_number_it_is(sonos, change, level,
                                                                   volume):
    await sonos.sonos_volume(room="kitchen", change=change, level=level)
    assert sonos.log == [("volume", "Kitchen", volume)]


async def test_a_volume_that_is_no_number_is_said_to_the_model(sonos):
    with pytest.raises(ToolError, match="change must be a number, not 'louder'"):
        await sonos.sonos_volume(room="kitchen", change="louder")


async def test_the_users_room_given_by_the_model_unsaid_is_not_taken_as_named(sonos):
    # The model knows where the user is, and may give that room for "pause the music".
    room("living room", "Pause the music.")
    await sonos.sonos_control("pause", room="Living Room")
    await sonos.sonos_volume(room="Living Room", change=5)
    assert sonos.log == [("pause", "Kitchen"), ("volume", "Kitchen", 25)]
    room("living room", "Pause the music in the living room.")
    await sonos.sonos_control("pause", room="Living Room")
    assert sonos.log[-1] == ("pause", "Living Room")


@pytest.mark.parametrize("said, where", [
    # As `hobo-eval` had it: the living room's speaker was paused, with nothing on there,
    # and the music played on in the kitchen.
    ("Dim the living room to 20 percent and pause the music.", "Kitchen"),
    ("Turn off the living room lights and pause the music.", "Kitchen"),
    # Said of the music too, it is the room meant.
    ("Dim the living room and pause the music in the living room.", "Living Room"),
    ("Pause the music in the living room.", "Living Room"),
])
async def test_a_room_said_only_of_the_lights_is_not_the_musics(sonos, said, where):
    room("", said)
    await sonos.sonos_control("pause", room="Living Room")
    await sonos.sonos_volume(room="Living Room", change=5)
    assert sonos.log[0] == ("pause", where) and sonos.log[1][:2] == ("volume", where)


async def test_volume_level_and_change(sonos):
    await sonos.sonos_volume(room="kitchen", level=35)
    await sonos.sonos_volume(change=-10)
    assert sonos.log == [("volume", "Kitchen", 35), ("volume", "Kitchen", 25)]


async def test_surround_speakers_are_not_named_or_set_as_rooms_of_their_own(sonos):
    tv = sonos.speakers[2]
    surround = type(tv)("Living Room", sonos.log)
    surround.is_visible = False
    tv.group.members = [tv, surround]
    assert await sonos.sonos_control("pause", "living room") == "OK: music paused in Living Room"
    tv.state = "PLAYING"
    sonos.speakers[1].state = "STOPPED"
    await sonos.sonos_volume(level=30)
    assert sonos.log.count(("volume", "Living Room", 30)) == 1


async def test_volume_is_clamped(sonos):
    await sonos.sonos_volume(room="bedroom", change=500)
    assert sonos.log == [("volume", "Bedroom", 100)]


async def test_play_saved(sonos):
    result = await sonos.sonos_play_music("swiss jazz radio", room="living room")
    assert result == "OK: playing Radio Swiss Jazz in Living Room"
    assert sonos.log == [("play_uri", "Living Room", "x-radio:Radio Swiss Jazz")]


def _link_sonos(gate=None):
    """`gate`: a threading.Event the speaker waits for before it has queued the link."""
    log: list = []

    def add_link(speaker, link):
        if gate:
            gate.wait(5)
        speaker.queue_size = 40
        log.append(("add_link", speaker.player_name, link))

    s = fake_sonos(log, add_link=add_link,
                   links={"musik": "https://open.spotify.com/playlist/abc"})
    return s, log


async def test_play_saved_link_from_config_is_shuffled():
    s, log = _link_sonos()
    assert await s.sonos_play_music("Music", room="bedroom") == "OK: playing musik in Bedroom"
    assert log == [("clear_queue", "Bedroom"),
                   ("add_link", "Bedroom", "https://open.spotify.com/playlist/abc"),
                   ("play_from_queue", "Bedroom")]
    assert s.speakers[0].play_mode == "SHUFFLE_NOREPEAT"


async def test_plain_play_music_resumes_instead_of_starting_the_musik_playlist():
    s, log = _link_sonos()
    token = utterance.set("Start the music in bedroom.")
    try:
        assert await s.sonos_play_music("music", room="bedroom") == "OK: play in Bedroom"
        assert log == [("play", "Bedroom")]
        del log[:]
        utterance.set("Start the playlist music in bedroom.")
        assert await s.sonos_play_music("music", room="bedroom") == "OK: playing musik in Bedroom"
    finally:
        utterance.reset(token)


@pytest.mark.parametrize("said, name", [
    # As a model passed them on.
    ("Start the playlist music in bedroom.", "playlist music"),
    ("put on the music playlist in the bedroom", "music playlist"),
    ("Start to play list music in bedroom.", "list music"),
])
async def test_the_kind_is_no_part_of_the_name(said, name):
    s, _ = _link_sonos()
    token = utterance.set(said)
    try:
        assert await s.sonos_play_music(name, room="bedroom") == "OK: playing musik in Bedroom"
    finally:
        utterance.reset(token)


def test_a_name_of_the_users_own_with_the_kind_in_it_is_kept():
    s = fake_sonos([], links={"Party Playlist": "spotify:playlist:x", "jobb": "spotify:playlist:y"})
    assert s._without_kind("party playlist") == "party playlist"
    assert s._without_kind("playlist party") == "playlist party"  # the same words
    assert s._without_kind("playlist jobb") == "jobb"


async def test_plain_play_music_starts_the_playlist_when_nothing_can_resume(monkeypatch):
    monkeypatch.setattr("hobo.tools.sonos_queue.PLAY_CHECK_SECONDS", 0.0)
    s, _ = _link_sonos()
    s.speakers[0].can_resume = False
    token = utterance.set("play music in the bedroom")
    try:
        assert await s.sonos_play_music("music", room="bedroom") == "OK: playing musik in Bedroom"
    finally:
        utterance.reset(token)


async def test_playlist_still_starts_when_the_queue_request_times_out():
    log: list = []

    def add_link(speaker, link):
        speaker.queue_size = 4162  # the speaker finished; only our request gave up
        raise requests.exceptions.ReadTimeout("timed out")

    s = fake_sonos(log, links={"musik": "spotify:playlist:x"}, add_link=add_link)
    assert await s.sonos_play_music("musik", room="bedroom") == "OK: playing musik in Bedroom"
    assert log[-1] == ("play_from_queue", "Bedroom")


async def test_same_link_again_does_not_reload_the_queue():
    s, log = _link_sonos()
    await s.sonos_play_music("musik", room="bedroom")
    await s.sonos_control("pause", room="bedroom")
    del log[:]
    await s.sonos_play_music("musik", room="bedroom")
    assert log == [("play_from_queue", "Bedroom")]


async def test_long_playlist_answers_before_it_has_loaded(monkeypatch):
    monkeypatch.setattr("hobo.tools.sonos_queue.LOAD_WAIT_SECONDS", 0.01)
    queued = threading.Event()
    s, log = _link_sonos(gate=queued)
    result = await s.sonos_play_music("musik", room="bedroom")
    assert "is loading in Bedroom" in result and ("play_from_queue", "Bedroom") not in log
    queued.set()
    async with asyncio.timeout(2):
        while not log or log[-1] != ("play_from_queue", "Bedroom"):  # it starts by itself
            await asyncio.sleep(0.005)


def _spotify_sonos():
    log: list = []
    s = fake_sonos(log, ["Radio Swiss Jazz"], spotify=FakeSpotify(),
                   links={"party": "https://open.spotify.com/playlist/abc?si=x"})
    return s, log


async def test_own_playlist_starts_on_one_track_then_fills_the_queue():
    s, log = _spotify_sonos()
    result = await s.sonos_play_music("music", kind="playlist", room="bedroom")
    assert result == "OK: playing the playlist musik in Bedroom"
    assert log == [("queue", "Bedroom", "spotify:playlist:musik#1", 1),
                   ("play_from_queue", "Bedroom"),
                   ("drop", "Bedroom", 1, 3),  # the queue from before
                   ("queue", "Bedroom", "spotify:playlist:musik#2", 4)]


@pytest.mark.parametrize("name, kind", [
    ("Free Bird by Lynyrd Skynyrd", "song"),  # as a model passed it on
    ("free bird by lynyrd skynyrd", None),
    ("Take Me Back To Eden by Sleep Token", "album"),
])
async def test_a_song_or_album_said_with_its_artist_is_found(name, kind):
    s, _ = _spotify_sonos()
    result = await s.sonos_play_music(name, kind=kind, room="bedroom")
    assert result.startswith(("OK: playing the song Free Bird by Lynyrd Skynyrd",
                              "OK: playing the album Take Me Back To Eden by Sleep Token"))


def test_by_in_a_title_is_not_an_artist_unless_one_matches():
    s, _ = _spotify_sonos()
    assert s._by_artist("Free Bird by Somebody Else", "song") is None
    assert s._by_artist("Stand by Me", "song") is None
    assert s._by_artist("Jazz Classics by Spotify", "playlist") is None  # songs and albums


async def test_the_rest_of_a_long_playlist_is_read_and_queued_once_the_music_plays():
    log: list = []

    class LongPlaylists(FakeSpotify):
        def tracks(self, item, shuffle):
            yield [f"{item.id}#{n}" for n in range(1, 4)]
            log.append("read the rest")
            yield [f"{item.id}#{n}" for n in range(4, 24)]

    s = fake_sonos(log, spotify=LongPlaylists())
    await s.sonos_play_music("musik", room="bedroom")
    assert log == [("queue", "Bedroom", "spotify:playlist:musik#1", 1),
                   ("play_from_queue", "Bedroom"),
                   ("drop", "Bedroom", 1, 3),
                   ("queue", "Bedroom", "spotify:playlist:musik#2", 2),
                   "read the rest",
                   ("queue", "Bedroom", "spotify:playlist:musik#4", 8),
                   ("queue", "Bedroom", "spotify:playlist:musik#12", 8),
                   ("queue", "Bedroom", "spotify:playlist:musik#20", 4)]
    assert s.speakers[0].queue_size == 23


async def test_other_music_started_meanwhile_leaves_the_rest_of_a_playlist_unread():
    log: list = []

    class LongPlaylists(FakeSpotify):
        def tracks(self, item, shuffle):
            yield [f"{item.id}#{n}" for n in range(1, 4)]
            log.append("read the rest")
            yield [f"{item.id}#4"]

    s = fake_sonos(log, spotify=LongPlaylists())
    real_add = s._add_tracks

    def add_then_switch(speaker, ids):
        real_add(speaker, ids)
        s._generation[speaker.uid] += 1  # the user asks for something else

    s._add_tracks = add_then_switch
    await s.sonos_play_music("musik", room="bedroom")
    assert "read the rest" not in log


async def test_a_playlist_not_the_users_is_looked_for_on_spotify():
    s, _ = _spotify_sonos()
    assert await s.sonos_play_music("cozy dinner", kind="playlist", room="kitchen") == (
        "OK: playing the playlist Cozy Dinner in Kitchen")


async def test_name_is_looked_up_as_playlist_then_station_then_artist_song_album():
    s, log = _spotify_sonos()
    assert "the playlist Jobb" in await s.sonos_play_music("jobb", room="kitchen")
    assert "Radio Swiss Jazz" in await s.sonos_play_music("radio swiss jazz", room="kitchen")
    assert "top tracks by Sleep Token" in await s.sonos_play_music("sleep token", room="kitchen")
    assert "the song Free Bird by Lynyrd Skynyrd" in await s.sonos_play_music(
        "free bird", room="kitchen")
    assert "the album Take Me Back To Eden by Sleep Token" in await s.sonos_play_music(
        "take me back to eden", room="kitchen")
    assert ("queue", "Kitchen", "spotify:track:Free Bird", 1) in log


async def test_a_genre_plays_a_playlist_and_one_of_spotifys_own_first():
    s, log = _spotify_sonos()
    # Not the first playlist found, which is somebody else's, and not the radio station
    # with the word in its name.
    for said in ("jazz", "some jazz", "jazz music"):
        assert "the playlist Jazz Classics" in await s.sonos_play_music(said, room="kitchen")
    assert ("queue", "Kitchen", "spotify:playlist:Jazz Classics#1", 1) in log
    assert not [entry for entry in log if entry[0] == "play_uri"]
    assert "Radio Swiss Jazz" in await s.sonos_play_music("radio swiss jazz", room="kitchen")


async def test_among_spotifys_own_the_title_decides():
    s, _ = _spotify_sonos()
    # "rave" is found first for it, and is Spotify's too.
    assert "the playlist Trance Classics" in await s.sonos_play_music("trance", room="kitchen")


async def test_a_genre_spotify_has_no_playlist_of_its_own_for_plays_the_first_found():
    s, _ = _spotify_sonos()
    assert "the playlist Best Blues" in await s.sonos_play_music("blues", room="kitchen")


async def test_the_users_own_playlist_goes_before_spotifys_for_a_genre():
    s, _ = _spotify_sonos()
    s.spotify.CATALOGUE = {**s.spotify.CATALOGUE, "playlist": [("Hip Hop Mix", "Spotify")]}
    assert "the playlist Hip Hop in" in await s.sonos_play_music("hip hop", room="kitchen")


async def test_a_genre_is_one_whatever_kind_the_model_made_of_it():
    s, _ = _spotify_sonos()
    s.spotify.CATALOGUE = {**s.spotify.CATALOGUE, "artist": [("Jazz", "")],
                           "track": [("Jazz", "Someone")]}
    for kind in (None, "artist", "song", "station"):
        assert "the playlist Jazz Classics" in await s.sonos_play_music(
            "jazz", kind=kind, room="kitchen")


async def test_a_name_that_only_ends_in_a_genre_is_not_one():
    s, _ = _spotify_sonos()
    s.spotify.CATALOGUE = {**s.spotify.CATALOGUE, "track": [("Jailhouse Rock", "Elvis Presley")],
                           "playlist": [("Rock Classics", "Spotify")]}
    assert "the song Jailhouse Rock" in await s.sonos_play_music("jailhouse rock",
                                                                 room="kitchen")
    assert "the playlist Rock Classics" in await s.sonos_play_music("rock", room="kitchen")


async def test_a_mood_the_model_calls_a_genre_plays_a_playlist():
    s, _ = _spotify_sonos()
    assert "the playlist Cozy Dinner" in await s.sonos_play_music(
        "cozy dinner", kind="genre", room="kitchen")


async def test_a_station_the_model_calls_a_genre_is_still_the_station():
    s, _ = _spotify_sonos()
    assert "Radio Swiss Jazz" in await s.sonos_play_music("swiss jazz", kind="genre",
                                                          room="kitchen")
    token = utterance.set("play jazz radio in the kitchen")
    try:
        assert "Radio Swiss Jazz" in await s.sonos_play_music("jazz", room="kitchen")
    finally:
        utterance.reset(token)


async def test_a_genre_without_spotify_is_looked_for_among_the_favorites():
    s = fake_sonos([], ["Radio Swiss Jazz"])
    assert "Radio Swiss Jazz" in await s.sonos_play_music("jazz", room="kitchen")


async def test_kind_limits_where_a_name_is_looked_up():
    s, _ = _spotify_sonos()
    with pytest.raises(ToolError, match="Found nothing called 'sleep token'"):
        await s.sonos_play_music("sleep token", kind="station", room="kitchen")
    # A wrong guess at the kind still finds the artist.
    for kind in ("artist", "playlist", "album"):
        assert "top tracks by" in await s.sonos_play_music("sleep token", kind=kind,
                                                           room="kitchen")


async def test_configured_spotify_link_uses_the_fast_start():
    s, log = _spotify_sonos()
    assert await s.sonos_play_music("party", room="living room") == (
        "OK: playing the playlist party in Living Room")
    assert log[0] == ("queue", "Living Room", "spotify:playlist:abc#1", 1)


async def test_new_music_is_jumped_to_and_the_earlier_queue_removed_afterwards():
    # Clearing the queue first leaves a real speaker playing the old song.
    s, log = _spotify_sonos()
    bedroom = s.speakers[0]
    bedroom.queue_size, bedroom.state = 5, "PLAYING"
    await s.sonos_play_music("musik", room="bedroom")
    assert ("clear_queue", "Bedroom") not in log and bedroom.position == 5
    assert log[:3] == [("queue", "Bedroom", "spotify:playlist:musik#1", 1),
                       ("play_from_queue", "Bedroom"), ("drop", "Bedroom", 1, 5)]


async def test_a_refused_track_is_replaced_by_the_next_one(monkeypatch):
    monkeypatch.setattr("hobo.tools.sonos_queue.START_CHECK_SECONDS", 0.0)
    s, log = _spotify_sonos()
    s.speakers[0].refuse = 1
    assert "the playlist musik" in await s.sonos_play_music("musik", room="bedroom")
    queued = [e for e in log if e[0] == "queue"]
    assert queued == [("queue", "Bedroom", "spotify:playlist:musik#1", 1),
                      ("queue", "Bedroom", "spotify:playlist:musik#2", 1),
                      ("queue", "Bedroom", "spotify:playlist:musik#3", 3)]  # #1 is left out


async def test_gives_up_honestly_when_the_speaker_refuses_everything(monkeypatch):
    monkeypatch.setattr("hobo.tools.sonos_queue.START_CHECK_SECONDS", 0.0)
    s, log = _spotify_sonos()
    s.speakers[0].refuse = 99
    with pytest.raises(ToolError, match="refused 3 tracks in a row") as e:
        await s.sonos_play_music("musik", room="bedroom")
    assert e.value.final and len([x for x in log if x[0] == "queue"]) == 3


async def test_starting_something_else_stops_the_previous_top_up():
    s, log = _spotify_sonos()
    speaker = s.speakers[0]
    real_add = s._add_tracks

    def add_then_switch(sp, ids):
        real_add(sp, ids)
        if len(log) == 1:  # right after the first track: the user asks for something else
            s._generation[speaker.uid] += 1

    s._add_tracks = add_then_switch
    await s.sonos_play_music("musik", room="bedroom")
    assert [e for e in log if e[0] == "queue"] == [
        ("queue", "Bedroom", "spotify:playlist:musik#1", 1)]


def _refusing(s, log: list, times: int):
    """Have the speaker refuse the first `times` batches after the track that starts."""
    from soco.exceptions import SoCoUPnPException

    real_add, refusals = s._add_tracks, [times]

    def add(sp, ids):
        if len(log) > 1 and refusals[0] > 0:  # not the first track: that one starts it
            refusals[0] -= 1
            log.append(("refused", sp.player_name))
            raise SoCoUPnPException("UPnP Error 800 received:  from 192.168.0.7", "800", "")
        real_add(sp, ids)

    s._add_tracks = add


async def test_a_batch_the_speaker_refuses_once_is_queued_on_the_next_try():
    # A Sonos Amp refused one batch near the end of a 4000-track playlist, and the
    # rest went unqueued.
    s, log = _spotify_sonos()
    _refusing(s, log, 1)
    await s.sonos_play_music("musik", room="bedroom")
    assert [e[0] for e in log if e[0] in ("queue", "refused")] == ["queue", "refused", "queue"]
    assert s.speakers[0].queue_size == 5


async def test_a_speaker_that_keeps_refusing_is_given_up_on_without_a_traceback(caplog):
    s, log = _spotify_sonos()
    _refusing(s, log, 99)
    await s.sonos_play_music("musik", room="bedroom")
    assert [e[0] for e in log].count("refused") == 4  # the first try and three more
    assert "kept refusing" in caplog.text and "Traceback" not in caplog.text


async def test_a_speaker_that_now_follows_another_room_is_not_tried_again(caplog):
    # Grouped in the Sonos app, so Hobo did not know: it refuses as "not a coordinator".
    caplog.set_level(logging.INFO, logger="hobo.tools.sonos")
    s, log = _spotify_sonos()
    bedroom, kitchen, _ = s.speakers
    _refusing(s, log, 99)
    real_add = s._add_tracks

    def add(sp, ids):
        if len(log) > 1:  # the music has started: now the user groups the rooms
            bedroom.group = SimpleNamespace(coordinator=kitchen, members=[kitchen, bedroom])
        real_add(sp, ids)

    s._add_tracks = add
    await s.sonos_play_music("musik", room="bedroom")
    assert [e[0] for e in log].count("refused") == 1
    assert "now plays with Kitchen" in caplog.text and "kept refusing" not in caplog.text


async def test_play_saved_with_unknown_name_starts_nothing(sonos):
    with pytest.raises(ToolError, match="Found nothing called 'Music'") as e:
        await sonos.sonos_play_music("Music")
    assert e.value.final and sonos.log == []


async def test_rejected_station_address_falls_back_to_classic_tunein():
    log: list = []
    speakers = fake_speakers(log)
    stale = "x-sonosapi-stream:s6814?sid=333&flags=32&sn=14"
    speakers[1].rejected_uris = {stale}
    s = Sonos(speakers, [fake_favorite("Radio Swiss Jazz", stale)])
    await s.sonos_play_music("radio swiss jazz", room="kitchen")
    assert log == [("play_uri", "Kitchen", "x-sonosapi-stream:s6814?sid=254&flags=32")]


def _unanswered():
    raise ConnectionError("Bedroom does not answer")


async def test_the_favorites_are_asked_of_a_speaker_that_answers(caplog):
    # Asked of the first speaker alone, one that was away failed every request for music
    # not among the favorites known, also what Spotify would have found.
    s, _ = _spotify_sonos()
    s.speakers[0].music_library = SimpleNamespace(get_sonos_favorites=_unanswered)
    for speaker in s.speakers[1:]:
        speaker.favorites = [*speaker.favorites, fake_favorite("Morning Coffee")]
    room("", "play sleep token in the kitchen")
    assert await s.sonos_play_music("Sleep Token", room="kitchen") == (
        "OK: playing top tracks by Sleep Token in Kitchen")
    room("", "play morning coffee in the kitchen")
    assert await s.sonos_play_music("Morning Coffee", room="kitchen") == (
        "OK: playing Morning Coffee in Kitchen")
    # With none that answers, those known are kept.
    for speaker in s.speakers:
        speaker.music_library = SimpleNamespace(get_sonos_favorites=_unanswered)
    assert [f.title for f in s.favorites(refresh=True)] == ["Radio Swiss Jazz", "Morning Coffee"]
    assert "no Sonos speaker answers" in caplog.text


def test_favorites_that_are_only_folders_are_left_out():
    folder = SimpleNamespace(title="Trending Now", reference=SimpleNamespace(resources=[]))
    library = SimpleNamespace(
        get_sonos_favorites=lambda: [fake_favorite("Radio Swiss Jazz"), folder])
    s = Sonos([SimpleNamespace(music_library=library)])
    assert [f.title for f in s.favorites()] == ["Radio Swiss Jazz"]


async def test_unknown_room_and_action(sonos):
    with pytest.raises(ToolError, match="Sonos rooms"):
        await sonos.sonos_control("pause", room="garage")
    with pytest.raises(ToolError, match="No Sonos room called 'bedroom 2'"):
        await sonos.sonos_control("pause", room="bedroom 2")
    with pytest.raises(ToolError, match="Unknown action"):
        await sonos.sonos_control("explode")


def _found_later(*later: str) -> tuple[Sonos, FakeDiscovery]:
    """The three speakers, and on the network these besides: plugged in or woken since
    they were looked for."""
    log: list = []
    network = FakeDiscovery()
    s = fake_sonos(log, find_speakers=network)
    network.answering = [*s.speakers, *(FakeSpeaker(name, log) for name in later)]
    s.log = log
    return s, network


async def test_a_speaker_come_since_is_looked_for_when_its_room_is_asked_for(monkeypatch):
    s, network = _found_later("Attic")
    room("kitchen", "Turn up the music in the attic.")
    assert await s.sonos_volume(room="attic", change=10) == "OK: Attic volume 30"
    assert network.looks == 1 and "Attic" in s.describe()
    # A room with no speaker at all is asked for too: not looked for at every command.
    for _ in range(2):
        with pytest.raises(ToolError, match="No Sonos room called 'garage'"):
            await s.sonos_volume(room="garage", change=10)
    assert network.looks == 1
    monkeypatch.setattr("hobo.tools.sonos.LOOK_ASKED_EVERY_S", 0.0)
    with pytest.raises(ToolError, match="No Sonos room called 'garage'"):
        await s.sonos_volume(room="garage", change=10)
    assert network.looks == 2 and s.log == [("volume", "Attic", 30)]  # tried once


async def test_the_speakers_are_those_the_last_look_found_unless_none_answered():
    s, network = _found_later()
    bedroom, kitchen, _ = s.speakers
    network.answering = []  # a multicast missed, or the network away for a moment
    assert not await s.look_again()
    assert [x.player_name for x in s.speakers] == ["Bedroom", "Kitchen", "Living Room"]
    # The kitchen's speaker is given a new address, and the living room's is unplugged.
    moved = FakeSpeaker("Kitchen", s.log)
    network.answering = [moved, bedroom]
    assert await s.look_again()
    assert s.speakers == [bedroom, moved] and "Living Room" not in s.describe()
    room("", "Turn up the kitchen.")
    await s.sonos_volume(room="kitchen", change=5)
    assert (moved.volume, kitchen.volume) == (25, 20)
    assert not await s.look_again()  # the same again: nothing has changed


async def test_the_first_speakers_found_bring_the_favorites_with_them(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))  # not linked to Spotify
    log: list = []
    network = FakeDiscovery()
    s = Sonos([], find_speakers=network)  # none answered at startup
    assert not await s.look_again() and s.favorites() == []
    kitchen = FakeSpeaker("Kitchen", log)
    kitchen.favorites = [fake_favorite("Radio Swiss Jazz")]
    network.answering = [kitchen]
    assert await s.look_again()
    assert [f.title for f in s.favorites()] == ["Radio Swiss Jazz"]
    room("kitchen", "Play Radio Swiss Jazz.")
    assert await s.sonos_play_music("Radio Swiss Jazz") == (
        "OK: playing Radio Swiss Jazz in Kitchen")


async def test_group_and_ungroup(sonos):
    await sonos.sonos_group("bedroom", with_room="kitchen")
    await sonos.sonos_group("bedroom")
    assert sonos.log == [("join", "Bedroom", "Kitchen"), ("unjoin", "Bedroom")]


async def test_a_silent_room_joins_the_one_with_music_whichever_is_named_first(sonos):
    # "Connect the kitchen to the bedroom", with music in the kitchen only.
    assert await sonos.sonos_group("kitchen", with_room="bedroom") == "OK: Bedroom joined Kitchen"
    assert sonos.log == [("join", "Bedroom", "Kitchen")]
    # With music in both, or in neither, it is as asked. In a home as it was before.
    log: list = []
    sonos = fake_sonos(log, FAVORITES)
    await sonos.sonos_group("bedroom", with_room="living room")
    assert log == [("join", "Bedroom", "Living Room")]
    sonos = fake_sonos(log, FAVORITES)
    sonos.speakers[0].state = "PLAYING"
    await sonos.sonos_group("kitchen", with_room="bedroom")
    assert log == [("join", "Bedroom", "Living Room"), ("join", "Kitchen", "Bedroom")]


async def test_rooms_that_already_play_together_are_not_joined_again(sonos):
    # The room that leads the others would be told to follow itself, which it refuses.
    bedroom, kitchen, living = sonos.speakers
    bedroom.group = kitchen.group = living.group = SimpleNamespace(
        coordinator=living, members=[bedroom, kitchen, living])
    assert await sonos.sonos_group("living room", with_room="kitchen") == (
        "OK: Living Room and Kitchen already play together (Bedroom and Kitchen and Living Room)")
    assert sonos.log == []


async def test_a_room_that_joins_another_stops_having_its_own_queue_filled():
    s, log = _spotify_sonos()
    bedroom = s.speakers[0]
    await s.sonos_play_music("musik", room="bedroom")
    filling = s._generation[bedroom.uid]  # what a background fill compares against
    await s.sonos_group("bedroom", with_room="kitchen")
    assert s._generation[bedroom.uid] != filling and log[-1] == ("join", "Bedroom", "Kitchen")


async def test_any_new_music_stops_an_earlier_queue_fill():
    s, _ = _spotify_sonos()
    bedroom = s.speakers[0]
    await s.sonos_play_music("musik", room="bedroom")
    filling = s._generation[bedroom.uid]  # what a background fill compares against
    await s.sonos_play_music("Radio Swiss Jazz", kind="station", room="bedroom")
    assert s._generation[bedroom.uid] != filling


async def test_new_music_stops_a_queue_fill_running_in_the_background(monkeypatch):
    monkeypatch.setattr("hobo.tools.sonos_queue.QUEUE_BATCH", 1)
    monkeypatch.setattr("hobo.tools.sonos_queue.TOP_UP_PAUSE_SECONDS", 0.2)
    log: list = []
    s = fake_sonos(log, ["Radio Swiss Jazz"], spotify=FakeSpotify(), background=True)
    await s.sonos_play_music("musik", room="bedroom")  # one track, four more one by one
    await s.sonos_play_music("radio swiss jazz", room="bedroom")
    await asyncio.sleep(0.6)  # time enough for the whole fill, had it gone on
    station = log.index(("play_uri", "Bedroom", "x-radio:Radio Swiss Jazz"))
    assert all(e[0] != "queue" for e in log[station:])
    assert len([e for e in log if e[0] == "queue"]) < 5


async def test_a_saved_album_or_playlist_is_queued_after_the_old_queue_and_jumped_to():
    log: list = []
    s = Sonos(fake_speakers(log), [fake_favorite("Sunday Mix", station=False)])
    assert await s.sonos_play_music("sunday mix", room="kitchen") == (
        "OK: playing Sunday Mix in Kitchen")
    assert log == [("add_uri", "Kitchen", "x-playlist:Sunday Mix"),
                   ("play_from_queue", "Kitchen"), ("drop", "Kitchen", 1, 3)]
    assert s.speakers[1].position == 3  # the first of the new tracks


def _loading_sonos(**kwargs):
    """A speaker that queues a long playlist (not on Spotify) until the gate is opened."""
    log: list = []
    gate = threading.Event()

    def add_link(speaker, link):
        gate.wait(5)
        speaker.queue_size = 40
        log.append(("add_link", speaker.player_name))

    s = fake_sonos(log, ["Radio Swiss Jazz"], add_link=add_link,
                   links={"big list": "https://music.example/playlist/big"}, **kwargs)
    return s, log, gate


async def _until(log: list, entry: tuple) -> None:
    async with asyncio.timeout(2):
        while entry not in log:
            await asyncio.sleep(0.005)
    await asyncio.sleep(0.05)  # and what the loader does right after it


@pytest.fixture
def quick_loads(monkeypatch):
    monkeypatch.setattr("hobo.tools.sonos_queue.LOAD_WAIT_SECONDS", 0.01)
    monkeypatch.setattr("hobo.tools.sonos_queue.QUEUE_WAIT_SECONDS", 0.05)


async def test_stop_while_a_long_playlist_loads_means_it_does_not_start(quick_loads):
    s, log, gate = _loading_sonos()
    assert "is loading in Bedroom" in await s.sonos_play_music("big list", room="bedroom")
    await s.sonos_control("pause", room="bedroom")
    gate.set()
    await _until(log, ("add_link", "Bedroom"))
    assert ("play_from_queue", "Bedroom") not in log
    assert s.speakers[0].state == "PAUSED_PLAYBACK"
    # It is queued all the same, so asked for again it starts without loading again.
    del log[:]
    assert await s.sonos_play_music("big list", room="bedroom") == "OK: playing big list in Bedroom"
    assert log == [("play_from_queue", "Bedroom")]


async def test_shuffle_while_a_long_playlist_loads_leaves_it_to_start(quick_loads):
    # Unlike "pause", it is no word on whether the music should play.
    s, log, gate = _loading_sonos()
    await s.sonos_play_music("big list", room="bedroom")
    await s.sonos_control("shuffle", room="bedroom")
    gate.set()
    await _until(log, ("play_from_queue", "Bedroom"))


async def test_a_station_asked_for_while_a_playlist_loads_starts_at_once_and_stays(quick_loads):
    s, log, gate = _loading_sonos()
    await s.sonos_play_music("big list", room="bedroom")
    async with asyncio.timeout(1):  # not after the playlist has loaded
        assert await s.sonos_play_music("radio swiss jazz", room="bedroom") == (
            "OK: playing Radio Swiss Jazz in Bedroom")
    gate.set()
    await _until(log, ("add_link", "Bedroom"))
    assert ("play_from_queue", "Bedroom") not in log
    assert log[-2:] == [("play_uri", "Bedroom", "x-radio:Radio Swiss Jazz"),
                        ("add_link", "Bedroom")]


async def test_music_asked_for_while_a_playlist_loads_starts_when_it_can_instead(quick_loads):
    s, log, gate = _loading_sonos(spotify=FakeSpotify())
    await s.sonos_play_music("big list", room="bedroom")
    async with asyncio.timeout(1):  # an answer now, not after the playlist has loaded
        assert "the playlist Jobb starts in Bedroom as soon as" in await s.sonos_play_music(
            "jobb", room="bedroom")
    gate.set()
    await _until(log, ("queue", "Bedroom", "spotify:playlist:Jobb#2", 4))
    assert log[log.index(("add_link", "Bedroom")) + 1:] == [
        ("queue", "Bedroom", "spotify:playlist:Jobb#1", 1), ("play_from_queue", "Bedroom"),
        ("drop", "Bedroom", 1, 40), ("queue", "Bedroom", "spotify:playlist:Jobb#2", 4)]


async def test_music_waiting_for_a_load_does_not_start_after_a_stop(quick_loads):
    s, log, gate = _loading_sonos(spotify=FakeSpotify())
    await s.sonos_play_music("big list", room="bedroom")
    await s.sonos_play_music("jobb", room="bedroom")
    await s.sonos_control("pause", room="bedroom")
    gate.set()
    await _until(log, ("add_link", "Bedroom"))
    await asyncio.sleep(0.1)
    assert ("play_from_queue", "Bedroom") not in log


async def test_volume_in_all_rooms(sonos):
    assert await sonos.sonos_volume(room="all rooms", change=-10) == (
        "OK: Bedroom volume 10, Kitchen volume 10, Living Room volume 10")
    sonos.speakers[1].state = "STOPPED"  # nothing playing, so no room can be assumed
    with pytest.raises(ToolError, match="or 'all'"):
        await sonos.sonos_volume(change=-10)


async def test_pause_everywhere_pauses_what_is_playing(sonos):
    assert await sonos.sonos_control("pause", "everywhere") == (
        "OK: done in every room (music paused in Kitchen)")
    assert sonos.log == [("pause", "Kitchen")]


async def test_music_in_all_rooms_groups_them_first():
    s, log = _link_sonos()
    assert await s.sonos_play_music("musik", "playlist", room="all") == (
        "OK: playing musik in all rooms")
    assert log[:2] == [("join", "Kitchen", "Bedroom"), ("join", "Living Room", "Bedroom")]


@pytest.mark.parametrize("said", [
    "Play the playlist musik in the bedroom.",
    "No, play the playlist musik in the bedroom only.",
])
async def test_a_room_named_leaves_the_rooms_it_played_with(said):
    s, log = _link_sonos()
    bedroom, kitchen = s.speakers[0], s.speakers[1]
    bedroom.group = kitchen.group = SimpleNamespace(coordinator=kitchen, members=[bedroom, kitchen])
    room_of_bindle, token = here.set("Bedroom"), utterance.set(said)
    try:
        assert await s.sonos_play_music("musik", "playlist", room="bedroom") == (
            "OK: playing musik in Bedroom")
        assert log[0] == ("unjoin", "Bedroom")
    finally:
        utterance.reset(token)
        here.reset(room_of_bindle)


@pytest.mark.parametrize("room", [None, "bedroom"])  # the model may give it unsaid
async def test_music_with_no_room_said_changes_what_the_user_hears_where_it_plays(room):
    s, log = _link_sonos()
    bedroom, kitchen = s.speakers[0], s.speakers[1]
    bedroom.group = kitchen.group = SimpleNamespace(coordinator=kitchen, members=[bedroom, kitchen])
    room_of_bindle, token = here.set("Bedroom"), utterance.set("Play the playlist musik.")
    try:
        assert await s.sonos_play_music("musik", "playlist", room) == (
            "OK: playing musik in Bedroom and Kitchen")
        assert ("unjoin", "Bedroom") not in log
    finally:
        utterance.reset(token)
        here.reset(room_of_bindle)


async def test_two_rooms_named_in_one_breath_play_what_each_was_given():
    # With every room playing together, each leaves the group for its own music, where
    # both had gone to all three.
    s, log = _spotify_sonos()
    _all_together(s)
    token = utterance.set("Play Sleep Token in the kitchen and jazz in the bedroom.")
    try:
        assert await s.sonos_play_music("sleep token", room="kitchen") == (
            "OK: playing top tracks by Sleep Token in Kitchen")
        assert await s.sonos_play_music("jazz", room="bedroom") == (
            "OK: playing the playlist Jazz Classics in Bedroom")
        assert [e[1] for e in log if e[0] == "unjoin"] == ["Kitchen", "Bedroom"]
        assert [e[1] for e in log if e[0] == "play_from_queue"] == ["Kitchen", "Bedroom"]
    finally:
        utterance.reset(token)


async def _in_one_breath(s, said: str, *calls, turn: int = 1) -> list:
    """The answers to `calls` of `sonos_play_music`, made for `said` as the model makes
    them for a command, the bindle's `turn`: each started as soon as it is complete, and
    run side by side."""
    token, number = utterance.set(said), turn_number.set(turn)
    try:
        return await asyncio.gather(*(s.sonos_play_music(*call) for call in calls),
                                    return_exceptions=True)
    finally:
        utterance.reset(token)
        turn_number.reset(number)


async def test_music_asked_for_in_several_rooms_in_one_breath_plays_in_step():
    # A call for each room. Started in each, the playlist played out of step, and in
    # another order: the rooms after the first join it instead.
    s, log = _spotify_sonos()
    _all_together(s)
    answers = await _in_one_breath(
        s, "Play jazz in the kitchen, the living room and the bedroom.",
        ("jazz", "genre", "Kitchen"), ("jazz", None, "Living Room"), ("some jazz", "genre",
                                                                       "Bedroom"))
    assert answers == [
        "OK: playing the playlist Jazz Classics in Kitchen",
        "OK: playing the playlist Jazz Classics in Living Room too, in step with Kitchen",
        "OK: playing the playlist Jazz Classics in Bedroom too, in step with Kitchen"]
    assert [e[1] for e in log if e[0] == "play_from_queue"] == ["Kitchen"]
    assert sorted(e for e in log if e[0] == "join") == [
        ("join", "Bedroom", "Kitchen"), ("join", "Living Room", "Kitchen")]


async def test_the_same_music_asked_for_again_later_starts_anew():
    s, log = _spotify_sonos()
    await _in_one_breath(s, "Play jazz in the kitchen.", ("jazz", None, "kitchen"))
    await _in_one_breath(s, "Play jazz in the living room.", ("jazz", None, "living room"))
    assert [e[1] for e in log if e[0] == "play_from_queue"] == ["Kitchen", "Living Room"]
    assert not [e for e in log if e[0] == "join"]


async def test_a_room_asked_for_with_one_where_the_music_did_not_start_starts_its_own():
    s, log = _spotify_sonos()
    garage, living = await _in_one_breath(
        s, "Play jazz in the garage and the living room.",
        ("jazz", None, "garage"), ("jazz", None, "living room"))
    assert isinstance(garage, ToolError)
    assert living == "OK: playing the playlist Jazz Classics in Living Room"
    assert not [e for e in log if e[0] == "join"]


async def test_the_same_room_twice_in_one_breath_starts_it_once():
    s, log = _spotify_sonos()
    answers = await _in_one_breath(s, "Play jazz in the kitchen.",
                                   ("jazz", None, "kitchen"), ("jazz", None, "Kitchen"))
    assert answers == ["OK: playing the playlist Jazz Classics in Kitchen"] * 2
    assert [e[1] for e in log if e[0] == "play_from_queue"] == ["Kitchen"]


async def test_the_first_tracks_are_fetched_while_a_room_leaves_the_rooms_it_led():
    # Sonos takes one to ten seconds to hand the music of rooms a room leads to the
    # others, when it leaves them for music of its own: the fetch is not to wait for it.
    s, log = _spotify_sonos()
    _, kitchen, _ = _all_together(s)
    leaving, fetching, overlapped = threading.Event(), threading.Event(), []
    unjoin, tracks = kitchen.unjoin, s.spotify.tracks

    def slow_unjoin():
        leaving.set()
        overlapped.append(fetching.wait(2))  # only while the fetch is under way
        unjoin()

    def watched_tracks(item, shuffle):
        fetching.set()
        overlapped.append(leaving.wait(2))
        return tracks(item, shuffle)

    kitchen.unjoin, s.spotify.tracks = slow_unjoin, watched_tracks
    token = utterance.set("Play jazz in the kitchen.")
    try:
        assert await s.sonos_play_music("jazz", room="kitchen") == (
            "OK: playing the playlist Jazz Classics in Kitchen")
    finally:
        utterance.reset(token)
    assert overlapped == [True, True]
    assert [e[1] for e in log if e[0] in ("unjoin", "play_from_queue")] == ["Kitchen", "Kitchen"]


def _all_together(s):
    """Every room playing the kitchen's music, as after "play it everywhere"."""
    bedroom, kitchen, living = s.speakers
    bedroom.group = kitchen.group = living.group = SimpleNamespace(
        coordinator=kitchen, members=[bedroom, kitchen, living])
    return bedroom, kitchen, living


def _kitchen_and_bedroom(s):
    """The kitchen's music in the bedroom too, the kitchen leading; the living room quiet."""
    bedroom, kitchen, living = s.speakers
    bedroom.group = kitchen.group = SimpleNamespace(coordinator=kitchen,
                                                    members=[bedroom, kitchen])
    bedroom.state = "PLAYING"
    return bedroom, kitchen, living


def _playing(s) -> dict[str, list[str]]:
    """The rooms that play, by the room that leads them."""
    return {c.player_name: sorted(m.player_name for m in c.group.members)
            for c in s.speakers if c.group.coordinator is c and c.state == "PLAYING"}


async def test_music_moved_from_one_of_two_rooms_leaves_the_other_playing(sonos):
    _kitchen_and_bedroom(sonos)
    room("Bedroom", "Move the music from the bedroom to the living room.")
    answer = await sonos.sonos_move_music("living room", from_room="bedroom")
    # Joined first, then left: never silent.
    assert sonos.log == [("join", "Living Room", "Kitchen"), ("unjoin", "Bedroom")]
    assert _playing(sonos) == {"Kitchen": ["Kitchen", "Living Room"]}
    assert answer == "OK: the music moved from Bedroom; it plays in Kitchen and Living Room"


async def test_music_moved_with_no_room_named_leaves_every_room_it_played_in(sonos):
    _kitchen_and_bedroom(sonos)
    room("Bedroom", "Move the music to the living room.")
    # The room the model makes up to move it from is not one the user said.
    answer = await sonos.sonos_move_music("Living Room", from_room="Bedroom")
    # The room that led them last: a handover each time it is left.
    assert sonos.log == [("join", "Living Room", "Kitchen"), ("unjoin", "Bedroom"),
                         ("unjoin", "Kitchen")]
    assert _playing(sonos) == {"Living Room": ["Living Room"]}
    assert answer == "OK: the music moved from Bedroom and Kitchen; it plays in Living Room"


async def test_music_moved_from_the_room_that_leads_plays_on_in_the_others(sonos):
    _kitchen_and_bedroom(sonos)
    room("", "Move the music from the kitchen to the living room.")
    await sonos.sonos_move_music("living room", from_room="kitchen")
    assert sonos.log == [("join", "Living Room", "Kitchen"), ("unjoin", "Kitchen")]
    assert _playing(sonos) == {"Bedroom": ["Bedroom", "Living Room"]}


async def test_music_moved_from_a_room_playing_alone_plays_in_the_other_alone(sonos):
    # "Move the music to the bedroom" took the bedroom out of its rooms, where nothing
    # played, and the reply said it played there.
    room("", "Move the music to the bedroom.")
    assert await sonos.sonos_move_music("bedroom") == (
        "OK: the music moved from Kitchen; it plays in Bedroom")
    assert sonos.log == [("join", "Bedroom", "Kitchen"), ("unjoin", "Kitchen")]
    assert _playing(sonos) == {"Bedroom": ["Bedroom"]}


async def test_music_moved_to_a_room_it_plays_in_already_leaves_the_others(sonos):
    _kitchen_and_bedroom(sonos)
    room("", "Move the music to the kitchen.")
    await sonos.sonos_move_music("kitchen")
    assert sonos.log == [("unjoin", "Bedroom")]
    assert _playing(sonos) == {"Kitchen": ["Kitchen"]}


async def test_music_moved_here_goes_to_the_room_of_the_bindle(sonos):
    room("Living Room", "Move the music here.")
    await sonos.sonos_move_music("here")
    assert _playing(sonos) == {"Living Room": ["Living Room"]}


async def test_paused_music_moved_stays_paused_and_is_said_to(sonos):
    sonos.speakers[1].state = "PAUSED_PLAYBACK"
    room("", "Move the music to the bedroom.")
    answer = await sonos.sonos_move_music("bedroom")
    assert answer.endswith("it plays in Bedroom (paused, as it was)")
    assert sonos.speakers[0].state == "PAUSED_PLAYBACK"


async def test_no_music_to_move_is_said_so_and_nothing_is_done(sonos):
    sonos.speakers[1].state = "STOPPED"
    room("Bedroom", "Move the music from the kitchen to the living room.")
    with pytest.raises(ToolError, match="no music is on in Kitchen") as e:
        await sonos.sonos_move_music("living room", from_room="kitchen")
    assert e.value.final and sonos.log == []


async def test_music_moved_to_two_rooms_in_one_breath_plays_in_both(sonos):
    # A call for each room, side by side. The second joins the first, which the music has
    # moved to by then: not where it played before, which has left it.
    token = utterance.set("Move the music to the bedroom and the living room.")
    try:
        answers = await asyncio.gather(sonos.sonos_move_music("bedroom"),
                                       sonos.sonos_move_music("living room"))
    finally:
        utterance.reset(token)
    assert answers[0] == "OK: the music moved from Kitchen; it plays in Bedroom"
    assert _playing(sonos) == {"Bedroom": ["Bedroom", "Living Room"]}


@pytest.mark.parametrize("named, plays_on", [
    ("Living Room", "Bedroom and Kitchen"),
    ("Kitchen", "Bedroom and Living Room"),  # the room the others follow
])
async def test_stopping_one_room_of_several_leaves_the_others_playing(sonos, named, plays_on):
    _all_together(sonos)
    room("Bedroom", f"Stop playing in {named.lower()}.")
    assert await sonos.sonos_control("pause", named) == (
        f"OK: music stopped in {named}; it plays on in {plays_on}")
    assert sonos.log == [("unjoin", named)]
    left = match_name(named, sonos.speakers, lambda s: s.player_name)
    assert sonos._state(left) == "STOPPED"
    assert all(sonos._state(s) == "PLAYING" for s in sonos.speakers if s is not left)

    # Put back on there, it plays along with them again: alone it has nothing to play.
    room("Bedroom", f"Start the music in the {named.lower()} again.")
    assert await sonos.sonos_control("play", named) == (
        f"OK: {named} plays along with {plays_on} again")
    assert sonos.log[-1][:2] == ("join", named)


@pytest.mark.parametrize("said, room_given", [
    ("Stop the music.", "Bedroom"),  # the user's room, given by the model unsaid
    ("Stop the music everywhere.", None),
])
async def test_stopping_with_no_room_said_stops_all_that_play_together(sonos, said, room_given):
    _all_together(sonos)
    room("Bedroom", said)
    assert "Bedroom and Kitchen and Living Room" in await sonos.sonos_control("pause", room_given)
    assert sonos.log == [("pause", "Kitchen")]


@pytest.mark.parametrize("said, room, where", [
    ("Turn on the lights everywhere and play jazz in the kitchen.", "kitchen", "Kitchen"),
    ("Lights everywhere, and some jazz.", None, "Bedroom"),  # the room the user is in
    ("Play jazz in the kitchen and turn it up everywhere.", "Kitchen", "Kitchen"),
])
async def test_everywhere_said_of_something_else_is_not_where_the_music_goes(said, room, where):
    s, log = _spotify_sonos()
    room_of_bindle = here.set("Bedroom")
    token = utterance.set(said)
    try:
        assert await s.sonos_play_music("jazz", room=room) == (
            f"OK: playing the playlist Jazz Classics in {where}")
    finally:
        utterance.reset(token)
        here.reset(room_of_bindle)
    assert not [entry for entry in log if entry[0] == "join"]


async def test_music_not_found_leaves_the_rooms_as_they_were():
    s, log = _link_sonos()
    with pytest.raises(ToolError, match="Found nothing called 'no such thing'"):
        await s.sonos_play_music("no such thing", room="all")
    with pytest.raises(ToolError, match="Found nothing"):
        await s.sonos_play_music("no such thing", room="bedroom")
    assert log == []


async def test_all_rooms_as_said_counts_when_the_model_names_one_room_or_none(sonos):
    token = utterance.set("Lower the volume in all rooms.")
    try:
        assert await sonos.sonos_volume(change=-10) == (
            "OK: Bedroom volume 10, Kitchen volume 10, Living Room volume 10")
        utterance.set("Stop the music everywhere.")
        assert "every room (music paused in Kitchen)" in await sonos.sonos_control(
            "pause", "Bedroom")
    finally:
        utterance.reset(token)


async def test_what_plays_is_said_of_every_room_when_the_users_was_not_named(sonos):
    # Said only of the room the user is in, which the model put in, nothing played there,
    # and the music in the kitchen went unmentioned.
    room("living room", "What's playing?")
    assert "Kitchen: playing" in await sonos.sonos_status(room="Living Room")
    room("living room", "What's playing in the living room?")
    assert (await sonos.sonos_status(room="Living Room")).startswith("Living Room: stopped")


async def test_the_same_words_in_another_turn_start_the_music_again():
    # "Play some jazz", "stop", "play some jazz": the second was taken for the first's, in
    # the same room, and answered "OK: playing" with nothing played.
    s, log = _spotify_sonos()
    await _in_one_breath(s, "Play jazz in the kitchen.", ("jazz", None, "kitchen"), turn=1)
    await _in_one_breath(s, "Play jazz in the kitchen.", ("jazz", None, "kitchen"), turn=3)
    assert [e[1] for e in log if e[0] == "play_from_queue"] == ["Kitchen", "Kitchen"]


def test_text_cut_short_ends_at_a_sentence_or_a_word_and_says_it_goes_on():
    assert cap("Short.", 10) == "Short."
    assert cap("One sentence here. Two sentences there.", 30) == "One sentence here."
    assert cap("a long run of words without any stop", 20) == "a long run of ..."
    assert len(cap("x" * 50, 20)) <= 20
