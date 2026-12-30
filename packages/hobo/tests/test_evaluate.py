"""How `hobo-eval` scores a command: what the model did against what was expected."""

from datetime import date, datetime
from types import SimpleNamespace as NS

from hobo.config import Config
from hobo.evaluate import (
    CASES,
    IN_A_ROOM,
    Left,
    On,
    asks,
    assistant_for_case,
    done_as_expected,
)
from hobo.llm import Thinking
from hobo.timer_words import EVERY_DAY
from hobo.timers import Timers
from hobo.tools.base import utterance

KITCHEN_OFF = ("set_state", "Kitchen", {"on": False})


def test_each_action_expected_is_met_by_one_of_its_own():
    # Expected twice, met once: a stray action beside it must not pass.
    expected = [KITCHEN_OFF, ("set_state", "Kitchen", None)]
    stray = ("set_state", "Bedroom", {"on": True})
    assert not done_as_expected(expected, [KITCHEN_OFF, stray])
    assert done_as_expected(expected, [("set_state", "Kitchen", {"brightness": 5.0}),
                                       KITCHEN_OFF])


def test_the_order_of_the_actions_does_not_count_nor_does_what_is_not_asked_about():
    expected = [("set_state", "Kitchen", {"on": False}), ("sonos_pause", "Kitchen")]
    actions = [("sonos_pause", "Kitchen"), ("set_state", "Kitchen", {"on": False, "x": 1})]
    assert done_as_expected(expected, actions)
    assert not done_as_expected(expected, actions[:1])


async def test_a_timer_left_is_judged_by_what_is_set_not_by_the_calls_that_set_it():
    # "Make it recurring" came both ways: a daily alarm set over the first, and one set
    # after the first was cancelled. Held to the calls, the case passed the first alone.
    expected = [Left(kind="alarm", at="08:00", days=EVERY_DAY)]
    for between in [[], [{"name": "alarm"}]]:
        timers, actions = Timers(), []
        utterance.set("set an alarm for 8 am")
        await timers.set_timer(at="8:00 am")
        actions.append(("info", "set_timer", {}))
        utterance.set("make it recurring")
        for arguments in between:
            await timers.cancel_timer(**arguments)
            actions.append(("info", "cancel_timer", arguments))
        await timers.set_timer(at="8:00 am", repeat="daily")
        actions.append(("info", "set_timer", {}))
        assert done_as_expected(expected, actions, left=timers.timers)
        # What is not a timer's call still counts, and so does a timer left beside it.
        assert not done_as_expected(expected, [*actions, KITCHEN_OFF], left=timers.timers)
        assert not done_as_expected(expected, actions, left=timers.timers * 2)
    utterance.set("")


async def test_a_timer_left_skips_the_day_said_as_it_is_when_the_case_is_checked():
    now = datetime(2026, 12, 22, 12)
    timers = Timers(now=lambda: now)
    utterance.set("set an alarm for 7 every day")
    await timers.set_timer(at="7", repeat="daily")
    expected = [Left(kind="alarm", days=EVERY_DAY, skips="tomorrow")]
    assert not done_as_expected(expected, [], now=now, left=timers.timers)
    utterance.set("no alarm tomorrow")
    await timers.cancel_timer("all")
    assert done_as_expected(expected, [], now=now, left=timers.timers)
    # A day later, "tomorrow" is a day it rings on.
    assert not done_as_expected(expected, [], now=datetime(2026, 12, 23, 12),
                                left=timers.timers)
    utterance.set("")


def test_a_day_is_the_one_it_is_when_the_case_is_checked():
    # Worked out as the cases were made, a run that went on past a day's end held the
    # calendar to the day before's "tomorrow".
    expected = [asks("calendar_events", {"on": On("tomorrow")})]
    asked = [("info", "calendar_events", {"day": "tomorrow", "on": date(2026, 12, 23)})]
    assert done_as_expected(expected, asked, now=datetime(2026, 12, 22, 12))
    assert not done_as_expected(expected, asked, now=datetime(2026, 12, 23, 12))


def test_no_case_holds_a_day_worked_out_before_it_is_checked():
    def dates(held):
        if isinstance(held, date):
            yield held
        elif isinstance(held, dict):
            for value in held.values():
                yield from dates(value)
        elif isinstance(held, (tuple, list)):
            for value in held:
                yield from dates(value)

    assert list(dates([*CASES, *IN_A_ROOM])) == []


async def test_each_case_is_asked_of_an_assistant_made_as_the_homes_are():
    cfg = Config()
    cfg.conversation.max_messages, cfg.timers.clock = 6, 12
    thinking = Thinking()
    first, home, _ = assistant_for_case(cfg, NS(), thinking)
    second, _, _ = assistant_for_case(cfg, NS(), thinking)
    # The conversation settings are config.toml's, not the defaults, and the hours are read
    # on the clock Hobo reads them on.
    assert first.conversation is cfg.conversation and first.thinking is second.thinking
    assert home.timers.clock == home.calendar.clock == 12
    # The memory is the case's own, and kept nowhere.
    await first.memory.remember("the spare key is in the blue bowl")
    assert first.memory.path is None and second.memory.notes == []


async def test_a_case_whose_model_call_fails_fails_and_the_run_goes_on(monkeypatch, capsys):
    # One model call that timed out ended the whole run, with no score.
    import asyncio

    from hobo import evaluate

    monkeypatch.setattr(evaluate, "load_config", Config)
    monkeypatch.setattr(evaluate, "new_client", lambda cfg: NS(close=lambda: asyncio.sleep(0)))
    monkeypatch.setattr(evaluate, "CASES", [("lights off", []), ("hello", [])])
    monkeypatch.setattr(evaluate, "IN_A_ROOM", [])
    asked = []

    def case(cfg, client, thinking):
        async def ask(text):
            asked.append(text)
            if text == "lights off":
                raise TimeoutError
            return NS(reply="Hello.", total=1.0, first_tool_at=None, timing=lambda: "")

        return NS(ask=ask, room="", rude=False), NS(timers=NS(timers=[])), []

    monkeypatch.setattr(evaluate, "assistant_for_case", case)
    await evaluate.run(None, verbose=False)
    printed = capsys.readouterr().out
    assert asked == ["lights off", "hello"]
    assert "could not be asked: TimeoutError" in printed and ": 1/2 correct" in printed
