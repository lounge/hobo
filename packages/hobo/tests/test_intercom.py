import asyncio
import json
import logging
from types import SimpleNamespace as NS

import pytest
from hobo.config import Config
from hobo.fakes import fake_intercom
from hobo.intercom import Intercom
from hobo.pipeline import Engine, Session
from hobo.tools.base import ToolError, asker, here


def _announce(log):
    (tool,) = fake_intercom(log)
    return tool.handler


async def _said_in(asked_in, **arguments):
    """What the pretend home's bindles are given to say, for a command said in `asked_in`."""
    log = []
    room_token = here.set(asked_in)
    # The bindle that is asked, in the pretend home, is the one in that room.
    asker_token = asker.set({"Kitchen": "kitchen-pi", "Living Room": "living-room-pi"}
                            .get(asked_in, ""))
    try:
        answer = await _announce(log)(**arguments)
    finally:
        here.reset(room_token)
        asker.reset(asker_token)
    return answer, log


async def test_a_message_is_said_on_the_bindle_in_the_room_named_with_where_it_is_from():
    answer, log = await _said_in("Living Room", room="the kitchen", message="Dinner is ready")
    assert log == [("announce", "Kitchen", "From the Living Room: Dinner is ready")]
    assert answer.startswith("OK: it will be said in Kitchen")


async def test_a_message_from_a_bindle_with_no_room_is_said_as_it_is():
    _, log = await _said_in("", room="bedroom", message="  'we are leaving'  ")
    assert log == [("announce", "Bedroom", "we are leaving")]


async def test_a_message_for_everyone_is_said_in_every_room_but_the_one_it_was_said_in():
    _, log = await _said_in("Kitchen", room="everyone", message="Dinner is ready")
    assert sorted(room for _, room, _ in log) == ["Bedroom", "Living Room"]


async def test_a_room_with_no_bindle_is_named_with_those_that_have_one():
    with pytest.raises(ToolError, match=r"no bindle in the garage.*Bedroom, Kitchen, Living Room"):
        await _said_in("", room="the garage", message="Dinner is ready")


async def test_nothing_to_say_is_asked_about():
    with pytest.raises(ToolError, match="Nothing to say") as e:
        await _said_in("", room="kitchen", message=" ")
    assert not e.value.final


async def test_a_bindle_that_has_not_said_its_room_goes_by_its_name():
    log = []
    intercom = Intercom()
    intercom.bindles = lambda: {"attic-pi": "", "kitchen-pi": "Kitchen"}
    intercom.tell = lambda bindle, text: log.append((bindle, text))
    await intercom.announce("the parcel came", "attic pi")
    assert log == [("attic-pi", "the parcel came")]


async def test_a_room_with_two_bindles_has_it_said_on_both():
    log = []
    intercom = Intercom()
    intercom.bindles = lambda: {"kitchen-pi": "Kitchen", "kitchen-2": "Kitchen", "b": "Bedroom"}
    intercom.tell = lambda bindle, text: log.append(bindle)
    await intercom.announce("dinner is ready", "kitchen")
    assert sorted(log) == ["kitchen-2", "kitchen-pi"]


def _bindles(*rooms):
    """Hobo with a bindle in each room, connected: the engine and what each was sent."""
    intercom = Intercom()
    engine = Engine(
        cfg=Config(),
        stt=NS(transcribe=lambda pcm: ""),
        tts=NS(sample_rate=24000, synthesize=lambda text: text.encode()),
        new_endpointer=lambda: NS(audio=b"", feed=lambda pcm: "timeout"),
        new_assistant=lambda: NS(room=""),
        intercom=intercom,
    )
    sent = {}
    for room in rooms:
        name = f"{room.lower()}-pi"
        sent[room] = []

        async def send(message, mine=sent[room]):
            mine.append(message if isinstance(message, bytes) else json.loads(message))

        engine.sessions[name] = Session(engine, send, name=name, room=room)
    return engine, intercom, sent


@pytest.fixture
def quick(monkeypatch):
    """A chime that is a word, and next to no wait for the speaker to fall quiet."""
    monkeypatch.setattr("hobo.pipeline.chime", lambda rate, sound: b"ding ")
    monkeypatch.setattr("hobo.pipeline.SPEAKER_SPARE_SECONDS", 0.01)
    monkeypatch.setattr("hobo.intercom.TELL_WITHIN_SECONDS", 0.2)
    monkeypatch.setattr("hobo.intercom.TELL_LOOK_EVERY_SECONDS", 0.01)


async def _all_said(intercom):
    while intercom._telling:
        await asyncio.gather(*intercom._telling)


async def test_what_is_asked_for_another_room_is_said_there_unasked_after_the_chime(quick):
    _, intercom, sent = _bindles("Living Room", "Kitchen")
    token = here.set("Living Room")
    try:
        await intercom.announce("dinner is ready", "kitchen")
    finally:
        here.reset(token)
    await _all_said(intercom)
    assert sent["Kitchen"] == [{"type": "speak_start", "rate": 24000},
                               b"ding From the Living Room: dinner is ready",
                               {"type": "speak_end", "listen": False}]
    assert sent["Living Room"] == []


async def test_the_one_who_asked_is_not_kept_waiting_while_the_other_bindle_is_busy(quick):
    engine, intercom, sent = _bindles("Living Room", "Kitchen")
    kitchen = engine.sessions["kitchen-pi"]
    await kitchen.on_wake(turn=1)  # someone there is saying something
    await asyncio.wait_for(intercom.announce("dinner is ready", "kitchen"), 0.1)
    await asyncio.sleep(0.03)
    assert sent["Kitchen"] == []
    await kitchen.on_audio(b"a")  # and stops: the wake word was all
    await _all_said(intercom)
    assert b"ding dinner is ready" in sent["Kitchen"]


async def test_a_bindle_that_leaves_before_it_could_say_it_is_noted(quick, caplog):
    engine, intercom, sent = _bindles("Kitchen")
    kitchen = engine.sessions["kitchen-pi"]
    await kitchen.on_wake(turn=1)
    await intercom.announce("dinner is ready", "kitchen")
    await asyncio.sleep(0.01)
    with caplog.at_level(logging.WARNING):
        await kitchen.close()
        await _all_said(intercom)
    assert "went away before 'dinner is ready' was said" in caplog.text
    assert sent["Kitchen"] == []


async def test_a_bindle_that_comes_back_says_what_it_went_away_before_saying(quick):
    engine, intercom, sent = _bindles("Kitchen")
    kitchen = engine.sessions["kitchen-pi"]
    await kitchen.on_wake(turn=1)
    await intercom.announce("dinner is ready", "kitchen")
    await asyncio.sleep(0.01)
    await kitchen.close()  # its Wi-Fi dropped, and it is back at once under a new connection
    again = []

    async def send(message):
        again.append(message)

    engine.sessions["kitchen-pi"] = Session(engine, send, name="kitchen-pi", room="Kitchen")
    await _all_said(intercom)
    assert b"ding dinner is ready" in again and sent["Kitchen"] == []


async def test_the_bindles_are_those_connected_now():
    engine, intercom, _ = _bindles("Kitchen", "Bedroom")
    assert intercom.bindles() == {"kitchen-pi": "Kitchen", "bedroom-pi": "Bedroom"}
    del engine.sessions["bedroom-pi"]
    with pytest.raises(ToolError, match=r"no bindle in bedroom\. There is one in: Kitchen"):
        await intercom.announce("hello", "bedroom")
