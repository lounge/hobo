"""Timers: setting, listing and cancelling them, and ringing them when they run out."""

import asyncio
import json
import re
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from typing import Any, cast

import pytest
from hobo.fakes import fake_timers
from hobo.llm import DAY_PARTS, the_day_asked
from hobo.pipeline import Session
from hobo.timer_words import (
    EVERY_DAY,
    WEEKDAYS,
    WEEKENDS,
    clock_time,
    instant,
    new_time,
    read_call,
    repeat_days,
    which,
)
from hobo.timers import (
    DO_IT_NOW,
    NOT_AGAIN,
    NOTHING_TO_DO,
    Timer,
    Timers,
    _days_said,
    doing,
)
from hobo.tools.base import ToolError, asker, turn_number, utterance
from hobo_rig import engine as rig_engine
from hobo_rig import until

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
    # On a 24-hour clock "at 7" is 07:00 and "at 19" 19:00, whatever the model made of it.
    ("7", NOON, "remind me at 7 to call mom", _at(18, 7)),
    ("19:00", NOON, "wake me at 7", _at(18, 7)),
    ("07:00", NOON, "remind me at 7", _at(18, 7)),
    ("7", _at(17, 6), "remind me at seven", _at(17, 7)),
    ("19", NOON, "remind me at 19 to call mom", _at(17, 19)),
    ("19:00", NOON, "remind me at nineteen to call mom", _at(17, 19)),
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
    # Nor is what was said before a question the assistant asked, which is in it too.
    ("7", _at(17, 15), "what's the weather tonight yes, wake me up at 7", _at(18, 7)),
    ("8", _at(17, 15), "the show is at 7 pm. Remind me at 8", _at(18, 8)),
    ("8", _at(17, 6), "the show is at 7 pm. Remind me at 8", _at(17, 8)),
])
def test_a_time_of_day_is_the_next_time_the_clock_shows_it(at, now, said, expected):
    assert clock_time(at, now, said) == expected


@pytest.mark.parametrize("at, now, said, morning, expected", [
    # "At 7" is whichever seven comes first.
    ("7", NOON, "remind me at 7 to call mom", False, _at(17, 19)),
    ("7:00", _at(17, 22), "wake me at 7", False, _at(18, 7)),
    ("07:00", NOON, "remind me at 7", False, _at(17, 19)),
    # Unless the alarm comes back: which seven comes first today says nothing of the rest.
    ("8", NOON, "set an alarm for 8 every day", True, _at(18, 8)),
    ("8", NOON, "set an alarm for 8 pm every day", True, _at(17, 20)),
    # A greeting is not about when.
    ("7", _at(17, 10), "Good morning. Remind me at 7 to call mom", False, _at(17, 19)),
    ("7", _at(17, 15), "what's the weather tonight yes, wake me up at 7", False, _at(17, 19)),
    ("8", _at(17, 15), "the show is at 7 pm. Remind me at 8", False, _at(17, 20)),
])
def test_on_a_12_hour_clock_at_7_is_whichever_seven_comes_first(at, now, said, morning,
                                                                  expected):
    assert clock_time(at, now, said, morning=morning, clock=12) == expected


@pytest.mark.parametrize("clock", [24, 12])
@pytest.mark.parametrize("said", ["set an alarm for 12 midnight", "remind me at 12 tonight",
                                  "wake me at 12 at night"])
@pytest.mark.parametrize("at", ["12", "00:00", "0:00", "12:00 am"])
def test_twelve_said_of_the_night_is_midnight_not_noon(at, said, clock):
    # "At 12 tonight", passed on as "12", was read as the evening's pm: noon the next day.
    # And "00:00" was put back to the 12 that was said, which on a 24-hour clock is noon.
    assert clock_time(at, _at(17, 20), said, clock=clock) == _at(18, 0)


@pytest.mark.parametrize("clock", [24, 12])
@pytest.mark.parametrize("at", ["12:30", "00:30", "0:30", "12:30 am"])
def test_half_past_twelve_said_of_the_night_is_half_past_midnight(at, clock):
    said = "remind me at 12:30 tonight"
    assert clock_time(at, _at(17, 20), said, clock=clock) == _at(18, 0, 30)


@pytest.mark.parametrize("clock", [24, 12])
@pytest.mark.parametrize("said", ["remind me at 12 pm", "remind me at 12 in the afternoon"])
def test_twelve_said_of_the_afternoon_is_noon(said, clock):
    assert clock_time("12", _at(17, 9), said, clock=clock) == _at(17, 12)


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
    assert Timer(0, name="wake up", kind="alarm").announcement() == "This is your wake up alarm."


def _timers(now=NOON, path=None):
    clock = NS(now=now)
    return Timers(path, now=lambda: clock.now), clock


async def test_a_timer_named_with_the_word_timer_is_not_called_a_timer_twice():
    # "Set a kitchen timer for 5 minutes" came named "Kitchen timer", and rang as the
    # "Kitchen timer timer".
    timers, _ = _timers()
    asker.set("kitchen")
    utterance.set("set a kitchen timer for 5 minutes")
    assert await timers.set_timer(minutes=5, name="Kitchen timer") == "OK: Kitchen timer set"
    assert [t.name for t in timers.timers] == ["Kitchen"]
    assert timers.timers[0].announcement() == "Your Kitchen timer is done."
    # One kept from before, named so.
    assert Timer(0, name="Kitchen timer", length=300).title() == "Kitchen timer"
    assert Timer(0, name="timer", length=300).title() == "5 minute timer"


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
    # With what was set: "weekdays" is also "monday, tuesday, ...".
    assert log == [("info", "set_timer", {"minutes": 10, "kind": "timer", "days": [],
                                          "name": "", "command": ""})]


async def test_the_pretend_home_notes_no_timer_for_a_call_that_set_none():
    # Given the one set before it, the call was counted as having set that.
    log: list = []
    _, tools = fake_timers(log)
    set_timer = next(t for t in tools if t.name == "set_timer").handler
    utterance.set("set an alarm for 7 every day")
    await set_timer(at="7", repeat="daily")
    utterance.set("set an alarm for 7 tomorrow")
    assert (await set_timer(at="7")).startswith("OK: no other alarm set")
    assert log[-1] == ("info", "set_timer", {"at": "7"})
    utterance.set("")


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
        "OK: reminder: call mom set for 07:00 tomorrow")
    utterance.set("wake me up at 6:30 tomorrow morning")
    assert await timers.set_timer(at="06:30") == "OK: alarm set for 06:30 tomorrow"
    assert await timers.list_timers() == "alarm, at 06:30; reminder: call mom, at 07:00"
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
    await until(lambda: rang)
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
    await until(lambda: rang)
    await asyncio.sleep(0.05)
    assert rang == ["egg timer"] and len(timers.timers) == 1  # kept, and not tried over and over

    there = True
    timers.retry()  # a bindle connects
    await until(lambda: not timers.timers)
    assert rang == ["egg timer", "egg timer"]
    running.cancel()


async def test_one_whose_bindle_came_back_as_it_rang_is_rung_again_at_once():
    # It rang on the bindle's old connection, which its new one closed (`Session.close`):
    # that ring came to nothing after the bindle had connected, and it waited a minute.
    timers = Timers()
    rang, came_back = [], asyncio.Event()

    async def ring(timer):
        rang.append(timer.label())
        if len(rang) == 1:
            await came_back.wait()
            return False  # its connection was closed under it
        return True

    timers.ring = ring
    running = asyncio.create_task(timers.run())
    await timers.set_timer(seconds=0.01, name="egg")
    await until(lambda: rang)
    timers.retry()  # the bindle connects anew
    came_back.set()
    await until(lambda: not timers.timers)
    assert rang == ["egg timer", "egg timer"]
    running.cancel()


async def test_one_that_could_not_be_rung_is_tried_again_by_itself(monkeypatch):
    # With nothing else set, nothing woke the ringing to look at it again.
    monkeypatch.setattr("hobo.timers.RETRY_S", 0.05)
    timers = Timers()
    rang = []

    async def ring(timer):
        rang.append(timer.label())
        return len(rang) > 1

    timers.ring = ring
    running = asyncio.create_task(timers.run())
    await timers.set_timer(seconds=0.01, name="egg")
    await until(lambda: not timers.timers)
    assert rang == ["egg timer", "egg timer"]
    running.cancel()


async def test_an_alarm_cancelled_from_another_bindle_as_it_rings_falls_quiet(monkeypatch):
    # "Cancel the alarm", said in the kitchen as the bedroom's rang: it rang on there for
    # `alarm_minutes`. Rung by the real session, which says it unasked.
    monkeypatch.setattr("hobo.pipeline.ring", lambda rate, sound, times: bytes(rate * 2))
    monkeypatch.setattr("hobo.pipeline.chime", lambda rate, sound: b"")
    timers = Timers()
    engine = rig_engine(tts=NS(sample_rate=24000, synthesize=str.encode),
                        new_assistant=lambda: NS(room=""), timers=timers)
    engine.cfg.timers.alarm_minutes = 1.0  # sixty rings of a second
    sent = []

    async def send(message):
        sent.append(message if isinstance(message, bytes) else json.loads(message))

    engine.sessions["bedroom"] = Session(engine, send, "bedroom")
    timers.timers.append(Timer(time.time(), "bedroom", kind="alarm"))
    running = asyncio.create_task(timers.run())
    try:
        await until(lambda: any(isinstance(m, bytes) for m in sent))
        asker.set("kitchen")
        assert await timers.cancel_timer() == "OK: cancelled alarm"
        cancelled = time.monotonic()
        await until(lambda: sent[-1:] == [{"type": "stop", "listen": False}])
        assert time.monotonic() - cancelled < 5  # not the minute it would ring for
        rung = sum(len(m) for m in sent if isinstance(m, bytes)) / 48000
        assert rung < 5  # seconds of it, of the minute it was to ring
        assert not any(isinstance(m, dict) and m["type"] == "speak_end" for m in sent)
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


@pytest.mark.parametrize("rings", [True, False], ids=["as it rings", "before it rings"])
async def test_an_alarm_skipped_as_it_is_due_falls_quiet_and_keeps_its_next_day(rings):
    # "No alarm today", said in the kitchen as the bedroom's rang: it rang on, and as it was
    # over the next day, which it had just been set for, was passed over.
    timers, clock = _timers(datetime(2026, 12, 16, 21, 0))  # a Wednesday
    timers.morning_summary = True
    utterance.set("set an alarm for 7 every weekday")
    await timers.set_timer(at="07:00", repeat="weekdays")
    [alarm] = timers.timers
    clock.now = datetime(2026, 12, 17, 7, 0, 1)
    kept, wanting = [], []

    async def announce(text, wanted, **_):
        if rings:
            wanting.append(wanted())
        utterance.set("no alarm today")
        kept.append(await timers.cancel_timer(name="alarm"))
        wanting.append(wanted())
        return True

    sessions: Any = {"": NS(announce=announce, room="")}
    assistant: Any = NS(tools={})
    timers.reach(sessions, lambda: assistant)
    await timers._ring(alarm)
    utterance.set("")
    assert wanting == ([True, False] if rings else [False])
    assert "rings next on Friday 18 December" in kept[0]
    assert datetime.fromtimestamp(alarm.due) == datetime(2026, 12, 18, 7, 0)
    # The morning is summed up after an alarm that rang, on the day it did.
    assert timers._summed == ({"": datetime(2026, 12, 17).date()} if rings else {})


async def test_an_alarm_skipped_while_it_does_its_command_does_it_on_the_next_day():
    timers, clock = _timers(datetime(2026, 12, 16, 21, 0))
    utterance.set("set an alarm for 7 every weekday")
    await timers.set_timer(at="07:00", repeat="weekdays")
    utterance.set("")
    [alarm] = timers.timers
    alarm.command = "turn on the lights"
    clock.now = datetime(2026, 12, 17, 7, 0, 1)
    due = alarm.due

    async def do(timer):
        timers._skip(timer, clock.now.date(), clock.now)
        return ""

    timers._do = do
    await timers._do_once(alarm)
    assert alarm.done_for == due != alarm.due


@pytest.mark.parametrize("heard, name, left", [
    # As the model passes it on: a bare "all", which took the timers and reminders too.
    ("Cancel all my alarms.", "all", "pasta tea mom lights"),
    ("cancel all the timers", "all", "early late mom"),
    ("cancel every timer", "all", "early late mom"),
    ("Cancel all my alerts.", "all", "early late pasta tea lights"),
    ("delete all of my reminders please", "all", "early late pasta tea lights"),
    ("cancel all my alarms and timers", "all", "mom"),
    ("cancel all alarms, timers and reminders", "all", ""),
    ("cancel everything", "all", ""),
    # Or the kind alone, or nothing: it was "ask the user which one".
    ("cancel all my alarms", "alarm", "pasta tea mom lights"),
    ("cancel all my alarms", "alarms", "pasta tea mom lights"),
    ("cancel all my alarms", "", "pasta tea mom lights"),
    ("cancel all my alarms", "all alarms", "pasta tea mom lights"),
    ("cancel my alarms", "alarms", "pasta tea mom lights"),
    ("cancel the timers", "all", "early late mom"),
    # Said of one kind before, and of all of them in the answer.
    ("Cancel my alarm. All of them.", "all", "pasta tea mom lights"),
    # With something else asked for.
    ("cancel all my alarms and set a timer for five minutes", "all", "pasta tea mom lights"),
    # Only some of them.
    ("cancel all the 8 o'clock alarms", "all", "early pasta tea mom lights"),
    ("cancel all my alarms except the 8 o'clock one", "all", "late pasta tea mom lights"),
    ("cancel everything except my alarms", "all", "early late"),
    ("cancel everything but the pasta timer", "all", "pasta"),
    # Two calls for two things said.
    ("cancel the pasta timer and all my alarms", "pasta timer", "early late tea mom lights"),
    ("cancel the pasta timer and all my alarms", "all alarms", "pasta tea mom lights"),
])
async def test_all_of_a_kind_is_that_kind_alone(heard, name, left):
    timers, clock = _timers()
    set_ones = {
        "early": Timer(0, kind="alarm", at="07:00", name="early"),
        "late": Timer(0, kind="alarm", at="08:00", name="late"),
        "pasta": Timer(0, kind="timer", name="pasta", length=600),
        "tea": Timer(0, kind="timer", length=300),
        "mom": Timer(0, kind="reminder", reminder="call mom"),
        "lights": Timer(0, kind="command", command="turn off the lights")}
    for n, timer in enumerate(set_ones.values()):
        timer.due = (clock.now + timedelta(hours=n + 1)).timestamp()
    timers.timers = list(set_ones.values())
    utterance.set(heard)
    try:
        await timers.cancel_timer(name=name)
    finally:
        utterance.set("")
    assert [k for k, t in set_ones.items() if any(t is s for s in timers.timers)] == left.split()


@pytest.mark.parametrize("heard, name", [
    ("cancel my 7 and 8 o'clock alarms", "alarms"),
    ("cancel one of my alarms", "alarm"),
    ("cancel the alarm and turn off all the lights", "alarm"),
    ("cancel the alarm and all my timers", "alarm"),
    ("cancel all my alarms except the one for school", "all"),  # none is called that
    ("cancel all my reminders", "all"),  # there is none
])
async def test_what_is_not_said_of_all_of_them_is_asked_about(heard, name):
    timers, clock = _timers()
    timers.timers = [Timer(clock.now.timestamp() + n * 3600, kind="alarm", at=f"{n:02}:00",
                           name=called) for n, called in ((7, "early"), (8, "late"))]
    utterance.set(heard)
    with pytest.raises(ToolError):
        await timers.cancel_timer(name=name)
    utterance.set("")
    assert len(timers.timers) == 2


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
    await until(lambda: rang)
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
    await until(lambda: rang, seconds=0.5)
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
    await until(lambda: "tea timer" in rang)
    assert [t.name for t in timers.timers] == ["egg"]  # rung once, and still waiting
    busy.set()
    await until(lambda: not timers.timers)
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
    await until(lambda: len(rang) == 2)
    assert not timers.timers and "cannot be kept" in caplog.text
    running.cancel()


def _engine(timers):
    return rig_engine(new_assistant=lambda: None, timers=timers)


class Bindle:
    """Stands in for a bindle's session: notes what it is asked to say."""

    def __init__(self):
        self.said, self.sounds, self.failed = [], [], []
        self.room = ""  # it has not said

    async def announce(self, text, wanted, sound="chime", failed=False):
        self.said.append((text, wanted()))
        self.sounds.append(sound)
        self.failed.append(failed)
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


async def test_a_timer_rings_an_alarm_rings_until_stopped_and_a_reminder_chimes():
    engine = _engine(Timers())
    kitchen = engine.sessions["kitchen"] = Bindle()
    for timer in (Timer(0, "kitchen", name="tea", length=300), Timer(0, "kitchen"),
                  Timer(0, "kitchen", reminder="call mom")):
        assert await engine.timers.ring(timer)
    assert kitchen.sounds == ["ring", "alarm", "chime"]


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


async def test_a_named_timer_with_something_to_do_still_rings():
    # It was a command, done without a word: nobody was told the pasta was ready.
    timers = Timers(now=lambda: NOON)
    utterance.set("set a pasta timer for 10 minutes and turn off the kitchen lights then")
    assert await timers.set_timer(minutes=10, name="pasta",
                                  command="turn off the kitchen lights") == (
        "OK: pasta timer set, and will turn off the kitchen lights then")
    # Not a timer asked for only to do something: the lights going out say it.
    utterance.set("set a timer to turn off the kitchen lights in 10 minutes")
    assert await timers.set_timer(minutes=10, command="turn off the kitchen lights") == (
        "OK: will turn off the kitchen lights in 10 minutes")
    utterance.set("")
    pasta, lights = timers.timers
    assert (pasta.kind, pasta.sound, lights.kind) == ("timer", "ring", "command")
    done = []

    async def ask(text, **told):
        done.append(text)
        return NS(reply="Done.", calls=[NS(name="set_lights", ok=True)])

    engine = rig_engine(new_assistant=lambda: NS(ask=ask, room=""), timers=Timers())
    kitchen = engine.sessions["kitchen"] = Bindle()
    pasta.bindle = "kitchen"
    assert await engine.timers.ring(pasta)
    assert (done, kitchen.sounds, kitchen.said[-1][0]) == (
        ["turn off the kitchen lights"], ["ring"], "Your pasta timer is done.")


def _doing(reply="Done.", calls=None, error=None, tools=()):
    """An engine whose assistants, with `tools` by name, note what they are asked, and a
    bindle's session that notes what it is to say."""
    asked, announced = [], []
    calls = [NS(name="set_lights", ok=True)] if calls is None else calls

    assistants = []

    async def ask(text, asker=""):
        asked.append((text, asker))
        if error:
            raise error
        return NS(reply=reply, calls=list(calls))

    engine = rig_engine(new_assistant=lambda: assistants.append(
        NS(ask=ask, room="", tools=dict.fromkeys(tools))) or assistants[-1], timers=Timers())
    engine.assistants = assistants

    async def announce(text, wanted=lambda: True, sound="chime", failed=False):
        announced.append(text)
        session.failed.append(failed)
        return True

    session = NS(announce=announce, room="", failed=[])

    return engine, asked, announced, session


async def test_what_a_timer_was_set_to_do_is_done_without_a_word_and_without_a_bindle():
    engine, asked, announced, session = _doing()
    timer = Timer(0, "kitchen", command="turn off the bedroom lights")
    assert await engine.timers.ring(timer) is True  # no bindle is connected: done all the same
    assert asked == [("turn off the bedroom lights", "kitchen")]
    engine.sessions["kitchen"] = session
    assert await engine.timers.ring(timer) is True and announced == []


async def test_hobo_is_not_idle_while_a_timers_command_asks_the_model():
    # Idle, the model could be reloaded under it (`Keeper`), and the command failed.
    engine, _, _, _ = _doing()
    seen = []

    async def ask(text, **told):
        seen.append(engine.idle())
        return NS(reply="Done.", calls=[NS(name="set_lights", ok=True)])

    engine.timers.reach(engine.sessions, lambda: NS(ask=ask, room=""))
    assert engine.idle()
    assert await engine.timers.ring(Timer(0, "kitchen", command="turn off the lights")) is True
    assert seen == [False] and engine.idle()


async def test_what_a_timer_was_set_to_do_is_done_for_the_room_it_was_said_in():
    # "Turn off the lights in ten minutes" names no room: it is the bindle's.
    engine, _, _, session = _doing()
    session.room = "Kitchen"
    engine.sessions["kitchen"] = session
    assert await engine.timers.ring(Timer(0, "kitchen", command="turn off the lights")) is True
    assert engine.assistants[-1].room == "Kitchen"
    # A bindle that has gone cannot say where it was.
    del engine.sessions["kitchen"]
    assert await engine.timers.ring(Timer(0, "kitchen", command="turn off the lights")) is True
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
    assert await engine.timers.ring(
        Timer(0, "kitchen", command="turn off the bedroom lights")) is True
    assert announced == ["I could not turn off the bedroom lights, as you asked me to do now."]
    assert session.failed == [True]  # a board shows that something was not done


async def test_a_command_the_user_did_not_give_is_not_kept():
    timers = Timers(now=lambda: NOON)
    # The model copied the example, or made the waking itself into something to do.
    for said, at, command in [("Wake me up at 7.", "7", "turn off the bedroom lights"),
                              ("Wake me at 6:30 tomorrow.", "6:30", "remind me to wake up")]:
        utterance.set(said)
        assert (await timers.set_timer(at=at, command=command)).startswith("OK: alarm set")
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
    utterance.set("set a timer for 7 hours every day")  # nor one a repeat makes no sense of
    with pytest.raises(ToolError, match="time of day"):
        await timers.set_timer(hours=7, repeat="daily")
    utterance.set("")


@pytest.mark.parametrize("heard, hours, due", [
    # As it came, refused: the hour in words, and the model's guess at which seven.
    ("Set an alarm at seven every day.", 19, (18, 7)),
    ("Set an alarm at 7 every day.", 19, (18, 7)),
    ("Set an alarm at seven in the evening every day.", 19, (17, 19)),
])
async def test_an_hour_in_words_passed_as_a_length_is_the_time(heard, hours, due):
    timers, _ = _timers()  # at noon
    utterance.set(heard)
    await timers.set_timer(hours=hours, minutes=0, command="turn on the bedroom lights",
                           repeat="daily")
    [alarm] = timers.timers
    assert (alarm.kind, alarm.days, alarm.length, alarm.due) == (
        "alarm", EVERY_DAY, 0, _at(*due).timestamp())
    utterance.set("")


@pytest.mark.parametrize("heard, call, due, days", [
    # As it came: the answer to "what time?", with no `at` and no `repeat`; set as an
    # alarm in 19 hours, which the model said was at 7 every day.
    ("Yes, set a recurring alarm for... E.T.M. 7 p.m. every day.", {"hours": 19}, (17, 19),
     EVERY_DAY),
    # The model's 20 is a guess: an alarm that comes back is in the morning, unless "pm".
    ("Hey, Hobo set an alarm for 8 o'clock every day recurring.", {"hours": 20}, (18, 8),
     EVERY_DAY),
    ("set an alarm for 6:45 every weekday", {"hours": 6, "minutes": 45}, (18, 6, 45),
     WEEKDAYS),
    ("wake me at 7 on Mondays and Thursdays", {"at": "7"}, (21, 7), [0, 3]),
    ("make it recurring", {"at": "8 a.m."}, (18, 8), EVERY_DAY),
    ("set an alarm for 7 p.m.", {"hours": 19}, (17, 19), []),
])
async def test_what_comes_back_and_when_is_what_the_user_said(heard, call, due, days):
    timers, _ = _timers()  # Thursday, at noon
    utterance.set(heard)
    await timers.set_timer(**call, command="turn on the bedroom lights and play music")
    [alarm] = timers.timers
    assert (alarm.kind, alarm.command, alarm.length, alarm.days, alarm.due) == (
        "alarm", "", 0, days, _at(*due).timestamp())
    utterance.set("")


async def test_an_alarm_set_by_how_long_says_when_it_rings():
    timers, _ = _timers()
    utterance.set("set two timers for 2 hours")  # not two o'clock
    assert await timers.set_timer(hours=2) == "OK: 2 hour timer set"
    utterance.set("wake me up in 20 minutes")
    assert await timers.set_timer(minutes=20) == "OK: alarm set, rings in 20 minutes"
    utterance.set("")


async def test_several_alarms_and_at_one_time_on_other_days():
    timers, _ = _timers()  # Thursday
    for heard, at, repeat in [("wake me at 6 tomorrow", "6 a.m.", ""),
                              ("set an alarm at 7 every Monday", "7 a.m.", "monday"),
                              ("and at 7 every Thursday", "7 a.m.", "thursday"),
                              ("an alarm at 9 on weekends", "9 a.m.", "weekends")]:
        utterance.set(heard)
        await timers.set_timer(at=at, repeat=repeat)
    assert [t.label() for t in timers.timers] == [
        "alarm", "alarm on Mondays", "alarm on Thursdays", "alarm on weekends"]
    # The same days again is that one, changed: every day takes Monday's and Thursday's.
    utterance.set("make the 7 o'clock alarm every day")
    said = await timers.set_timer(at="7 a.m.", repeat="daily")
    assert said.startswith("OK: alarm set for 07:00 every day, first tomorrow, in place of")
    assert [t.label() for t in timers.timers] == [
        "alarm", "alarm on weekends", "alarm every day"]
    utterance.set("")


@pytest.mark.parametrize("repeat, days, said", [
    ("daily", EVERY_DAY, "every day"),
    ("every day", EVERY_DAY, "every day"),
    ("true", EVERY_DAY, "every day"),  # a model's way of saying it comes back
    ("weekdays", WEEKDAYS, "on weekdays"),
    ("Monday to Friday", WEEKDAYS, "on weekdays"),
    ("weekends", WEEKENDS, "on weekends"),
    ("monday, thursday", [0, 3], "on Mondays and Thursdays"),
    ("tues, wed and sat", [1, 2, 5], "on Tuesdays, Wednesdays and Saturdays"),
    ("Sundays", [6], "on Sundays"),
    ("", [], ""),
    (None, [], ""),
])
def test_the_days_it_comes_back_on(repeat, days, said):
    assert repeat_days(repeat) == days and _days_said(days) == said


@pytest.mark.parametrize("repeat", ["monthly", "every 2 hours", "hourly"])
def test_what_is_no_days_of_the_week_is_refused(repeat):
    with pytest.raises(ToolError, match="days of the week"):
        repeat_days(repeat)


async def test_one_that_comes_back_is_set_for_its_first_day():
    timers, _ = _timers()  # a Thursday, at noon
    asker.set("kitchen")
    # Seven is whichever seven comes first, which for an alarm that comes back says
    # nothing of the days after: the morning, then.
    utterance.set("wake me up at 7 every weekday")
    assert await timers.set_timer(at="7", repeat="weekdays") == (
        "OK: alarm set for 07:00 on weekdays, first tomorrow")
    utterance.set("every Monday at 7 remind me to water the plants")
    assert await timers.set_timer(at="7", reminder="water the plants", repeat="monday") == (
        "OK: reminder: water the plants set for 07:00 on Mondays, first on Monday")
    utterance.set("turn on the kitchen lights every day at 6 pm")
    assert await timers.set_timer(at="18:00", command="turn on the kitchen lights",
                                  repeat="daily") == (
        "OK: will turn on the kitchen lights at 18:00 every day, first today")
    assert await timers.list_timers() == (
        "'turn on the kitchen lights', at 18:00 every day; alarm, at 07:00 on weekdays; "
        "reminder: water the plants, at 07:00 on Mondays")
    assert [t.due for t in timers.timers] == [
        _at(18, 7).timestamp(), _at(21, 7).timestamp(), _at(17, 18).timestamp()]
    assert await timers.cancel_timer("alarm on weekdays") == "OK: cancelled alarm on weekdays"
    utterance.set("")


async def test_only_what_the_user_asked_to_come_back_does():
    timers, _ = _timers()
    utterance.set("Set an alarm for 8.")
    said = await timers.set_timer(at="8", repeat="daily")
    assert said == "OK: alarm set for 08:00 tomorrow" + NOT_AGAIN and timers.timers[0].days == []
    # Nor what is set by how long: "every ten minutes" is no day of the week.
    utterance.set("Every ten minutes, remind me to stretch.")
    with pytest.raises(ToolError, match="time of day"):
        await timers.set_timer(minutes=10, reminder="stretch", repeat="daily")
    utterance.set("")


async def test_an_alarm_is_an_alarm_however_the_model_passes_it_on():
    # As it came: named "alarm", and with "turn on the alarm" to do at eight, which made
    # it a command for the model then, and no alarm at all.
    timers, _ = _timers()
    asker.set("bedroom")
    utterance.set("Set an alarm for tomorrow at 8 a.m.")
    said = await timers.set_timer(at="8 a.m.", name="alarm", command="turn on the alarm")
    assert said == "OK: alarm set for 08:00 tomorrow" + NOTHING_TO_DO
    [alarm] = timers.timers
    assert (alarm.kind, alarm.name, alarm.command, alarm.sound) == ("alarm", "", "", "alarm")
    # "Make it recurring" is that alarm, to come back: not a second one at eight.
    utterance.set("Make the alarm recurring.")
    said = await timers.set_timer(at="8 a.m.", name="daily alarm", repeat="daily")
    assert said == ("OK: alarm set for 08:00 every day, first tomorrow, in place of the "
                    "alarm set for that time")
    [alarm] = timers.timers
    assert alarm.days == EVERY_DAY and alarm.label() == "alarm every day"
    # Waking someone is an alarm too, by how long as well; and a name is kept.
    utterance.set("wake me up in 20 minutes")
    await timers.set_timer(minutes=20)
    utterance.set("set the wake-up alarm for 6:30")
    await timers.set_timer(at="6:30", name="wake-up alarm")
    assert [t.label() for t in timers.timers[1:]] == ["alarm", "wake-up alarm"]
    # A timer is still a timer, whatever else was said in the same breath.
    utterance.set("set a pasta timer for 7 pm and an alarm for 8")
    await timers.set_timer(at="19:00", name="pasta")
    assert timers.timers[-1].kind == "timer"
    utterance.set("")


async def test_one_that_comes_back_is_set_for_its_next_day_once_it_has_rung():
    timers, clock = _timers()  # Thursday
    rang = []

    async def ring(timer):
        rang.append(timer.label())
        return True

    timers.ring = ring
    utterance.set("wake me at 7 on weekdays")
    await timers.set_timer(at="7", repeat="weekdays")
    [alarm] = timers.timers
    clock.now = _at(18, 7)  # Friday at seven
    await timers._ring(alarm)
    # Kept, and not for the weekend: for Monday.
    assert rang == ["alarm on weekdays"] and timers.timers == [alarm]
    assert alarm.due == _at(21, 7).timestamp()
    utterance.set("")


async def test_one_that_comes_back_keeps_its_time_by_the_clock_when_the_clocks_go_back(
        stockholm):
    timers, clock = _timers(now=datetime(2026, 10, 23, 12))
    timers.ring = lambda timer: asyncio.sleep(0, True)
    utterance.set("wake me at 7 every day")
    await timers.set_timer(at="7", repeat="daily")
    [alarm] = timers.timers
    clock.now = datetime(2026, 10, 24, 7)
    await timers._ring(alarm)
    # Seven on the morning after the clocks went back at three: 25 hours on.
    assert datetime.fromtimestamp(alarm.due) == datetime(2026, 10, 25, 7)
    assert alarm.due - datetime(2026, 10, 24, 7).timestamp() == 25 * 3600
    utterance.set("")


async def test_one_that_comes_back_keeps_its_time_after_the_clocks_skip_it(stockholm):
    # On 28 March 2027 the clocks go from 02:00 to 03:00: that night 02:30 never comes.
    timers, clock = _timers(now=datetime(2027, 3, 27, 12))
    timers.ring = lambda timer: asyncio.sleep(0, True)
    utterance.set("set an alarm for 2:30 every day")
    await timers.set_timer(at="2:30", repeat="daily")
    utterance.set("set an alarm for 3:30 every day")
    await timers.set_timer(at="3:30", repeat="daily")
    # Two alarms: the first rings as the clocks skip 02:30, at 03:00. Python reads a time
    # that does not exist by the hour before, and both rang at 03:30.
    early, late = timers.timers
    assert datetime.fromtimestamp(early.due) == datetime(2027, 3, 28, 3)
    assert datetime.fromtimestamp(late.due) == datetime(2027, 3, 28, 3, 30)
    clock.now = datetime(2027, 3, 28, 3)
    await timers._ring(early)
    # And on the days after at 02:30 again, not 03:30 for good.
    assert datetime.fromtimestamp(early.due) == datetime(2027, 3, 29, 2, 30)
    clock.now = datetime(2027, 3, 29, 2, 30)
    await timers._ring(early)
    assert datetime.fromtimestamp(early.due) == datetime(2027, 3, 30, 2, 30)
    utterance.set("")


@pytest.mark.parametrize("clock, rings", [
    # On 28 March 2027 the clocks go from 02:00 to 03:00.
    (datetime(2027, 3, 28, 2, 30), datetime(2027, 3, 28, 3)),
    (datetime(2027, 3, 28, 2), datetime(2027, 3, 28, 3)),
    (datetime(2027, 3, 28, 2, 59, 59), datetime(2027, 3, 28, 3)),
    (datetime(2027, 3, 28, 1, 59), datetime(2027, 3, 28, 1, 59)),
    (datetime(2027, 3, 28, 3), datetime(2027, 3, 28, 3)),
    # On 25 October 2026 they go back from 03:00 to 02:00: 02:30 comes twice, and is read
    # as Python reads it, the first.
    (datetime(2026, 10, 25, 2, 30), datetime(2026, 10, 25, 2, 30)),
])
def test_a_time_the_clocks_skip_comes_as_they_skip_it(stockholm, clock, rings):
    seconds = instant(clock)
    assert datetime.fromtimestamp(seconds) == rings
    if clock == rings:
        assert seconds == clock.timestamp()


async def test_one_set_once_for_a_time_the_clocks_skip_rings_as_they_skip_it(stockholm):
    timers, _ = _timers(now=datetime(2027, 3, 27, 22))
    utterance.set("wake me at 2:30")
    assert await timers.set_timer(at="2:30") == "OK: alarm set for 02:30 tomorrow"
    assert datetime.fromtimestamp(timers.timers[0].due) == datetime(2027, 3, 28, 3)
    utterance.set("")


async def test_one_the_clocks_skip_is_listed_and_cancelled_by_its_own_time(stockholm):
    # Read from when it rings, the 02:30 alarm was listed at 03:30 that night, and
    # "cancel the 2:30 alarm" found none.
    timers, _ = _timers(now=datetime(2027, 3, 27, 12))
    utterance.set("set an alarm for 2:30 every day")
    await timers.set_timer(at="2:30", repeat="daily")
    assert datetime.fromtimestamp(timers.timers[0].due) == datetime(2027, 3, 28, 3)
    assert "at 02:30" in await timers.list_timers()
    utterance.set("cancel the 2:30 alarm")
    assert (await timers.cancel_timer(name="2:30 alarm")).startswith("OK")
    assert timers.timers == []
    utterance.set("")


async def test_the_workday_alarm_is_the_one_on_weekdays():
    # "Workday" was taken for its name, and none was found.
    timers, _ = _timers()
    utterance.set("set an alarm for 7 on weekdays")
    await timers.set_timer(at="7", repeat="weekdays")
    utterance.set("set an alarm for 9 every weekend")
    await timers.set_timer(at="9", repeat="weekends")
    for said in ("cancel the workday alarm", "cancel the weekday alarm"):
        utterance.set(said)
        answer = await timers.cancel_timer(name=said.removeprefix("cancel the "))
        assert answer.startswith("OK") and [t.days for t in timers.timers] == [[5, 6]]
        utterance.set("set an alarm for 7 on weekdays")
        await timers.set_timer(at="7", repeat="weekdays")
    utterance.set("")


async def test_one_that_comes_back_and_was_missed_is_not_rung_late():
    timers, clock = _timers()
    rang = []

    async def ring(timer):
        rang.append(timer.label())
        return True

    timers.ring = ring
    utterance.set("wake me at 7 every day")
    await timers.set_timer(at="7", repeat="daily")  # first on Friday at seven
    utterance.set("remind me tomorrow at 8 am to call mom")
    await timers.set_timer(at="8", reminder="call mom")
    alarm = timers.timers[0]
    clock.now = _at(18, 10)  # Hobo was not running until ten on Friday
    running = asyncio.create_task(timers.run())
    await until(lambda: rang)
    await asyncio.sleep(0.02)
    # One that rings once is said late, as it will not come again; one that comes back
    # waits for its next day.
    assert rang == ["reminder: call mom"] and timers.timers == [alarm]
    assert alarm.due == _at(19, 7).timestamp()
    running.cancel()
    utterance.set("")


async def test_timers_kept_before_there_were_kinds_or_days_are_read(tmp_path):
    path = tmp_path / "timers.json"
    old = {"due": 1000.0, "bindle": "hall", "name": "", "reminder": "", "length": 0,
           "command": ""}
    path.write_text(json.dumps([old, {**old, "name": "tea", "length": 300}]))
    timers, _ = _timers(path=path)
    assert [(t.kind, t.days) for t in timers.timers] == [("alarm", []), ("timer", [])]
    # And what comes back is kept as such.
    utterance.set("wake me at 7 every weekday")
    await timers.set_timer(at="7", repeat="weekdays")
    again, _ = _timers(path=path)
    assert [(t.kind, t.days) for t in again.timers][-1] == ("alarm", WEEKDAYS)
    utterance.set("")


async def test_a_day_put_where_the_time_goes_is_the_day():
    timers, _ = _timers()  # a Thursday, at noon
    # As it came, every time: the day as the time, the hour as how long, "weekly", and
    # what to be reminded of as something to do.
    utterance.set("remind me every Sunday at 8 to take out the trash")
    said = await timers.set_timer(hours=8, at="Sunday", command="take out the trash",
                                  repeat="weekly")
    assert said == "OK: reminder: take out the trash set for 08:00 on Sundays, first on Sunday"
    [trash] = timers.timers
    assert (trash.kind, trash.command, trash.days, trash.due) == (
        "reminder", "", [6], _at(20, 8).timestamp())
    # Once, on that day, and with the time beside it.
    utterance.set("remind me on Saturday at 10 to call mom")
    assert await timers.set_timer(at="Saturday 10:00", reminder="call mom") == (
        "OK: reminder: call mom set for 10:00 on Saturday")
    assert (timers.timers[-1].days, timers.timers[-1].due) == ([], _at(19, 10).timestamp())
    # Weekly on no day named is on the first one's.
    utterance.set("set a weekly reminder at 9 to water the plants")
    assert await timers.set_timer(at="9", reminder="water the plants", repeat="weekly") == (
        "OK: reminder: water the plants set for 09:00 on Fridays, first tomorrow")
    # A day with no time is not a timer of so many hours.
    utterance.set("remind me on Sunday to call mom")
    with pytest.raises(ToolError, match="Give `at` as the time"):
        await timers.set_timer(hours=8, at="Sunday", reminder="call mom")
    utterance.set("")


@pytest.mark.parametrize("heard, at", [
    # As they came, Whisper's "Let" for "Set" and all, after "set an alarm for 8" had
    # worked for a week: the alarm refused as being both how long and when.
    ("Let an alarm for tomorrow at 8 o'clock.", "tomorrow"),
    ("Set an alarm tomorrow at 8 o'clock.", "tomorrow"),
    ("Set an alarm for 8 tomorrow morning.", "tomorrow morning"),
])
async def test_tomorrow_put_where_the_time_goes_is_read_from_what_was_said(heard, at):
    timers, _ = _timers()  # at noon
    utterance.set(heard)
    said = await timers.set_timer(hours=8, minutes=0, at=at, command=heard.rstrip("."))
    assert said == "OK: alarm set for 08:00 tomorrow" + NOTHING_TO_DO
    [alarm] = timers.timers
    assert (alarm.kind, alarm.command, alarm.due) == ("alarm", "", _at(18, 8).timestamp())
    utterance.set("")


async def test_the_time_said_with_tomorrow_beside_it_is_the_time():
    timers, _ = _timers()
    utterance.set("wake me tomorrow at 7:30 in the evening")
    assert await timers.set_timer(at="tomorrow 7:30 in the evening") == (
        "OK: alarm set for 19:30 tomorrow")
    utterance.set("")


async def test_what_to_be_reminded_of_is_not_done():
    timers, _ = _timers()
    utterance.set("remind me at 6 pm to call mom")
    await timers.set_timer(at="6 pm", command="call mom", reminder="call mom")
    utterance.set("turn off the lights in ten minutes and remind me to call mom at 6 pm")
    await timers.set_timer(minutes=10, command="turn off the lights")
    assert [(t.kind, t.reminder, t.command) for t in timers.timers] == [
        ("reminder", "call mom", ""), ("command", "", "turn off the lights")]
    utterance.set("")


async def test_what_to_be_reminded_of_is_not_its_name():
    timers, _ = _timers()  # Thursday
    utterance.set("remind me every Sunday at 8 to take out the trash")
    assert await timers.set_timer(at="8:00", name="take out the trash", repeat="Sunday") == (
        "OK: reminder: take out the trash set for 08:00 on Sundays, first on Sunday")
    utterance.set("set a timer for 10 minutes for the pasta")  # no "remind": a name
    await timers.set_timer(minutes=10, name="pasta")
    assert [(t.kind, t.name, t.reminder) for t in timers.timers] == [
        ("reminder", "", "take out the trash"), ("timer", "pasta", "")]
    utterance.set("")


async def test_an_alarm_with_something_to_do_does_it_and_rings():
    # As it came: an alarm, a command and a name, of which the model passed on only the
    # command; it was set as the command alone, named by it, and would not have rung.
    timers, _ = _timers()  # at noon
    utterance.set("Start a recurring alarm for 8 o'clock every day. Then you should start "
                  "the bedroom lights and call it a wake up alarm.")
    said = await timers.set_timer(hours=8, minutes=0, repeat="every day",
                                  command="start the bedroom lights")
    assert said == ("OK: wake up alarm set for 08:00 every day, first tomorrow, and will "
                    "start the bedroom lights then")
    [alarm] = timers.timers
    assert (alarm.kind, alarm.name, alarm.command, alarm.sound) == (
        "alarm", "wake up", "start the bedroom lights", "alarm")
    assert await timers.list_timers() == (
        "wake up alarm, at 08:00 every day, and then start the bedroom lights")
    utterance.set("")


@pytest.mark.parametrize("heard, command, kept", [
    # As it came, carried over from earlier turns, and kept for its "start".
    ("Start a recurring alarm every Monday at 11 p.m. and call it wake up.",
     "start the bedroom lights", False),
    ("Slep alarm for tomorrow at 8.m.", "start the bedroom lights", False),
    ("set an alarm for 7 that turns off the kitchen lights", "turn off the kitchen lights",
     True),
    ("an alarm at 7, and then switch the light on", "turn on the lights", True),  # otherwise
    ("alarm at 7 and it should start all the lights", "start all the lights", True),
    # Naming it, put where the command goes: all of it said, and nothing to do.
    ("set an alarm for 7 every day and call it wake up", "call it wake up", False),
])
async def test_a_command_the_user_did_not_say_is_dropped(heard, command, kept):
    timers, _ = _timers()
    utterance.set(heard)
    said = await timers.set_timer(at="7" if "7" in heard else "8", command=command)
    assert timers.timers[0].command == (command if kept else "")
    assert said.endswith(NOTHING_TO_DO) != kept
    utterance.set("")


async def test_naming_it_is_taken_out_of_what_is_to_be_done():
    timers, _ = _timers()
    utterance.set("an alarm at 7, turn on the lights and call it wake up")
    said = await timers.set_timer(at="7", command="turn on the lights and call it wake up")
    assert said == "OK: wake up alarm set for 07:00 tomorrow, and will turn on the lights then"
    utterance.set("")


async def test_an_alarm_is_the_one_at_the_hour_said_with_it():
    timers, _ = _timers()  # at noon
    utterance.set("turn off the lights at 11 pm and set an alarm for 7")
    await timers.set_timer(at="11 pm", command="turn off the lights")
    await timers.set_timer(at="7")
    assert [(t.kind, t.command) for t in timers.timers] == [
        ("command", "turn off the lights"), ("alarm", "")]
    utterance.set("wake me up in 20 minutes, and then turn on the bedroom lights")
    assert await timers.set_timer(minutes=20, command="turn on the bedroom lights") == (
        "OK: alarm set, rings in 20 minutes, and will turn on the bedroom lights then")
    utterance.set("")


@pytest.mark.parametrize("heard, name, label", [
    ("set a timer for 10 minutes and name it pasta", "", "pasta timer"),
    ("an alarm at 6 called the early one, please", "", "early one alarm"),
    ("set an alarm for 7 and call it 'gym'", "alarm", "gym alarm"),
    ("remind me to call mom at 6", "", "reminder: call mom"),  # no name in "call mom"
])
async def test_the_name_is_the_one_the_user_gave(heard, name, label):
    timers, _ = _timers()
    utterance.set(heard)
    reminder = "call mom" if "remind" in heard else ""
    await timers.set_timer(**({"minutes": 10} if "minutes" in heard else {"at": "6"}
                              if "6" in heard else {"at": "7"}), name=name, reminder=reminder)
    assert timers.timers[0].label() == label
    utterance.set("")


async def test_one_of_several_alarms_is_cancelled_by_its_time_its_days_or_its_name():
    timers, _ = _timers()  # Thursday, at noon
    for heard, at, repeat in [("set an alarm for 8 tomorrow", "8 a.m.", ""),
                              ("set an alarm for 9 every day", "9 a.m.", "daily"),
                              ("set an alarm for 9 pm", "9 pm", ""),
                              ("wake me at 6:30 on weekdays, call it the gym alarm", "6:30",
                               "weekdays")]:
        utterance.set(heard)
        await timers.set_timer(at=at, repeat=repeat)
    utterance.set("")
    await timers.set_timer(minutes=10, name="pasta")
    # As it came, twice: by its time, and as the list gave it back.
    with pytest.raises(ToolError, match="which one") as asked:
        await timers.cancel_timer("the alarm")
    assert "alarm, at 08:00; alarm, at 09:00 every day; alarm, at 21:00" in str(asked.value)
    assert await timers.cancel_timer("8 o'clock alarm") == "OK: cancelled alarm"
    assert await timers.cancel_timer("alarm, at 21:00") == "OK: cancelled alarm"
    await timers.set_timer(at="21:00")
    named = which("alarm, at 09:00 every day", timers.timers)
    assert [t.label() for t in named] == ["alarm every day"]
    # "Nine" is two of them, until it is said which.
    with pytest.raises(ToolError, match="which one"):
        await timers.cancel_timer("the nine o'clock alarm")
    assert await timers.cancel_timer("the 9 pm alarm") == "OK: cancelled alarm"
    assert await timers.cancel_timer("the daily alarm") == "OK: cancelled alarm every day"
    assert await timers.cancel_timer("gym") == "OK: cancelled gym alarm on weekdays"
    assert await timers.cancel_timer("the pasta timer") == "OK: cancelled pasta timer"
    assert timers.timers == []


async def test_which_alarm_is_told_by_what_was_said_when_the_model_leaves_it_out():
    timers, _ = _timers()  # at noon
    for at in ("8 am", "9 am"):
        utterance.set(f"set an alarm for {at}")
        await timers.set_timer(at=at)
    utterance.set("cancel the 8 o'clock alarm")  # came as "alarm", which both are
    assert await timers.cancel_timer("alarm") == "OK: cancelled alarm"
    assert await timers.list_timers() == "alarm, at 09:00"
    # What was said tells none apart: the user is asked, as before.
    utterance.set("set an alarm for 10 am")
    await timers.set_timer(at="10 am")
    utterance.set("cancel the alarm")
    with pytest.raises(ToolError, match="which one"):
        await timers.cancel_timer("alarm")
    utterance.set("")


async def test_all_of_one_kind_are_cancelled_and_the_rest_kept():
    timers, _ = _timers()
    utterance.set("set an alarm for 7 and one for 8")
    await timers.set_timer(at="7 a.m.")
    await timers.set_timer(at="8 a.m.")
    utterance.set("")
    await timers.set_timer(minutes=10, name="pasta")
    assert await timers.cancel_timer("all alarms") == "OK: cancelled alarm, alarm"
    assert [t.label() for t in timers.timers] == ["pasta timer"]


async def test_all_of_a_kind_none_is_set_of_cancels_nothing_else():
    # "Cancel all the timers" with none set took every alarm and reminder there was.
    timers, _ = _timers()
    utterance.set("wake me at 7 on weekdays")
    await timers.set_timer(at="7", repeat="weekdays")
    utterance.set("remind me at 9 pm to call mom")
    await timers.set_timer(at="21:00", reminder="call mom")
    utterance.set("")
    with pytest.raises(ToolError, match="None that is set"):
        await timers.cancel_timer("all the timers")
    assert len(timers.timers) == 2
    # The commands set for later are timers too, and the rest are kept.
    utterance.set("turn off the lights in 10 minutes")
    await timers.set_timer(minutes=10, command="turn off the lights")
    utterance.set("")
    await timers.set_timer(minutes=5, name="tea")
    assert await timers.cancel_timer("all timers") == (
        "OK: cancelled 'turn off the lights', tea timer")
    assert [t.kind for t in timers.timers] == ["alarm", "reminder"]


async def test_every_day_is_when_one_comes_back_not_all_of_them():
    timers, _ = _timers()
    utterance.set("set an alarm for 7 every day and one for 8 every day")
    await timers.set_timer(at="7 a.m.", repeat="daily")
    await timers.set_timer(at="8 a.m.", repeat="daily")
    utterance.set("")
    with pytest.raises(ToolError, match="which one"):
        await timers.cancel_timer(repeat="every day")
    assert len(timers.timers) == 2
    assert await timers.cancel_timer("every alarm") == (
        "OK: cancelled alarm every day, alarm every day")


async def test_no_alarm_tomorrow_skips_that_day_and_keeps_the_alarm(tmp_path):
    # As it came: "No alarm tomorrow." was `cancel_timer` of "all", and the weekday alarm
    # went for good.
    timers, clock = _timers(path=tmp_path / "timers.json")  # Thursday 17 December, at noon
    utterance.set("set an alarm at 7 on weekdays and call it go to school")
    await timers.set_timer(at="7", repeat="weekdays", name="go to school")
    alarm = timers.timers[0]
    utterance.set("No alarm tomorrow.")
    assert await timers.cancel_timer(name="all") == (
        "OK: the go to school alarm on weekdays will not ring on Friday 18 December "
        "(tomorrow), and is kept for its other days; it rings next on Monday 21 December "
        "at 07:00")
    assert timers.timers == [alarm] and alarm.due == _at(21, 7).timestamp()
    assert await timers.list_timers() == (
        "go to school alarm, at 07:00 on weekdays, not on Friday 18 December (tomorrow)")
    assert alarm.shown()["again"] == "on weekdays, not Fri 18 Dec"
    assert _timers(path=tmp_path / "timers.json")[0].timers[0].skip == ["2026-12-18"]
    # Said again, it was to skip it already.
    assert "was to skip Friday 18 December (tomorrow) already" in (
        await timers.cancel_timer(name="alarm tomorrow"))
    # Set for that day after all, it is the same alarm, ringing then.
    utterance.set("set an alarm for 7 tomorrow")
    assert (await timers.set_timer(at="7")).endswith("tomorrow after all: it was to skip that day")
    assert timers.timers == [alarm] and alarm.due == _at(18, 7).timestamp() and not alarm.skip
    # Another of its days is skipped as well, and gone by, is no more to skip.
    utterance.set("skip Tuesday's alarm")
    await timers.cancel_timer(name="Tuesday's alarm")
    assert alarm.skip == ["2026-12-22"] and alarm.due == _at(18, 7).timestamp()
    clock.now = _at(18, 7)
    timers._again(alarm)
    assert alarm.due == _at(21, 7).timestamp()
    clock.now = _at(21, 7)
    timers._again(alarm)
    assert alarm.due == _at(23, 7).timestamp() and alarm.skip == ["2026-12-22"]
    clock.now = _at(23, 7)
    timers._again(alarm)
    assert alarm.due == _at(24, 7).timestamp() and alarm.skip == []
    # Said with no day, it is cancelled, as ever.
    utterance.set("cancel the alarm")
    assert await timers.cancel_timer(name="alarm") == (
        "OK: cancelled go to school alarm on weekdays")
    utterance.set("")


async def test_an_alarm_cancelled_and_set_anew_in_one_turn_keeps_its_days():
    # As it came: to rename the weekday alarm, and to give it the lights, the model
    # cancelled it and set it anew, and each time it was set once, as not said to come back.
    timers, _ = _timers(now=_at(16, 18))  # Wednesday evening
    asker.set("Bedroom")
    turn_number.set(1)
    utterance.set("wake me at 7 on weekdays")
    await timers.set_timer(at="7", repeat="weekdays")
    turn_number.set(2)
    utterance.set("No alarm tomorrow.")
    await timers.cancel_timer("weekday alarm")
    turn_number.set(3)
    utterance.set("Rename the alarm alarm to Yes, go to school.")
    assert await timers.cancel_timer("weekday alarm") == "OK: cancelled alarm on weekdays"
    assert await timers.set_timer(at="7:00 AM", name="go to school", repeat="weekdays") == (
        "OK: go to school alarm set for 07:00 on weekdays, first on Friday, in place of the "
        "alarm on weekdays set for that time")
    [alarm] = timers.timers
    # And still not tomorrow.
    assert (alarm.name, alarm.days, alarm.skip) == ("go to school", WEEKDAYS, ["2026-12-17"])
    assert alarm.due == _at(18, 7).timestamp()
    turn_number.set(4)
    utterance.set("Make the go to school alarm turn on the bedroom lights.")
    await timers.cancel_timer("go to school")
    said = await timers.set_timer(at="7:00 AM", name="go to school", repeat="weekdays",
                                  command="turn on the bedroom lights")
    assert NOT_AGAIN not in said
    [alarm] = timers.timers
    assert (alarm.command, alarm.days) == ("turn on the bedroom lights", WEEKDAYS)
    # Named anew with nothing said of what it is, it is still the alarm, and not a timer set
    # beside it; and not given a name the model made of what it does.
    turn_number.set(5)
    utterance.set("call it school run")
    await timers.set_timer(at="7:00", name="school run", repeat="weekdays")
    utterance.set("make the alarm turn off the kitchen lights too")
    await timers.set_timer(at="7:00", name="alarm at 7 on weekdays with kitchen lights",
                           repeat="weekdays", command="turn off the kitchen lights")
    [alarm] = timers.timers
    assert (alarm.kind, alarm.name, alarm.days) == ("alarm", "school run", WEEKDAYS)
    # Cancelled in a turn before, it is gone: one set now is a new one, said as it is.
    turn_number.set(6)
    utterance.set("cancel the school run alarm")
    await timers.cancel_timer("school run")
    turn_number.set(7)
    utterance.set("set an alarm for 7")
    await timers.set_timer(at="7", repeat="weekdays")
    assert [(t.name, t.days, t.command) for t in timers.timers] == [("", [], "")]
    utterance.set("")
    turn_number.set(0)
    asker.set("")


async def test_one_cancelled_and_set_anew_with_no_time_is_set_at_its_own():
    # As it came: to rename it, the model cancelled the alarm before it knew when it rang,
    # then set it with no time, and it was gone.
    timers, _ = _timers(now=_at(16, 18))  # Wednesday evening
    asker.set("Bedroom")
    for heard, at, repeat in [("wake me at 8 on weekdays, call it school", "8", "weekdays"),
                              ("set an alarm for 6 on Sunday", "Sunday 6:00", "")]:
        utterance.set(heard)
        await timers.set_timer(at=at, repeat=repeat, name="school" if repeat else "")
    turn_number.set(1)
    utterance.set("School should be named Go to Bed.")
    await timers.cancel_timer("school")
    assert await timers.set_timer(name="Go to Bed") == (
        "OK: Go to Bed alarm set for 08:00 on weekdays, first tomorrow, in place of the "
        "school alarm on weekdays set for that time")
    # One that rings once, on its day.
    turn_number.set(2)
    utterance.set("the sunday alarm should be called early")
    await timers.cancel_timer("Sunday alarm")
    await timers.set_timer(name="early")
    assert [(t.name, t.days, t.due) for t in timers.timers] == [
        ("Go to Bed", WEEKDAYS, _at(17, 8).timestamp()), ("early", [], _at(20, 6).timestamp())]
    # Nor in a later turn: asked when, as ever.
    turn_number.set(3)
    utterance.set("set an alarm called late")
    with pytest.raises(ToolError, match="how long, or for what time"):
        await timers.set_timer(name="late")
    utterance.set("")
    turn_number.set(0)
    asker.set("")


async def test_one_is_renamed_by_its_name_and_keeps_all_else():
    # Asked to, the model said it could not rename an alarm, and then that "go to bed" made
    # no sense as a name.
    timers, _ = _timers(now=_at(16, 18))  # Wednesday evening
    utterance.set("wake me at 8 on weekdays, turn on the bedroom lights then, call it school")
    await timers.set_timer(at="8", repeat="weekdays", name="school",
                           command="turn on the bedroom lights")
    utterance.set("no alarm tomorrow")
    await timers.cancel_timer("school")
    [alarm] = timers.timers
    utterance.set("Go to school should be named Go to Bed alarm.")
    assert await timers.change_timer("school", new_name="Go to Bed alarm") == (
        "OK: the school alarm on weekdays is now the Go to Bed alarm on weekdays")
    assert (alarm.name, alarm.days, alarm.skip, alarm.command) == (
        "Go to Bed", WEEKDAYS, ["2026-12-17"], "turn on the bedroom lights")
    # A reminder's name is what it reminds of; something to do later has none.
    utterance.set("remind me at 9 pm to call mom")
    await timers.set_timer(at="21:00", reminder="call mom")
    utterance.set("rename the call mom reminder to call dad")
    assert await timers.change_timer("call mom", new_name="call dad") == (
        "OK: the reminder: call mom is now the reminder: call dad")
    utterance.set("turn off the lights in 10 minutes")
    await timers.set_timer(minutes=10, command="turn off the lights")
    utterance.set("rename the lights timer to bedtime")
    with pytest.raises(ToolError, match="no name to change"):
        await timers.change_timer("'turn off the lights'", new_name="bedtime")
    # Not to a name the user did not say, nor one of two unsaid.
    utterance.set("rename the alarm")
    with pytest.raises(ToolError, match="did not say 'Wake up'"):
        await timers.change_timer("Go to Bed", new_name="Wake up")
    utterance.set("rename it to wake up")
    with pytest.raises(ToolError, match="which one to change"):
        await timers.change_timer("", new_name="wake up")
    utterance.set("")


async def _in_two_rooms(kids=True):
    """The school alarm set in the bedroom, and one at the same time in the kids room."""
    timers, _ = _timers(now=_at(16, 18))  # Wednesday evening
    timers.reach(cast(Any, {"b1": NS(room="Bedroom"), "k1": NS(room="Kids Room")}),
                 cast(Any, None))
    for bindle, name in [("b1", "school"), *([("k1", "")] if kids else [])]:
        asker.set(bindle)
        utterance.set("wake me at 7 on weekdays" + (f", call it {name}" if name else ""))
        await timers.set_timer(at="7", repeat="weekdays", name=name)
    asker.set("telegram")
    turn_number.set(1)
    return timers


@pytest.fixture
def _afterwards():
    yield
    asker.set("")
    turn_number.set(0)
    utterance.set("")


@pytest.mark.usefixtures("_afterwards")
@pytest.mark.parametrize("heard, call, left", [
    ("change the 7 o'clock alarm to 8", {"name": "7 o'clock alarm", "at": "8:00"},
     ("school", "08:00", WEEKDAYS, "")),
    ("make the bedroom alarm turn on the lights",
     {"name": "bedroom alarm", "command": "turn on the lights"},
     ("school", "07:00", WEEKDAYS, "turn on the lights")),
    ("make the 7 o'clock alarm ring every day", {"name": "alarm", "repeat": "daily"},
     ("school", "07:00", EVERY_DAY, "")),
    ("make it ring on weekends too", {"name": "school", "repeat": "weekends"},
     ("school", "07:00", EVERY_DAY, "")),
    ("make my alarm recurring", {"repeat": "weekdays"}, ("school", "07:00", EVERY_DAY, "")),
    ("call it gym", {"name": "gym", "new_name": "gym"}, ("gym", "07:00", WEEKDAYS, "")),
    ("the school alarm should be called gym", {"name": "school", "new_name": "gym"},
     ("gym", "07:00", WEEKDAYS, "")),
    # The name the model made of what is to be is neither which one nor its name; the days
    # and the command it filled in are not the user's.
    ("change the 7 o'clock alarm to 8", {"name": "8 o'clock alarm", "at": "8",
     "new_name": "8 o'clock alarm", "repeat": "daily", "command": "turn off the bedroom lights"},
     ("school", "08:00", WEEKDAYS, "")),
])
async def test_an_alarm_is_changed_from_another_room_and_rings_where_it_did(heard, call, left):
    # From the Telegram chat it was not found, and a second one was set beside it.
    timers = await _in_two_rooms(kids=False)
    utterance.set(heard)
    said = await timers.change_timer(**call)
    assert said.endswith("It rings in the Bedroom")
    [alarm] = timers.timers
    assert alarm.bindle == "b1"
    assert (alarm.name, alarm.clock(), alarm.days, alarm.command) == left
    hour = int(left[1][:2])
    assert alarm.due == _at(17, hour).timestamp()


@pytest.mark.usefixtures("_afterwards")
async def test_which_of_two_rooms_alarms_is_changed_is_asked_unless_the_room_is_said():
    timers = await _in_two_rooms()
    school, kids = timers.timers
    utterance.set("change the 7 o'clock alarm to 8")
    with pytest.raises(ToolError, match=r"which one to change.*in the Bedroom.*in the Kids Room"):
        await timers.change_timer("7 o'clock alarm", at="8")
    assert (school.clock(), kids.clock()) == ("07:00", "07:00")
    # In the answer, though the model says no more than before.
    utterance.set("change the 7 o'clock alarm to 8 the one in the kids room")
    await timers.change_timer("7 o'clock alarm", at="8")
    assert (school.clock(), kids.clock()) == ("07:00", "08:00")
    # Named by its room, as listed too, though lights of another room are named.
    utterance.set("make the kids alarm turn on the bedroom lights")
    await timers.change_timer("alarm, at 08:00 on weekdays, in the Kids Room",
                              command="turn on the bedroom lights")
    assert (school.command, kids.command) == ("", "turn on the bedroom lights")
    # With none said, the one of the room they are in.
    asker.set("b1")
    utterance.set("change the alarm to 6")
    assert "It rings in" not in await timers.change_timer("alarm", at="6")
    assert (school.clock(), kids.clock()) == ("06:00", "08:00")
    # From the chat, "my alarm" is not the one that has no name: either may be meant.
    asker.set("telegram")
    for tool in (timers.change_timer, timers.cancel_timer):
        utterance.set("change my alarm to 9" if tool == timers.change_timer else "cancel my alarm")
        with pytest.raises(ToolError, match="sk the user which one"):
            await tool("alarm", at="9" if tool == timers.change_timer else "")
    # And cancelled by its room, alone or with all that are set there.
    asker.set("telegram")
    utterance.set("cancel all the alarms in the kids room")
    await timers.cancel_timer("all")
    assert timers.timers == [school]
    utterance.set("cancel the bedroom alarm")
    await timers.cancel_timer("bedroom alarm")
    assert timers.timers == []


@pytest.mark.usefixtures("_afterwards")
async def test_one_cancelled_and_set_anew_from_another_room_is_the_same_one():
    timers = await _in_two_rooms(kids=False)
    utterance.set("the 7 o'clock alarm should turn on the lights")
    await timers.cancel_timer("school")
    await timers.set_timer(at="7", repeat="weekdays", command="turn on the lights")
    [alarm] = timers.timers
    assert (alarm.bindle, alarm.name, alarm.days) == ("b1", "school", WEEKDAYS)
    # But not when one more is asked for.
    turn_number.set(2)
    asker.set("k1")
    utterance.set("cancel the bedroom alarm and set an alarm for 7 here")
    await timers.cancel_timer("bedroom alarm")
    await timers.set_timer(at="7")
    [alarm] = timers.timers
    assert (alarm.bindle, alarm.name, alarm.days) == ("k1", "", [])


@pytest.mark.usefixtures("_afterwards")
async def test_a_new_alarm_is_its_own_in_each_room_and_from_the_chat_says_of_the_other():
    timers = await _in_two_rooms(kids=False)
    utterance.set("set an alarm for 7 tomorrow")
    assert "school alarm on weekdays in the Bedroom rings then as well" in (
        await timers.set_timer(at="7"))
    asker.set("k1")
    assert "as well" not in await timers.set_timer(at="7")
    assert [t.bindle for t in timers.timers] == ["b1", "telegram", "k1"]


@pytest.mark.usefixtures("_afterwards")
async def test_what_cannot_be_changed_says_what_to_do_and_leaves_it_as_it_is():
    timers = await _in_two_rooms(kids=False)
    [alarm] = timers.timers
    before = asdict(alarm)
    for heard, call, says in [
            ("move tomorrow's alarm to 8", {"at": "8"}, "call cancel_timer for that day"),
            ("change my alarm", {}, "ask the user what to change"),
            ("change the kitchen alarm to 8", {"name": "kitchen alarm", "at": "8"}, "None that"),
            ("change my alarm", {"at": "25:00"}, "not a time of day")]:
        utterance.set(heard)
        with pytest.raises(ToolError, match=says):
            await timers.change_timer(**call)
        assert asdict(alarm) == before
    # Taken for a new one with no time: the model is told where to go, and the one spoken of
    # is changed all the same.
    utterance.set("make it turn on the lights when it rings")
    with pytest.raises(ToolError, match="call change_timer"):
        await timers.set_timer(name="alarm", command="turn on the lights")
    utterance.set("make my alarm turn on the lights when it rings")
    await timers.set_timer(name="alarm with lights", command="turn on the lights")
    assert timers.timers == [alarm]
    assert asdict(alarm) == {**before, "command": "turn on the lights"}
    utterance.set("set a timer for 10 minutes")
    await timers.set_timer(minutes=10)
    utterance.set("change the timer to 9 o'clock")
    with pytest.raises(ToolError, match="set by how long"):
        await timers.change_timer("10 minute timer", at="9")


@pytest.mark.parametrize("at, heard, old, days, due", [
    ("8", "change it to 8", _at(17, 7), [], _at(17, 8)),
    # In the half of the day it was in, unless another was said.
    ("8:00", "change the 7 pm alarm to 8", _at(16, 19), EVERY_DAY, _at(16, 20)),
    ("8", "change the 7 pm alarm to 8 in the morning", _at(16, 19), EVERY_DAY, _at(17, 8)),
    ("20:00", "change it to 20", _at(17, 7), [], _at(17, 20)),
    # A day alone keeps the time, and a time alone the day.
    ("Friday", "move it to Friday", _at(17, 7), [], _at(18, 7)),
    ("tomorrow", "move it to tomorrow", _at(20, 7), [], _at(17, 7)),
    ("9", "change the sunday alarm to 9", _at(20, 7), [], _at(20, 9)),
    ("Saturday 9:30", "move it to Saturday at 9:30", _at(20, 7), [], _at(19, 9, 30)),
    ("6", "change it to 6", _at(17, 7), WEEKDAYS, _at(17, 6)),
])
def test_the_new_time_keeps_what_is_not_said_of_it(at, heard, old, days, due):
    assert new_time(at, heard, old, days, _at(16, 18)) == due


async def test_tomorrow_in_the_small_hours_is_the_day_about_to_begin_for_a_skip_too():
    timers, _ = _timers(now=_at(18, 1))  # Friday, at one at night
    utterance.set("wake me at 7 on weekdays")
    await timers.set_timer(at="7", repeat="weekdays")
    utterance.set("no alarm tomorrow")
    assert "will not ring on Friday 18 December (today)" in await timers.cancel_timer()
    assert timers.timers[0].due == _at(21, 7).timestamp()
    utterance.set("")


async def test_a_day_an_alarm_does_not_ring_on_leaves_it_as_it_is():
    timers, _ = _timers()  # Thursday
    utterance.set("wake me at 7 on weekdays")
    await timers.set_timer(at="7", repeat="weekdays")
    utterance.set("no alarm on Saturday")
    assert await timers.cancel_timer(name="alarm") == (
        "OK: nothing changed, as the alarm on weekdays does not ring on Saturday 19 December; "
        "it rings next on Friday 18 December (tomorrow) at 07:00")
    assert len(timers.timers) == 1 and not timers.timers[0].skip
    utterance.set("")


async def test_an_alarm_known_by_its_one_day_is_cancelled_and_one_of_its_days_skipped():
    timers, _ = _timers()  # Thursday
    utterance.set("set an alarm for 8 every Friday")
    await timers.set_timer(at="8", repeat="friday")
    # "This Friday" is one of them.
    utterance.set("cancel this Friday's alarm")
    assert "will not ring on Friday 18 December" in await timers.cancel_timer("Friday alarm")
    assert timers.timers[0].due == _at(25, 8).timestamp()
    # "The Friday alarm" is the alarm.
    utterance.set("cancel the Friday alarm")
    assert await timers.cancel_timer("Friday alarm") == "OK: cancelled alarm on Fridays"
    utterance.set("")


async def test_the_day_said_tells_which_alarm_and_all_of_them_are_only_as_said():
    timers, _ = _timers()  # Thursday
    for heard, at, repeat in [("wake me at 7 on weekdays", "7", "weekdays"),
                              ("wake me at 9 on weekends", "9", "weekends"),
                              ("set an alarm for 6 on Sunday", "Sunday 6:00", "")]:
        utterance.set(heard)
        await timers.set_timer(at=at, repeat=repeat)
    weekdays, weekends, sunday = timers.timers
    # Of the three, the one that rings tomorrow, though the model said "all".
    utterance.set("no alarm tomorrow")
    assert (await timers.cancel_timer("all")).startswith(
        "OK: the alarm on weekdays will not ring on Friday 18 December")
    assert timers.timers == [weekdays, weekends, sunday]
    # All of them on a day are those that ring then: the one on Sunday, cancelled, and the
    # weekend's, skipped.
    utterance.set("cancel all the alarms on Sunday")
    assert await timers.cancel_timer("all alarms") == (
        "OK: cancelled alarm; OK: the alarm on weekends will not ring on Sunday 20 December, "
        "and is kept for its other days; it rings next on Saturday 19 December at 09:00")
    assert timers.timers == [weekdays, weekends]
    # Nor do any on a day they all skip.
    with pytest.raises(ToolError, match="None that is set rings on Friday 18 December"):
        utterance.set("cancel all the alarms on the 18th")
        await timers.cancel_timer("all")
    # And "all" from the model, of what was said to be one, asks which.
    utterance.set("cancel the alarm")
    with pytest.raises(ToolError, match="which one"):
        await timers.cancel_timer("all")
    utterance.set("cancel both")
    assert await timers.cancel_timer("all") == (
        "OK: cancelled alarm on weekdays, alarm on weekends")
    utterance.set("")


async def test_an_alarm_is_named_by_the_day_it_rings_on():
    timers, _ = _timers()  # Thursday
    utterance.set("wake me at 7 on weekdays")
    await timers.set_timer(at="7", repeat="weekdays")
    utterance.set("")
    await timers.set_timer(minutes=10, name="pasta")
    # "Tomorrow's alarm" was named "tomorrow's", which none was.
    assert [t.label() for t in which("tomorrow's alarm", timers.timers)] == ["alarm on weekdays"]
    assert [t.label() for t in which("the alarm on the 21st", timers.timers)] == [
        "alarm on weekdays"]


async def test_an_alarm_with_something_to_do_does_it_then_rings():
    engine, asked, announced, session = _doing()
    timer = Timer(0, "kitchen", name="wake up", command="turn on the bedroom lights",
                  kind="alarm")
    # Not before a bindle is there to ring on, or it would be done twice.
    assert await engine.timers.ring(timer) is False and asked == []
    engine.sessions["kitchen"] = session
    assert await engine.timers.ring(timer) is True
    assert asked == [("turn on the bedroom lights", "kitchen")]
    assert announced == ["This is your wake up alarm."] and session.failed == [False]


async def test_a_reminder_with_something_to_do_does_it_and_is_said():
    engine, asked, announced, session = _doing()
    engine.timers.now = lambda: NOON
    engine.sessions["kitchen"] = session
    asker.set("kitchen")
    utterance.set("turn off the lights at 6 pm and remind me then to call mom")
    assert await engine.timers.set_timer(at="18:00", reminder="call mom",
                                         command="turn off the lights") == (
        "OK: reminder: call mom set for 18:00 today, and will turn off the lights then")
    utterance.set("")
    [timer] = engine.timers.timers
    assert await engine.timers.ring(timer) is True
    assert asked == [("turn off the lights", "kitchen")] and announced == ["Reminder: call mom."]
    assert timer.sound == "chime"


async def test_what_an_alarm_could_not_do_is_said_after_it():
    engine, _, announced, session = _doing(calls=[])
    engine.sessions["kitchen"] = session
    await engine.timers.ring(Timer(0, "kitchen", command="turn on the lights", kind="alarm"))
    assert announced == [
        "This is your alarm. I could not turn on the lights, as you asked me to do now."]
    assert session.failed == [True]


MORNING_TOOLS = [name for name, _ in DAY_PARTS]
SUMMED_UP = "Good morning! The dentist is at nine, and it will be sunny all day."


def _morning(**doing_parts):
    """`_doing`'s timers, with the morning summed up after an alarm, and what they ask and
    say on the bedroom's bindle."""
    engine, asked, announced, session = _doing(**{"reply": SUMMED_UP, "tools": MORNING_TOOLS,
                                                  **doing_parts})
    timers = engine.timers
    assert timers
    timers.morning_summary = True
    engine.sessions["bedroom"] = cast(Session, session)
    return timers, asked, announced, session


async def _rung(timers: Timers, timer: Timer) -> bool:
    """Ring `timer`, and wait for what is said after it."""
    assert timers.ring
    rang = await timers.ring(timer)
    await asyncio.gather(*timers._summing)
    return rang


async def test_the_first_alarm_of_a_morning_heard_is_followed_by_what_the_day_holds():
    timers, asked, announced, session = _morning()
    assert await _rung(timers, Timer(_at(17, 7).timestamp(), "bedroom", name="wake up",
                                     kind="alarm")) is True
    # Asked of an assistant of its own, on the bindle it rang on, and said there after it.
    assert asked == [(f"Good morning! {the_day_asked(MORNING_TOOLS)}", "bedroom")]
    assert announced == ["This is your wake up alarm.", SUMMED_UP]
    assert session.failed == [False, False]
    # Once a morning: the alarm ten minutes later, for one who slept on, is the alarm alone.
    await _rung(timers, Timer(_at(17, 7, 10).timestamp(), "bedroom", kind="alarm"))
    assert len(asked) == 1 and announced[2:] == ["This is your alarm."]
    await _rung(timers, Timer(_at(18, 7).timestamp(), "bedroom", kind="alarm"))
    assert len(asked) == 2 and announced[3:] == ["This is your alarm.", SUMMED_UP]


@pytest.mark.parametrize("timer, parts", [
    # An afternoon's alarm, a timer and a reminder are no morning's.
    (Timer(_at(17, 14).timestamp(), "bedroom", kind="alarm"), {}),
    (Timer(_at(17, 7).timestamp(), "bedroom", name="tea", length=300, kind="timer"), {}),
    (Timer(_at(17, 7).timestamp(), "bedroom", reminder="call mom", kind="reminder"), {}),
    # Nor is there anything to tell of the day without the calendar or the weather.
    (Timer(_at(17, 7).timestamp(), "bedroom", kind="alarm"), {"tools": ["set_lights"]})])
async def test_what_is_not_followed_by_the_day(timer, parts):
    timers, asked, announced, _ = _morning(**parts)
    await _rung(timers, timer)
    assert asked == [] and announced == [timer.announcement()]


async def test_the_day_is_not_told_with_the_summary_off_nor_after_an_alarm_unheard():
    timers, asked, _, session = _morning()
    timers.morning_summary = False
    await _rung(timers, Timer(_at(17, 7).timestamp(), "bedroom", kind="alarm"))
    assert asked == []
    timers.morning_summary = True

    async def gone(text, wanted=lambda: True, sound="chime", failed=False):
        return False  # the bindle went away before it was said

    session.announce = gone
    await _rung(timers, Timer(_at(17, 7).timestamp(), "bedroom", kind="alarm"))
    assert asked == []


async def test_what_the_day_holds_says_what_could_not_be_read_and_a_model_away_says_nothing(
        caplog):
    timers, _, announced, session = _morning(calls=[NS(name="calendar_events", ok=False)])
    await _rung(timers, Timer(_at(17, 7).timestamp(), "bedroom", kind="alarm"))
    assert announced[1] == SUMMED_UP and session.failed == [False, True]  # amber on a board
    timers, _, announced, _ = _morning(error=ConnectionError("the model server is away"))
    await _rung(timers, Timer(_at(17, 7).timestamp(), "bedroom", kind="alarm"))
    # The alarm has rung all the same.
    assert announced == ["This is your alarm."] and "could not sum the morning up" in caplog.text


@pytest.mark.parametrize("said", ["the wake up alarm", "wake up", "Wake-up alarm",
                                  "the alarm called wake up"])
async def test_a_named_alarm_is_cancelled_by_its_name(said):
    timers, _ = _timers()
    for heard in ("set an alarm for 7 every weekday and call it wake up",
                  "set an alarm for 7 on weekends and call it gym"):
        utterance.set(heard)
        await timers.set_timer(at="7", repeat="weekends" if "weekends" in heard else "weekdays")
    utterance.set("")
    assert await timers.cancel_timer(said) == "OK: cancelled wake up alarm on weekdays"
    assert [t.title() for t in timers.timers] == ["gym alarm"]


@pytest.mark.parametrize("heard, name, label", [
    # As it came, and "cancel the alarm alarm" then asked which.
    ("set an alarm at 8 every weekend", "weekend alarm", "alarm on weekends"),
    ("an alarm at 8 on mondays", "Monday", "alarm on Mondays"),
    ("set an alarm at 8 every weekend and call it weekend", "", "weekend alarm on weekends"),
])
async def test_the_days_are_no_name_unless_the_user_gave_it(heard, name, label):
    timers, _ = _timers()
    utterance.set(heard)
    await timers.set_timer(at="8", name=name, repeat="mondays" if "mon" in heard else "weekends")
    assert timers.timers[0].label() == label
    utterance.set("")


@pytest.mark.parametrize("heard, at, name, label", [
    # As it came: the alarm was called "For 12 midnight".
    ("Set an alarm for 12 midnight", "12:00 am", "alarm for 12 midnight", "alarm"),
    ("set an alarm at 7", "7", "At 7", "alarm"),
    ("wake me up at 8 am tomorrow", "8:00", "for 8 am tomorrow", "alarm"),
    ("set a timer for 7 pm", "19:00", "timer for 7 pm", "timer"),
    # Nor is its being one more: as they came, "the new for seven tomorrow alarm", which
    # was then cancelled as the "new 4-7 tomorrow alarm" and found none.
    ("Set a new alarm for seven tomorrow.", "7:00", "new alarm for seven tomorrow", "alarm"),
    ("What a new alarm for seven.", "7:00", "new alarm for seven", "alarm"),
    ("Set a new wake-up alarm at 7.", "7:00", "new wake-up alarm", "wake-up alarm"),
    ("set another pasta timer for 7 pm", "19:00", "another pasta timer", "pasta timer"),
    # A name with more in it than its time is a name.
    ("set an alarm at 7 for the gym", "7", "7 gym", "7 gym alarm"),
    ("set an alarm for 7 and call it 7 am", "7", "", "7 am alarm"),
    ("set an alarm for 7 and call it new year", "7", "", "new year alarm"),
])
async def test_when_it_rings_is_no_name(heard, at, name, label):
    timers, _ = _timers()
    utterance.set(heard)
    await timers.set_timer(at=at, name=name)
    assert timers.timers[0].label() == label
    utterance.set("")


SEVEN, EIGHT = {"at": "7:00"}, {"at": "8:00"}


@pytest.mark.parametrize("heard, call, now", [
    # As it came: the lights were turned on now, and put on the alarm to turn on again.
    ("Set an alarm for seven and turn on the bedroom lights.", SEVEN, True),
    ("wake me up in 20 minutes and turn on the bedroom lights", {"minutes": 20}, True),
    (("Set a recurring alarm for 8 o'clock weekends and turn the bedroom lights on. "
      "Call it wakna."), {**EIGHT, "repeat": "weekends"}, True),
    # What ties them to the alarm: as it came, and as it was put otherwise.
    ("Set an alarm for 7 o'clock. It should turn on the bedroom lights.", SEVEN, False),
    (("Start a recurring alarm for 8 o'clock every day. Then you should start the bedroom "
      "lights and call it a wake up alarm."), {**EIGHT, "repeat": "daily"}, False),
    ("set an alarm for 7 to turn on the bedroom lights", SEVEN, False),
    ("set an alarm for 7 and have it turn on the bedroom lights", SEVEN, False),
    ("set an alarm for 7, turn on the bedroom lights and call it wake up", SEVEN, False),
    # And the answer that put it right, which comes with what it answers: as it came, the
    # lights were still for now.
    (("Set a recurring go-to-school alarm at 8 o'clock every weekday and turn on the bedroom "
      "lights. No, the alarm should turn on the bedroom lights."),
     {**EIGHT, "repeat": "weekdays"}, False),
])
async def test_what_is_said_with_and_alone_is_to_be_done_now_not_as_it_rings(heard, call, now):
    timers, _ = _timers()
    utterance.set(heard)
    said = await timers.set_timer(**call, command="turn on the bedroom lights")
    [alarm] = timers.timers
    assert (alarm.kind, alarm.command) == ("alarm", "" if now else "turn on the bedroom lights")
    assert said.endswith(DO_IT_NOW.format("turn on the bedroom lights")) == now
    utterance.set("")


@pytest.mark.parametrize("heard, later", [
    # As it came: the lights were put on the alarm, and turned on now as well, ten times in
    # ten. All of it is the alarm's, its name aside.
    (("Start a recurring alarm for 8 o'clock every day. Then you should start the bedroom "
      "lights and call it a wake up alarm."), True),
    ("Set an alarm for 7 o'clock. It should turn on the bedroom lights.", True),
    ("set an alarm for 7 to turn on the bedroom lights and play some jazz", True),
    ("wake me up at 7 and then turn on the lights", True),
    ("The go-to-school alarm should turn on the bedroom lights.", True),
    # "And" alone is something to do now (`done_now`), and so is what is said before the
    # alarm, or joined to it by "and" before what ties the rest to it.
    ("set an alarm for 7 and turn on the bedroom lights", False),
    ("Turn off the kitchen lights. Set an alarm for 7 that turns on the bedroom lights.",
     False),
    ("turn off the kitchen lights and set an alarm for 7 to turn on the bedroom", False),
    ("set an alarm for 7 and play some jazz, and have it turn on the lights", False),
    # Nothing tied to it, or no alarm at all: a timer's command is put off by its tool.
    ("set an alarm for 7 every day and call it wake up", False),
    ("turn the lights off in the bedroom in one minute", False),
    ("Can you set an alarm for 7? It should turn on the bedroom lights.", True),
    ("change my alarm to 8 and have it turn on the lights", True),
    ("No, the alarm should turn on the bedroom lights.", True),
    ("set an alarm for 7 that turns on the lights when it rings", True),
    ("wake me at 7, and when it rings turn on the lights", True),
    # No alarm is being set: it is cancelled, quieted, asked about or only mentioned.
    ("Cancel my alarm, then turn off the kitchen lights.", False),
    ("Cancel my alarm for 7, then turn on the kitchen lights.", False),
    ("Stop the alarm then turn on the kitchen lights", False),
    ("Turn my alarm off, then turn on the kitchen lights", False),
    ("Turn off the alarm, then turn on the kitchen lights", False),
    ("no alarm tomorrow, then play some jazz", False),
    ("Snooze the alarm then put the radio on", False),
    ("What time is my alarm set for? Then turn the lights on.", False),
    ("Is my alarm set for 7? Then turn the lights on.", False),
    ("tell the bedroom to wake up and then come down for breakfast", False),
    ("text me that the alarm should be at 7", False),
    ("the alarm will not stop, turn off the bedroom lights", False),
    # Set, with something else to do now.
    ("Set an alarm for 7 that turns on the lights, and play some jazz now", False),
    ("set an alarm for 6 and then turn off the lights", False),
    ("Set an alarm for 6. Then you can turn the bedroom lights off.", False),
    ("wake me at 7 then. Turn off the lights.", False),
    ("wake me at 7 and then turn on the lights and turn the fan off", True),
])
def test_what_is_all_an_alarms_to_do_as_it_rings(heard, later):
    from hobo.timer_words import done_as_it_rings

    assert done_as_it_rings(heard) == later


@pytest.mark.parametrize("heard, name, label", [
    # As they came: the "for 7 and turn on the lights alarm", the second named as the first.
    ("Set an alarm for seven and turn on the bedroom lights.",
     "alarm for 7 and turn on the lights", "alarm"),
    ("Set an alarm for 7 o'clock. It should turn on the bedroom lights.",
     "alarm for 7 and turn on the lights", "alarm"),
    ("set an alarm for 7 and turn on the bedroom lights", "turn on the bedroom lights", "alarm"),
    # Part of what it does is a name all the same.
    ("set a bedroom alarm for 7 and turn on the bedroom lights", "bedroom", "bedroom alarm"),
])
async def test_what_it_does_and_when_is_no_name(heard, name, label):
    timers, _ = _timers()
    utterance.set(heard)
    await timers.set_timer(at="7:00", name=name, command="turn on the bedroom lights")
    assert timers.timers[0].label() == label
    utterance.set("")


async def test_an_alarm_with_no_name_among_named_ones_is_the_alarm():
    # As it came: "cancel the alarm alarm" and "the one named Alarm" asked which, and
    # "the one at 8 o'clock" and "at 8 o'clock on weekends" came as `at` and were refused.
    timers, _ = _timers()
    for heard, at, repeat in [("an alarm at 8 on weekdays, call it go to school", "8", "weekdays"),
                              ("an alarm at 8 on weekends", "8", "weekends"),
                              ("an alarm at 7 on weekends, call it wakna", "7", "weekends")]:
        utterance.set(heard)
        await timers.set_timer(at=at, repeat=repeat)
    utterance.set("")
    assert [t.title() for t in which("alarm", timers.timers)] == ["alarm"]
    assert [t.title() for t in which("Alarm", timers.timers)] == ["alarm"]
    assert await timers.cancel_timer(at="8 o'clock on weekends") == (
        "OK: cancelled alarm on weekends")
    with pytest.raises(ToolError, match="None that is set is that one"):
        await timers.cancel_timer(at="8", repeat="weekends")  # cancelled already
    assert await timers.cancel_timer(at="8 o'clock") == (
        "OK: cancelled go to school alarm on weekdays")
    # Whatever else of setting one comes with it is no reason to refuse.
    assert await timers.cancel_timer(name="wakna", command="turn on the bedroom lights") == (
        "OK: cancelled wakna alarm on weekends")
    assert timers.timers == []


WAKNA = ("Set a recurring alarm for 8 o'clock weekends and turn the bedroom lights on. "
         "Call it wakna.")


@pytest.mark.parametrize("heard, call", [
    # As they came, four times over, each refused as both how long and when.
    (WAKNA, {"at": "weekends", "name": "wakna", "command": "turn on the bedroom lights",
             "repeat": "weekends"}),
    ("Set an alarm for 8 o'clock every weekend.", {"at": "weekends", "repeat": "weekends"}),
    ("Set an alarm for 8 o'clock every weekend.", {"at": "weekends"}),
    # The same time twice: as the time, and as how long.
    ("Set an alarm for 8 o'clock every weekend.", {"at": "8 o'clock", "repeat": "weekends"}),
])
async def test_the_days_or_the_time_given_twice_are_not_both_how_long_and_when(heard, call):
    timers, _ = _timers()  # Thursday, at noon
    utterance.set(heard)
    await timers.set_timer(hours=8, minutes=0, seconds=0, **call)
    [alarm] = timers.timers
    assert (alarm.kind, alarm.days, alarm.length, alarm.due) == (
        "alarm", [5, 6], 0, _at(19, 8).timestamp())
    utterance.set("")


async def test_the_same_alarm_set_again_keeps_its_name_and_what_it_does():
    timers, _ = _timers()  # Thursday, at noon
    utterance.set("set an alarm for 8 tomorrow, turn on the bedroom lights and call it wakna")
    await timers.set_timer(at="8 a.m.", command="turn on the bedroom lights")
    utterance.set("make it recurring")
    said = await timers.set_timer(at="8 a.m.", repeat="daily", command="turn on the alarm")
    assert said == ("OK: wakna alarm set for 08:00 every day, first tomorrow, and will turn "
                    "on the bedroom lights then, in place of the wakna alarm set for that time")
    [alarm] = timers.timers
    assert (alarm.name, alarm.command, alarm.days) == (
        "wakna", "turn on the bedroom lights", EVERY_DAY)
    # A new name, or something new to do, is taken.
    utterance.set("make the 8 o'clock alarm turn on the kitchen lights instead")
    await timers.set_timer(at="8 a.m.", repeat="daily", command="turn on the kitchen lights")
    assert (timers.timers[0].name, timers.timers[0].command) == (
        "wakna", "turn on the kitchen lights")
    utterance.set("")


@pytest.mark.parametrize("clock, due", [(24, (18, 7)), (12, (17, 19))])
async def test_wake_me_at_7_said_at_noon_is_the_morning_on_a_24_hour_clock(clock, due):
    # As it came: "at 7" passed on as 19:00, the model's guess at which seven.
    timers = Timers(now=lambda: NOON, clock=clock)
    utterance.set("Wake me at 7.")
    await timers.set_timer(at="19:00")
    assert timers.timers[0].due == _at(*due).timestamp()
    utterance.set("")


@pytest.mark.parametrize("heard, hours", [("Remind me at nineteen to call mom.", 19),
                                          ("Remind me at twenty-one to call mom.", 21),
                                          ("Remind me at twenty one to call mom.", 21)])
async def test_an_hour_past_twelve_in_words_passed_as_a_length_is_the_time(heard, hours):
    timers = Timers(now=lambda: NOON)
    utterance.set(heard)
    await timers.set_timer(hours=hours, reminder="call mom")
    assert (timers.timers[0].length, timers.timers[0].due) == (0, _at(17, hours).timestamp())
    utterance.set("")


async def test_one_that_could_not_be_rung_is_not_tried_over_and_over_beside_another(
        monkeypatch):
    # With another timer still to come the clock is looked at often, and each look rang
    # the one nobody could hear again, doing what it was set to do each time.
    monkeypatch.setattr("hobo.timers.LOOK_EVERY_S", 0.005)
    timers = Timers()
    rang, there = [], False

    async def ring(timer):
        rang.append(timer.label())
        return there

    timers.ring = ring
    running = asyncio.create_task(timers.run())
    await timers.set_timer(seconds=0.01, name="egg")
    await timers.set_timer(minutes=5, name="pasta")
    await until(lambda: rang)
    await asyncio.sleep(0.1)
    assert rang == ["egg timer"]
    there = True
    timers.retry()  # a bindle connects
    await until(lambda: len(timers.timers) == 1)
    assert rang == ["egg timer", "egg timer"]
    # And by itself, a while later, should no bindle connect.
    there = False
    monkeypatch.setattr("hobo.timers.RETRY_S", 0.05)
    await timers.set_timer(seconds=0.01, name="tea")
    await until(lambda: rang.count("tea timer") == 2)
    running.cancel()


async def test_an_alarm_rung_again_does_what_it_was_set_to_do_once():
    # Its words could not be said (the bindle went away as they were): it is rung again
    # when a bindle is there, and the lights it turned on are not turned on again.
    engine, asked, _, session = _doing(calls=[])
    timer = Timer(time.time(), "kitchen", command="turn on the lights", kind="alarm")
    engine.timers.timers.append(timer)
    said = []

    async def away(text, wanted, sound="chime", failed=False):
        said.append(text)
        return False

    session.announce = away
    engine.sessions["kitchen"] = session
    assert await engine.timers.ring(timer) is False
    assert await engine.timers.ring(timer) is False
    assert asked == [("turn on the lights", "kitchen")]
    # What could not be done is said each time it rings, though it was tried once.
    failed = "This is your alarm. I could not turn on the lights, as you asked me to do now."
    assert said == [failed] * 2
    # Kept with it: a restart in between does not do it again either.
    assert timer.done_for == timer.due


async def test_one_that_rings_once_is_not_done_hours_late():
    timers, clock = _timers()
    rang = []

    async def ring(timer):
        rang.append((timer.label(), timer.done_for == timer.due, timer.failed))
        return True

    timers.ring = ring
    utterance.set("play some jazz at 1 pm")
    await timers.set_timer(at="13:00", command="play some jazz")
    utterance.set("remind me at 1 pm to call mom")
    await timers.set_timer(at="13:00", reminder="call mom")
    clock.now = _at(17, 16)  # Hobo was not running until four
    running = asyncio.create_task(timers.run())
    await until(lambda: len(rang) == 2)
    # The reminder is said late; the music is not played, and its bindle told why.
    late = "I did not play some jazz: that was for 13:00, and it is too late now."
    assert sorted(rang) == [("'play some jazz'", True, late), ("reminder: call mom", False, "")]
    running.cancel()
    utterance.set("")


async def test_an_alarm_for_another_day_at_the_same_time_is_set_beside_it():
    timers, _ = _timers()  # Thursday, at noon
    utterance.set("wake me at 7 tomorrow")
    await timers.set_timer(at="7 a.m.")
    utterance.set("set an alarm for 7 on Saturday")
    said = await timers.set_timer(at="Saturday 7:00")
    assert "in place of" not in said
    assert [datetime.fromtimestamp(t.due) for t in timers.timers] == [_at(18, 7), _at(19, 7)]
    # The same day again is the one set already, set again.
    utterance.set("wake me at 7 tomorrow")
    assert "in place of" in await timers.set_timer(at="7 a.m.")
    assert len(timers.timers) == 2
    utterance.set("")


async def test_an_alarm_set_once_when_one_that_comes_back_rings_is_not_set_twice():
    # Both rang at 07:00, the one after the other had been stopped.
    timers, _ = _timers()  # Thursday, at noon
    asker.set("bedroom")
    utterance.set("set an alarm for 7 every weekday")
    await timers.set_timer(at="7", repeat="weekdays")
    utterance.set("wake me at 7 tomorrow")
    assert await timers.set_timer(at="7") == (
        "OK: no other alarm set, as the alarm on weekdays rings at 07:00 tomorrow already")
    assert [t.label() for t in timers.timers] == ["alarm on weekdays"]
    # It is set on a day that one does not ring, on another bindle, or to do more.
    utterance.set("wake me at 7 on Saturday")
    assert "set for 07:00 on Saturday" in await timers.set_timer(at="Saturday 7")
    utterance.set("wake me at 7 tomorrow and then turn on the lights")
    assert "set for 07:00 tomorrow" in await timers.set_timer(
        at="7", command="turn on the lights")
    asker.set("kitchen")
    utterance.set("wake me at 7 tomorrow")
    assert "set for 07:00 tomorrow" in await timers.set_timer(at="7")
    assert len(timers.timers) == 4
    utterance.set("")


async def test_one_that_rings_once_on_another_day_is_listed_and_cancelled_by_its_day():
    # Listed as "at 08:00", the one for Sunday was taken for tomorrow's; and "the Sunday
    # reminder" was none that was set, as one that rings once has no days.
    timers, _ = _timers()  # Thursday, at noon
    utterance.set("remind me on Sunday at 8 to call mom")
    await timers.set_timer(at="Sunday 08:00", reminder="call mom")
    utterance.set("remind me tomorrow at 9 to water the plants")
    await timers.set_timer(at="09:00", reminder="water the plants")
    utterance.set("set an alarm for 7 every Sunday")
    await timers.set_timer(at="7", repeat="sunday")
    # Tomorrow's at 9 is the next 09:00 there is: that needs no day.
    assert await timers.list_timers() == (
        "reminder: water the plants, at 09:00; alarm, at 07:00 on Sundays; "
        "reminder: call mom, at 08:00 on Sunday")
    utterance.set("cancel the reminder on Sunday")
    assert await timers.cancel_timer("reminder") == "OK: cancelled reminder: call mom"
    utterance.set("remind me on Sunday at 8 to call mom")
    await timers.set_timer(at="Sunday 08:00", reminder="call mom")
    utterance.set("")
    assert await timers.cancel_timer("the Sunday reminder") == "OK: cancelled reminder: call mom"
    assert [t.label() for t in timers.timers] == ["reminder: water the plants",
                                                  "alarm on Sundays"]


@pytest.mark.parametrize("kept", [
    [{"due": None, "name": "egg"}],
    [{"due": 1000.0, "days": "daily"}],
    [{"due": 1000.0, "kind": "egg"}],
    [{"due": 1000.0, "colour": "red"}],
    [{"due": 1000.0, "at": "half past two"}],
    [{"due": 1000.0, "skip": "2026-12-31"}],
    [{"due": 1000.0, "skip": ["tomorrow"]}],
    {"due": 1000.0},
    ["egg"],
])
async def test_timers_kept_wrong_are_set_aside_not_rung(tmp_path, caplog, kept):
    # One with no time loaded, and the first look at the clock ended the ringing of all.
    path = tmp_path / "timers.json"
    path.write_text(json.dumps(kept))
    timers, _ = _timers(path=path)
    assert timers.timers == [] and "cannot be read" in caplog.text
    assert [p.name.startswith("timers.json.damaged-") for p in tmp_path.iterdir()] == [True]
    await timers.set_timer(minutes=10, name="pasta")  # and the next is kept as ever
    assert len(json.loads(path.read_text())) == 1


# What was said, the model's call to `set_timer`, and what of the timer asked for that
# decides (`read_call`): the words read into a form before anything is set.
ASKED = [
    # Said to come back on no day in particular, every day, whatever the model guessed; and
    # on the days said, as the model passed them.
    ("make it recurring", {"at": "8:00", "repeat": "weekdays"}, {"days": EVERY_DAY}),
    ("set an alarm for 8 every day", {"at": "8:00", "repeat": "weekends"}, {"days": EVERY_DAY}),
    ("make it recurring on weekdays", {"at": "8:00", "repeat": "weekdays"}, {"days": WEEKDAYS}),
    ("set an alarm for 8 every monday and thursday", {"at": "8:00", "repeat": "monday, thursday"},
     {"days": [0, 3]}),
    # Naming it is not something to do.
    ("set an alarm for 7 and call it wake up", {"at": "7", "command": "call it wake up"},
     {"kind": "alarm", "name": "wake up", "command": "", "no_command": True}),
    ("set an alarm for 6 and call it a wake up alarm", {"at": "6"},
     {"kind": "alarm", "name": "wake up", "called": True}),
    # To be reminded of, not done: given as the command, or as the name.
    ("remind me at 6 to call mom", {"at": "6", "command": "call mom"},
     {"kind": "reminder", "reminder": "call mom", "command": ""}),
    ("remind me every Sunday at 8 to take out the trash",
     {"at": "8", "name": "take out the trash", "repeat": "sunday"},
     {"kind": "reminder", "reminder": "take out the trash", "name": "", "days": [6]}),
    ("remind me at 6 p.m. to call mom", {"at": "6 pm", "command": "call mom"},
     {"kind": "reminder", "reminder": "call mom", "command": ""}),
    ("Remind me, at 6, that I need to call mom.", {"at": "6", "command": "call mom"},
     {"kind": "reminder", "reminder": "call mom", "command": ""}),
    ("remind me to buy milk and eggs at 6", {"at": "6", "command": "buy milk and eggs"},
     {"kind": "reminder", "reminder": "buy milk and eggs", "command": ""}),
    ("remind me at 6 to call mom and remind me at 7 to feed the cat",
     {"at": "7", "command": "feed the cat"}, {"kind": "reminder", "reminder": "feed the cat"}),
    # But another request said after one is not more of what to be reminded of. All were
    # the reminder's: the lights, the alarm (no alarm was set), and the pasta timer.
    ("remind me at 6 to call mom and turn off the lights at 7",
     {"at": "7", "command": "turn off the lights"},
     {"kind": "command", "reminder": "", "command": "turn off the lights"}),
    ("remind me to turn on the oven at 6, then turn off the lights at 7",
     {"at": "7", "command": "turn off the lights"},
     {"kind": "command", "reminder": "", "command": "turn off the lights"}),
    ("remind me at 6 to call mom and set an alarm for 7 to turn on the bedroom lights",
     {"at": "7", "command": "turn on the bedroom lights"},
     {"kind": "alarm", "reminder": "", "command": "turn on the bedroom lights"}),
    ("remind me at 6 to call mom and set a pasta timer for 10 minutes",
     {"minutes": 10, "name": "pasta"}, {"kind": "timer", "reminder": "", "name": "pasta"}),
    # A reminder with a command of its own, in one call, keeps both and is said: the
    # command was dropped, or the reminder was a command done without a word.
    ("remind me at 6 to call mom and turn off the lights then",
     {"at": "6", "reminder": "call mom", "command": "turn off the lights"},
     {"kind": "reminder", "reminder": "call mom", "command": "turn off the lights"}),
    ("turn off the lights at 6 and remind me then to call mom",
     {"at": "6", "reminder": "call mom", "command": "turn off the lights"},
     {"kind": "reminder", "reminder": "call mom", "command": "turn off the lights"}),
    # What it is, by what the user called it: "alarm" is no name.
    ("set an alarm for 8", {"at": "8", "name": "alarm"}, {"kind": "alarm", "name": ""}),
    ("set a daily alarm for 7", {"at": "7", "name": "daily alarm", "repeat": "daily"},
     {"kind": "alarm", "name": "", "days": EVERY_DAY}),
    ("set an alarm for 12 midnight", {"at": "00:00", "name": "for 12 midnight"},
     {"kind": "alarm", "name": ""}),
    # A timer named, with something to do, still rings; a bare one is the command.
    ("set a pasta timer for ten minutes, and turn off the kitchen lights then",
     {"minutes": 10, "name": "pasta", "command": "turn off the kitchen lights"},
     {"kind": "timer", "name": "pasta", "command": "turn off the kitchen lights",
      "length": 600}),
    ("set a timer for 10 minutes called pasta and turn off the lights then",
     {"minutes": 10, "command": "turn off the lights"},
     {"kind": "timer", "name": "pasta", "command": "turn off the lights"}),
    ("set a timer to turn off the lights in 10 minutes",
     {"minutes": 10, "command": "turn off the lights"}, {"kind": "command", "name": ""}),
    # A command the user did not give, or one that is the timer itself, is dropped.
    ("set a timer for 5 minutes", {"minutes": 5, "command": "turn on the lights"},
     {"kind": "timer", "command": "", "no_command": True}),
    ("wake me up at 7", {"at": "7", "command": "wake me up"},
     {"kind": "alarm", "command": "", "no_command": True}),
    # Coming back only where it was said to.
    ("wake me up at 7 on weekdays", {"at": "7", "repeat": "weekdays"},
     {"kind": "alarm", "days": WEEKDAYS}),
    ("wake me up at 7", {"at": "7", "repeat": "daily"},
     {"kind": "alarm", "days": [], "not_again": True}),
    ("make it recurring", {"at": "8", "repeat": "daily"},
     {"kind": "alarm", "days": EVERY_DAY, "asked_days": EVERY_DAY}),
    ("remind me every week on Friday at 9 to water the plants",
     {"at": "Friday 9:00", "reminder": "water the plants", "repeat": "weekly"},
     {"kind": "reminder", "at": "9:00", "on": [4], "days": [4], "weekly": True}),
    # A time of day passed on as how long.
    ("set an alarm at 2110", {"hours": 21, "minutes": 10},
     {"kind": "alarm", "at": "21:10", "length": 0}),
    ("set an alarm for 8 tomorrow", {"at": "8", "hours": 8}, {"at": "8", "length": 0}),
]


@pytest.mark.parametrize("heard, call, expected", ASKED)
def test_a_call_is_read_into_what_was_asked_for(heard, call, expected):
    asked = read_call(heard, **call)
    assert {key: getattr(asked, key) for key in expected} == expected


@pytest.mark.parametrize("heard, call, refused", [
    # The day without the time: kept, it was a timer of the eight "hours" the model gave.
    ("set an alarm for Sunday", {"at": "Sunday"}, "Give `at` as the time"),
    ("set a timer", {"minutes": 10, "at": "19:00"}, "either how long or a time of day"),
    ("set a timer for ten minutes every day", {"minutes": 10, "repeat": "daily"},
     "To come back it needs `at`"),
    ("set a timer", {"minutes": "ten"}, "Not a number: 'ten'"),
])
def test_a_call_that_cannot_be_set_says_what_to_give(heard, call, refused):
    with pytest.raises(ToolError, match=re.escape(refused)):
        read_call(heard, **call)
