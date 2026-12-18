"""Timers: setting, listing and cancelling them, and ringing them when they run out."""

import asyncio
import json
import time
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from hobo.config import Config
from hobo.fakes import fake_timers
from hobo.pipeline import Engine
from hobo.timers import NOTHING_TO_DO, Timer, Timers, clock_time, doing
from hobo.tools.base import ToolError, asker, utterance
from hobo.tts import chime

NOON = datetime(2026, 12, 17, 12, 0)


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute)


@pytest.mark.parametrize("at, now, said, expected", [
    # Said in full, there is one reading.
    ("19:00", NOON, "", _at(17, 19)),
    ("7:30 pm", NOON, "", _at(17, 19, 30)),
    ("7 a.m.", NOON, "", _at(18, 7)),
    ("07:00", _at(17, 6), "", _at(17, 7)),
    ("0:30", NOON, "", _at(18, 0, 30)),
    ("12 pm", _at(17, 9), "", _at(17, 12)),
    ("12 am", _at(17, 9), "", _at(18, 0)),
    ("7 o'clock", _at(17, 6), "", _at(17, 7)),
    ("1900", NOON, "", _at(17, 19)),
    # "At 7" is whichever seven comes first.
    ("7", NOON, "remind me at 7 to call mom", _at(17, 19)),
    ("7:00", _at(17, 22), "wake me at 7", _at(18, 7)),
    ("07:00", NOON, "remind me at 7", _at(17, 19)),
    ("12", _at(17, 9), "", _at(17, 12)),
    # Unless what was said settles it, however the model passed it on.
    ("7:00", NOON, "Wake me up at 7 a.m.", _at(18, 7)),
    ("7", _at(17, 6), "remind me at 7PM to call mom", _at(17, 19)),
    ("6", _at(17, 5), "remind me at 6 this evening", _at(17, 18)),
    ("9", _at(17, 20), "at 9 in the morning", _at(18, 9)),
    # "Tomorrow" is tomorrow, also when that time is still to come today.
    ("9", _at(17, 8), "remind me tomorrow at 9", _at(18, 9)),
    ("19:00", NOON, "tomorrow at 7 pm", _at(18, 19)),
    ("7", _at(17, 22), "wake me up tomorrow morning at 7", _at(18, 7)),
    # Except in the small hours, when it is the day about to begin.
    ("7", _at(17, 1), "wake me up at 7 tomorrow", _at(17, 7)),
    # A word about something else is not about when.
    ("9", _at(17, 8), "remind me at 9 to plan tomorrow's meeting", _at(17, 9)),
    ("10", _at(17, 20), "remind me at 10 tonight to pack for tomorrow", _at(17, 22)),
    ("7", _at(17, 23), "Good night, wake me up at 7", _at(18, 7)),
    ("7", _at(17, 10), "Good morning. Remind me at 7 to call mom", _at(17, 19)),
    # Nor is what was said before a question the assistant asked, which is in it too.
    ("7", _at(17, 15), "what's the weather tonight yes, wake me up at 7", _at(17, 19)),
    ("8", _at(17, 15), "the show is at 7 pm. Remind me at 8", _at(17, 20)),
    ("8", _at(17, 6), "the show is at 7 pm. Remind me at 8", _at(17, 8)),
])
def test_a_time_of_day_is_the_next_time_the_clock_shows_it(at, now, said, expected):
    assert clock_time(at, now, said) == expected


@pytest.mark.parametrize("at", ["soon", "25:00", "7:75", "", "next week"])
def test_what_is_no_time_of_day_is_refused(at):
    with pytest.raises(ToolError, match="not a time of day"):
        clock_time(at, NOON)


def test_what_is_said_when_each_kind_runs_out():
    assert Timer(0, length=600).announcement() == "Your 10 minute timer is done."
    assert Timer(0, length=5400).announcement() == "Your 1 hour 30 minute timer is done."
    assert Timer(0, name="pasta", length=480).announcement() == "Your pasta timer is done."
    assert Timer(0, reminder="call mom", length=60).announcement() == "Reminder: call mom."
    assert Timer(0).announcement() == "This is your alarm."


def _timers(now=NOON, path=None):
    clock = NS(now=now)
    return Timers(path, now=lambda: clock.now), clock


async def test_a_timer_is_set_listed_and_cancelled():
    timers, clock = _timers()
    asker.set("kitchen")
    # Numbers as a model writes them: as text, or null for what it leaves out.
    assert await timers.set_timer(minutes="10", seconds=None) == "OK: 10 minute timer set"
    assert await timers.set_timer(minutes=8, name="pasta") == "OK: pasta timer set"
    assert [(t.bindle, t.length) for t in timers.timers] == [("kitchen", 600), ("kitchen", 480)]

    clock.now += timedelta(minutes=3, seconds=30)
    assert await timers.list_timers() == (
        "pasta timer, 4 minutes 30 seconds left; 10 minute timer, 6 minutes 30 seconds left")

    with pytest.raises(ToolError, match="which one"):
        await timers.cancel_timer()  # two are set
    assert await timers.cancel_timer("the pasta timer") == "OK: cancelled pasta timer"
    assert await timers.cancel_timer() == "OK: cancelled 10 minute timer"
    assert await timers.list_timers() == "No timers are set."
    with pytest.raises(ToolError, match="No timers"):
        await timers.cancel_timer("pasta")


async def test_the_pretend_home_notes_a_timer_set_and_not_one_refused():
    # `hobo-eval` counts what is noted as done: a refusal noted was a timer set.
    log: list = []
    _, tools = fake_timers(log)
    set_timer = next(t for t in tools if t.name == "set_timer").handler
    with pytest.raises(ToolError):
        await set_timer(minutes=10, at="19:00")  # both: refused
    assert log == []
    await set_timer(minutes=10)
    assert log == [("info", "set_timer", {"minutes": 10})]


async def test_all_timers_are_cancelled_at_once():
    timers, _ = _timers()
    await timers.set_timer(minutes=1)
    await timers.set_timer(minutes=2, reminder="call mom.")
    assert await timers.cancel_timer("all") == (
        "OK: cancelled 1 minute timer, reminder: call mom")
    assert timers.timers == []


async def test_a_reminder_for_a_time_of_day_says_which_day_it_took_it_for():
    timers, _ = _timers()
    utterance.set("remind me at 7 to call mom")
    assert await timers.set_timer(at="7:00", reminder="call mom") == (
        "OK: reminder: call mom set for 19:00 today")
    utterance.set("wake me up at 6:30 tomorrow morning")
    assert await timers.set_timer(at="06:30") == "OK: alarm set for 06:30 tomorrow"
    assert await timers.list_timers() == "reminder: call mom, at 19:00; alarm, at 06:30"
    assert timers.timers[1].due == _at(18, 6, 30).timestamp()


async def test_a_timer_needs_a_length_or_a_time_and_only_one_of_them():
    timers, _ = _timers()
    with pytest.raises(ToolError, match="how long"):
        await timers.set_timer(name="pasta")
    with pytest.raises(ToolError, match="not both"):
        await timers.set_timer(minutes=5, at="19:00")
    with pytest.raises(ToolError, match="a week"):
        await timers.set_timer(hours=1000)
    with pytest.raises(ToolError, match="Not a number"):
        await timers.set_timer(minutes="ten")
    assert timers.timers == []


async def test_timers_outlast_a_restart(tmp_path, caplog):
    path = tmp_path / "timers.json"
    timers, _ = _timers(path=path)
    await timers.set_timer(minutes=10, name="pasta")
    again, _ = _timers(path=path)
    assert [(t.name, t.length, t.due) for t in again.timers] == [
        ("pasta", 600, (NOON + timedelta(minutes=10)).timestamp())]
    await again.cancel_timer()
    assert json.loads(path.read_text()) == []

    path.write_text("{not json")
    assert _timers(path=path)[0].timers == [] and "cannot be read" in caplog.text


async def _until(done, seconds=2.0):
    async with asyncio.timeout(seconds):
        while not done():
            await asyncio.sleep(0.001)


async def test_a_timer_rings_when_it_runs_out_and_not_before():
    timers = Timers()
    rang = []

    async def ring(timer):
        rang.append(timer.label())
        return True

    timers.ring = ring
    running = asyncio.create_task(timers.run())
    await timers.set_timer(seconds=0.05, name="egg")
    await timers.set_timer(minutes=5, name="pasta")
    await asyncio.sleep(0.02)
    assert rang == []
    await _until(lambda: rang)
    assert rang == ["egg timer"] and [t.name for t in timers.timers] == ["pasta"]
    running.cancel()


async def test_a_timer_nobody_could_be_told_of_is_kept_until_a_bindle_is_there():
    timers = Timers()
    rang, there = [], False

    async def ring(timer):
        rang.append(timer.label())
        return there

    timers.ring = ring
    running = asyncio.create_task(timers.run())
    await timers.set_timer(seconds=0.01, name="egg")
    await _until(lambda: rang)
    await asyncio.sleep(0.05)
    assert rang == ["egg timer"] and len(timers.timers) == 1  # kept, and not tried over and over

    there = True
    timers.retry()  # a bindle connects
    await _until(lambda: not timers.timers)
    assert rang == ["egg timer", "egg timer"]
    running.cancel()


async def test_a_ring_that_fails_does_not_stop_the_other_timers(caplog):
    timers = Timers()
    rang = []

    async def ring(timer):
        if timer.name == "egg":
            raise RuntimeError("no voice")
        rang.append(timer.label())
        return True

    timers.ring = ring
    running = asyncio.create_task(timers.run())
    await timers.set_timer(seconds=0.01, name="egg")
    await timers.set_timer(seconds=0.02, name="tea")
    await _until(lambda: rang)
    assert rang == ["tea timer"] and "could not ring the egg timer" in caplog.text
    running.cancel()


@pytest.fixture
def stockholm(monkeypatch):
    """Local time is Stockholm's, whose clocks go back an hour at 03:00 on 25 October."""
    monkeypatch.setenv("TZ", "Europe/Stockholm")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


async def test_a_timer_by_length_is_that_long_when_the_clocks_go_back(stockholm):
    before = datetime(2026, 10, 25, 1, 30)
    timers, _ = _timers(now=before)
    await timers.set_timer(hours=2)
    assert timers.timers[0].due - before.timestamp() == 7200  # not 03:30 by the clock


async def test_a_timer_rings_on_time_after_the_machine_has_slept(monkeypatch):
    monkeypatch.setattr("hobo.timers.LOOK_EVERY_S", 0.02)
    timers, clock = _timers()
    rang = []

    async def ring(timer):
        rang.append(timer.label())
        return True

    timers.ring = ring
    running = asyncio.create_task(timers.run())
    await timers.set_timer(hours=1, name="pasta")
    await asyncio.sleep(0.05)
    # An hour passes asleep. The clock waits are counted on stands still meanwhile.
    clock.now = NOON + timedelta(hours=1)
    await _until(lambda: rang, seconds=0.5)
    running.cancel()


async def test_one_timer_being_said_does_not_hold_up_the_others():
    timers = Timers()
    rang, busy = [], asyncio.Event()

    async def ring(timer):
        rang.append(timer.label())
        if timer.name == "egg":
            await busy.wait()  # its bindle is in a long conversation
        return True

    timers.ring = ring
    running = asyncio.create_task(timers.run())
    await timers.set_timer(seconds=0.01, name="egg")
    await timers.set_timer(seconds=0.02, name="tea")
    await _until(lambda: "tea timer" in rang)
    assert [t.name for t in timers.timers] == ["egg"]  # rung once, and still waiting
    busy.set()
    await _until(lambda: not timers.timers)
    assert rang == ["egg timer", "tea timer"]
    running.cancel()


async def test_timers_ring_on_when_they_cannot_be_written_down(tmp_path, caplog):
    (tmp_path / "timers.json").mkdir()  # nothing can be written there
    timers = Timers(tmp_path / "timers.json")
    rang = []

    async def ring(timer):
        rang.append(timer.label())
        return True

    timers.ring = ring
    running = asyncio.create_task(timers.run())
    assert await timers.set_timer(seconds=0.01, name="egg") == "OK: egg timer set"
    await timers.set_timer(seconds=0.03, name="tea")
    await _until(lambda: len(rang) == 2)
    assert not timers.timers and "cannot be kept" in caplog.text
    running.cancel()


def _engine(timers):
    return Engine(cfg=Config(), stt=NS(), tts=NS(), new_endpointer=lambda: None,
                  new_assistant=lambda: None, timers=timers)


class Bindle:
    """Stands in for a bindle's session: notes what it is asked to say."""

    def __init__(self):
        self.said = []

    async def announce(self, text, wanted):
        self.said.append((text, wanted()))
        return True


async def test_a_timer_is_said_on_the_bindle_it_was_set_from():
    timers = Timers()
    engine = _engine(timers)
    kitchen, bedroom = engine.sessions["kitchen"], engine.sessions["bedroom"] = Bindle(), Bindle()
    asker.set("bedroom")
    await timers.set_timer(minutes=5, name="tea")
    [timer] = timers.timers

    assert await timers.ring(timer)
    assert bedroom.said == [("Your tea timer is done.", True)] and kitchen.said == []

    # Its bindle is away: another one says it, rather than nobody.
    del engine.sessions["bedroom"]
    assert await timers.ring(timer) and kitchen.said == [("Your tea timer is done.", True)]

    # Cancelled while it waited to be said: the bindle is told it is no longer wanted.
    await timers.cancel_timer()
    await timers.ring(timer)
    assert kitchen.said[-1] == ("Your tea timer is done.", False)

    engine.sessions.clear()
    assert not await timers.ring(timer)  # nobody to say it: kept for later


def _wav(path, samples, rate=24000, channels=1):
    import wave

    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.astype("<i2").tobytes())
    return str(path)


def test_the_chime_is_two_notes_none_or_a_sound_of_ones_own(tmp_path, caplog):
    import numpy as np

    usual = chime(24000)
    assert len(usual) == 2 * 11280 and chime(24000, True) == usual  # under half a second
    assert chime(24000, False) == b""

    own = _wav(tmp_path / "own.wav", np.full(2400, 1000))
    assert chime(24000, own) == np.full(2400, 1000, "<i2").tobytes()
    # At another rate and in stereo it is made to fit the voice's.
    stereo = _wav(tmp_path / "stereo.wav", np.tile([1000, 3000], 800), rate=8000, channels=2)
    assert chime(24000, stereo) == np.full(2400, 2000, "<i2").tobytes()
    # No more than five seconds of it.
    long = _wav(tmp_path / "long.wav", np.zeros(24000 * 8))
    assert len(chime(24000, long)) == 2 * 24000 * 5

    # One that cannot be played does not leave a timer without a sound.
    (tmp_path / "broken.wav").write_text("not a sound")
    for path in (str(tmp_path / "missing.wav"), str(tmp_path / "broken.wav")):
        assert chime(24000, path) == usual
    assert caplog.text.count("as the chime") == 2
    chime(24000, str(tmp_path / "missing.wav"))
    assert caplog.text.count("as the chime") == 2  # said once, not at every timer


async def test_a_timer_can_be_set_with_something_to_do_when_it_runs_out(tmp_path):
    timers = Timers(tmp_path / "timers.json", now=lambda: NOON)
    said = await timers.set_timer(minutes=1, command=" turn off the\nbedroom lights. ")
    assert said == "OK: will turn off the bedroom lights in 1 minute"
    utterance.set("turn off the lights in bedroom at 2110")
    assert await timers.set_timer(at="2110", command="turn off the bedroom lights") == (
        "OK: will turn off the bedroom lights at 21:10 today")
    utterance.set("")
    assert await timers.list_timers() == (
        "'turn off the bedroom lights', 1 minute left; 'turn off the bedroom lights', at 21:10")
    # Kept across a restart, and found by what it does.
    again = Timers(tmp_path / "timers.json", now=lambda: NOON)
    assert [t.command for t in again.timers] == ["turn off the bedroom lights"] * 2
    await again.cancel_timer("all")


def _doing(reply="Done.", calls=None, error=None):
    """An engine whose assistants note what they are asked, and a bindle's session that
    notes what it is to say."""
    asked, announced = [], []
    calls = [NS(name="set_lights", ok=True)] if calls is None else calls

    assistants = []

    async def ask(text):
        asked.append((text, asker.get()))
        if error:
            raise error
        return NS(reply=reply, calls=list(calls))

    engine = Engine(cfg=Config(), stt=NS(), tts=NS(), new_endpointer=lambda: None,
                    new_assistant=lambda: assistants.append(NS(ask=ask, room=""))
                    or assistants[-1], timers=Timers())
    engine.assistants = assistants

    async def announce(text, wanted):
        announced.append(text)
        return True

    return engine, asked, announced, NS(announce=announce, room="")


async def test_what_a_timer_was_set_to_do_is_done_without_a_word_and_without_a_bindle():
    engine, asked, announced, session = _doing()
    timer = Timer(0, "kitchen", command="turn off the bedroom lights")
    assert await engine._ring(timer) is True  # no bindle is connected: done all the same
    assert asked == [("turn off the bedroom lights", "kitchen")]
    engine.sessions["kitchen"] = session
    assert await engine._ring(timer) is True and announced == []


async def test_what_a_timer_was_set_to_do_is_done_for_the_room_it_was_said_in():
    # "Turn off the lights in ten minutes" names no room: it is the bindle's.
    engine, _, _, session = _doing()
    session.room = "Kitchen"
    engine.sessions["kitchen"] = session
    assert await engine._ring(Timer(0, "kitchen", command="turn off the lights")) is True
    assert engine.assistants[-1].room == "Kitchen"
    # A bindle that has gone cannot say where it was.
    del engine.sessions["kitchen"]
    assert await engine._ring(Timer(0, "kitchen", command="turn off the lights")) is True
    assert engine.assistants[-1].room == ""


@pytest.mark.parametrize("how", [
    {"calls": [NS(name="set_lights", ok=False)]},  # the lights did not answer
    {"calls": []},  # the model did nothing
    {"calls": [NS(name="set_timer", ok=True)]},  # it would put itself off for ever
    {"error": RuntimeError("no model server")},
])
async def test_what_could_not_be_done_is_said_and_not_tried_again(how):
    engine, _, announced, session = _doing(**how)
    engine.sessions["kitchen"] = session
    assert await engine._ring(Timer(0, "kitchen", command="turn off the bedroom lights")) is True
    assert announced == ["I could not turn off the bedroom lights, as you asked me to do now."]


async def test_a_command_the_user_did_not_give_is_not_kept():
    timers = Timers(now=lambda: NOON)
    # The model copied the example, or made the waking itself into something to do.
    for said, command in [("Wake me up at 7.", "turn off the bedroom lights"),
                          ("Wake me at 6:30 tomorrow.", "remind me to wake up")]:
        utterance.set(said)
        assert (await timers.set_timer(at="7", command=command)).startswith("OK: alarm set")
    utterance.set("Pause the music in half an hour.")
    assert await timers.set_timer(minutes=30, command="pause the music") == (
        "OK: will pause the music in 30 minutes")
    utterance.set("")
    assert [t.command for t in timers.timers] == ["", "", "pause the music"]


async def test_a_timer_is_not_its_own_command():
    timers = Timers(now=lambda: NOON)
    # Kept as the command, it was "done" by setting the same timer again, for ever.
    for said, command in [("Start a timer for three seconds.", "start a timer for three seconds"),
                          ("Set a five minute timer.", "set a timer"),
                          ("Timer, 90 seconds.", "timer")]:
        utterance.set(said)
        assert (await timers.set_timer(seconds=3, command=command)).startswith(
            "OK: 3 second timer set.")
    utterance.set("")
    assert [t.command for t in timers.timers] == [""] * 3


async def test_the_model_is_told_when_the_command_it_gave_was_not_the_users():
    # Or it says what it put in the call: "I'll turn off the bedroom lights when it
    # goes off", for a timer that does nothing of the kind.
    timers = Timers(now=lambda: NOON)
    utterance.set("Set the timer for three seconds.")
    made_up = await timers.set_timer(seconds=3, command="turn off the bedroom lights")
    assert made_up == "OK: 3 second timer set" + NOTHING_TO_DO
    assert (await timers.set_timer(at="7", command="turn off the bedroom lights")).endswith(
        NOTHING_TO_DO)
    # Not when it gave none, or one that is the user's: there is nothing to put right.
    assert await timers.set_timer(seconds=3) == "OK: 3 second timer set"
    utterance.set("Turn off the bedroom lights in three seconds.")
    assert await timers.set_timer(seconds=3, command="turn off the bedroom lights") == (
        "OK: will turn off the bedroom lights in 3 seconds")
    utterance.set("")


async def test_nothing_is_set_for_later_while_a_timers_command_is_carried_out():
    timers = Timers(now=lambda: NOON)
    on = doing.set(True)
    try:
        with pytest.raises(ToolError) as refused:
            await timers.set_timer(minutes=1, command="turn off the bedroom lights")
    finally:
        doing.reset(on)
    assert refused.value.final and timers.timers == []


async def test_a_time_of_day_the_model_passed_as_a_length_is_still_a_time_of_day():
    timers = Timers(now=lambda: NOON)
    utterance.set("turn off the lights in bedroom at 2110.")
    said = await timers.set_timer(hours=21, minutes=10, command="turn off the bedroom lights")
    assert said == "OK: will turn off the bedroom lights at 21:10 today"
    utterance.set("at 9 set a timer for 2 hours")  # a length that is one: not that time
    assert await timers.set_timer(hours=2) == "OK: 2 hour timer set"
    utterance.set("")
