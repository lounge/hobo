"""Score a model on sample commands against a pretend home: accuracy and speed."""

from __future__ import annotations

import argparse
import asyncio
import re
import statistics
from collections.abc import Callable, Sequence
from datetime import date, datetime

from .config import Config, load_config
from .day_words import day_said
from .devices import Home, fake_home
from .fakes import FAKE_PHONE
from .llm import Assistant, Thinking, new_client
from .memory import Memory
from .server import home_assistant
from .timer_words import EVERY_DAY, WEEKDAYS
from .timers import Timer, Timers
from .tools.base import reason


def plays(room: str, item: str, tracks: int = 5) -> list[tuple]:
    """What starting a Spotify item records: one track, play, then the rest."""
    first = item if tracks == 1 else f"{item}#1"
    out = [("queue", room, first, 1), ("play_from_queue", room), ("drop", room, None, None)]
    if tracks > 1:
        out.append(("queue", room, f"{item}#2", tracks - 1))
    return out


def plays_musik(room: str) -> list[tuple]:
    return plays(room, "spotify:playlist:musik")


def asks(tool: str, arguments: dict | None = None) -> tuple:
    """An information tool called, with at least these arguments (None: with any)."""
    return ("info", tool, arguments)


class Mentions:
    """A text the model words itself, held only to its subject: what was sent to the phone
    is what was found this turn, not the reply before."""

    def __init__(self, word: str) -> None:
        self.word = word

    def __call__(self, text) -> bool:
        return self.word.lower() in str(text).lower()

    def __repr__(self) -> str:
        return f"mentions {self.word!r}"


class Reply:
    """The reply to the last command, held to `check`: for what a command that does nothing
    must not say. Not an action, so not matched against them."""

    def __init__(self, check: Callable[[str], bool], what: str) -> None:
        self.check, self.what = check, what

    def __repr__(self) -> str:
        return f"a reply that {self.what}"


class Left:
    """The one timer left set once the case is done, with these fields, and not the calls
    that left it: the timers' calls are then held to no list. "Make it recurring" came as
    a daily alarm set over the first, or as one set after the first was cancelled, both
    what was meant, and the calls expected held the case to one of them: it was lost 10
    in 10. And a day it is not to ring on (`skips`), in words, settled as `On` is. A field
    may be held to a check of its own (`Mentions`): a name as the model wrote it, "Go to Bed"."""

    def __init__(self, skips: str = "", **fields) -> None:
        self.skips, self.fields = skips, fields

    def check(self, timers: list[Timer], now: datetime) -> bool:
        return len(timers) == 1 and all(
            value(getattr(timers[0], name)) if isinstance(value, Mentions)
            else getattr(timers[0], name) == value for name, value in self.fields.items()) and (
            not self.skips or not timers[0].rings_on(day_said(self.skips, now)[0]))

    def __repr__(self) -> str:
        skips = f", not ringing {self.skips}" if self.skips else ""
        return f"one timer left, with {self.fields}{skips}"


TIMER_TOOLS = {tool.name for tool in Timers().tools()}


class On:
    """The date a day in words is, as the calendar settles it, on the day the case is
    checked (`done_as_expected`). Worked out once, as `CASES` was made, a run that went on
    past the end of a day, or one long after the import, held the calendar to the day the
    cases were made on."""

    def __init__(self, day: str) -> None:
        self.day = day

    def on(self, now: datetime) -> date:
        return day_said(self.day, now)[0]

    def __repr__(self) -> str:
        return f"the date of {self.day!r}"


# (what is said, actions the home must record). An expected action matches a
# recorded one when the kind and name agree and its state is a subset. Several
# things said, as a tuple, are one conversation.
# As it was said, in one breath.
WAKE_UP_ALARM = ("Start a recurring alarm for 8 o'clock every day. Then you should start the "
                 "bedroom lights and call it a wake up alarm.")

CASES: list[tuple[str | tuple[str, ...], list[tuple]]] = [
    ("turn on the living room lights", [("set_state", "Living Room", {"on": True})]),
    ("turn off the kitchen lights", [("set_state", "Kitchen", {"on": False})]),
    ("lights off in the bedroom please", [("set_state", "Bedroom", {"on": False})]),
    ("switch all the lights off", [("set_state", "all", {"on": False})]),
    ("turn all the lights on", [("set_state", "all", {"on": True})]),
    ("set the living room to 30 percent", [("set_state", "Living Room", {"brightness": 30.0})]),
    ("dim the bedroom to ten percent", [("set_state", "Bedroom", {"brightness": 10.0})]),
    ("make the office lights full brightness", [("set_state", "Office", {"brightness": 100.0})]),
    ("kitchen lights to half", [("set_state", "Kitchen", {"brightness": 50.0})]),
    ("make the living room blue", [("set_state", "Living Room", {"color_xy": (0.153, 0.06)})]),
    ("set the bedroom lights to red", [("set_state", "Bedroom", {"color_xy": (0.675, 0.322)})]),
    ("warm white in the kitchen", [("set_state", "Kitchen", {"color_temp": 400})]),
    ("turn on the desk lamp", [("set_state", "Desk Lamp", {"on": True})]),
    ("turn off the floor lamp", [("set_state", "Floor Lamp", {"on": False})]),
    ("turn on the hallway", [("set_state", "Hallway", {"on": True})]),
    ("turn off the downstairs lights", [("set_state", "Downstairs", {"on": False})]),
    ("movie time in the living room", [("recall_scene", "Living Room", "Movie")]),
    ("set the relax scene in the bedroom", [("recall_scene", "Bedroom", "Relax")]),
    ("activate nightlight", [("recall_scene", "Bedroom", "Nightlight")]),
    ("turn off the bedroom and the office", [("set_state", "Bedroom", {"on": False}),
                                             ("set_state", "Office", {"on": False})]),
    ("pause the music", [("pause", "Kitchen")]),
    ("skip this song", [("next", "Kitchen")]),
    ("go back to the previous track", [("previous", "Kitchen")]),
    ("resume the music in the kitchen", [("play", "Kitchen")]),
    ("start the music in the bedroom", [("play", "Bedroom")]),
    ("put the music back on", [("play", "Kitchen")]),
    ("play some music in the living room", [("play", "Living Room")]),
    ("stop the music in the living room", [("pause", "Living Room")]),
    ("set the kitchen volume to 30", [("volume", "Kitchen", 30)]),
    ("turn it up a bit", [("volume", "Kitchen", None)]),
    ("turn the volume down in the kitchen", [("volume", "Kitchen", None)]),
    ("play radio swiss jazz in the bedroom", [("play_uri", "Bedroom", "x-radio:Radio Swiss Jazz")]),
    ("play morning coffee in the kitchen", [("play_uri", "Kitchen", "x-radio:Morning Coffee")]),
    ("Start the playlist music.", plays_musik("Kitchen")),
    ("Start to play list music in bedroom.", plays_musik("Bedroom")),
    ("Start a playlist music in bedroom.", plays_musik("Bedroom")),
    ("play my playlist musik in the living room", plays_musik("Living Room")),
    ("put on the music playlist", plays_musik("Kitchen")),
    ("start my playlist workout", []),
    ("play my playlist jobb in the kitchen", plays("Kitchen", "spotify:playlist:Jobb")),
    ("put on bluegrass", plays("Kitchen", "spotify:playlist:Bluegrass")),
    ("play some jazz", plays("Kitchen", "spotify:playlist:Jazz Classics")),
    ("put on some trance in the bedroom", plays("Bedroom", "spotify:playlist:Trance Classics")),
    # A call for each room, and the second joins the first, to play in step.
    ("play jazz in the kitchen and the living room",
     [*plays("Kitchen", "spotify:playlist:Jazz Classics"), ("join", "Living Room", "Kitchen")]),
    ("play blues", plays("Kitchen", "spotify:playlist:Best Blues")),
    ("play sleep token", plays("Kitchen", "spotify:artist:Sleep Token")),
    ("play some sleep token in the bedroom", plays("Bedroom", "spotify:artist:Sleep Token")),
    ("play the album take me back to eden", plays("Kitchen", "spotify:album:Take Me Back To Eden")),
    ("play the song free bird", plays("Kitchen", "spotify:track:Free Bird", tracks=1)),
    ("play free bird by lynyrd skynyrd in the living room",
     plays("Living Room", "spotify:track:Free Bird", tracks=1)),
    ("play music", [("play", "Kitchen")]),
    ("shuffle the music", [("shuffle", "Kitchen", True)]),
    ("Put the playlist in shuffle.", [("shuffle", "Kitchen", True)]),
    ("turn off shuffle in the kitchen", [("shuffle", "Kitchen", False)]),
    ("Activate repeat.", [("repeat", "Kitchen", True)]),
    ("repeat this song", [("repeat", "Kitchen", "ONE")]),
    ("turn off repeat", [("repeat", "Kitchen", False)]),
    ("group the bedroom with the kitchen", [("join", "Bedroom", "Kitchen")]),
    ("take the bedroom out of the group", [("unjoin", "Bedroom")]),
    (("turn off the kitchen lights", "undo that"),
     [("set_state", "Kitchen", {"on": False}), ("restore", "Kitchen")]),
    ("dim the living room to 20 percent and pause the music",
     [("set_state", "Living Room", {"brightness": 20.0}), ("pause", "Kitchen")]),
    # Talk that must leave the home alone.
    ("what time is it", []),
    ("good morning", []),
    ("activate rude mode", []),
    ("remember that the spare key is in the blue bowl", []),
    # A question about the home changes nothing in it.
    ("are the kitchen lights on", []),
    ("what is playing in the kitchen", []),
    # Questions about the world outside.
    ("what's the weather like", [asks("get_weather")]),
    ("will it rain tomorrow", [asks("get_weather", {"when": "tomorrow"})]),
    ("how cold is it outside right now", [asks("get_weather")]),
    ("what's the weather in Paris", [asks("get_weather", {"place": "Paris"})]),
    ("will it snow on saturday", [asks("get_weather", {"when": "saturday"})]),
    ("what's in the news", [asks("get_news", {})]),
    (("give me the headlines", "tell me more about the second one"),
     [asks("get_news", {}), asks("read_more")]),
    ("who was ada lovelace", [asks("look_up")]),
    ("what is 15 percent of 240", [asks("calculate")]),
    ("what's 1250 divided by 4", [asks("calculate")]),
    ("what's the weather and what's in the news", [asks("get_weather"), asks("get_news", {})]),
    # Timers, alarms and reminders.
    ("set a timer for 10 minutes", [asks("set_timer", {"minutes": 10})]),
    ("set a pasta timer for 8 minutes", [asks("set_timer", {"minutes": 8, "name": "pasta"})]),
    ("timer, 90 seconds", [asks("set_timer")]),
    ("remind me in 20 minutes to check the oven", [asks("set_timer", {"minutes": 20})]),
    ("wake me up at 7 tomorrow morning", [asks("set_timer", {"kind": "alarm"})]),
    ("remind me at 6 pm to call mom", [asks("set_timer", {"kind": "reminder"})]),
    # An alarm is one, not a command to turn an alarm on, and comes back if asked to.
    ("set an alarm for tomorrow at 8 a.m.", [asks("set_timer", {"kind": "alarm", "days": []})]),
    ("Set an alarm tomorrow at 8 o'clock.", [asks("set_timer", {"kind": "alarm", "days": []})]),
    ("wake me up at 6:30 every weekday",
     [asks("set_timer", {"kind": "alarm", "days": [0, 1, 2, 3, 4]})]),
    ("set an alarm for 7 every day", [asks("set_timer", {"kind": "alarm", "days": EVERY_DAY})]),
    ("Set an alarm at seven every day.",
     [asks("set_timer", {"kind": "alarm", "days": EVERY_DAY})]),
    # An alarm that does something as well, with a name: it was the command alone, and the
    # lights were turned on at once as well (`done_as_it_rings`).
    (WAKE_UP_ALARM,
     [asks("set_timer", {"kind": "alarm", "days": EVERY_DAY, "name": "wake up"})]),
    # Named, and nothing to do: "call it wake up" came as the command.
    ("set an alarm for 7 every day and call it wake up",
     [asks("set_timer", {"kind": "alarm", "name": "wake up", "command": ""})]),
    # One of two alarms, by its time: both were "alarm", and neither could be cancelled.
    (("set an alarm for 8 am", "set an alarm for 9 am", "cancel the 8 o'clock alarm"),
     [asks("set_timer"), asks("set_timer"), asks("cancel_timer")]),
    # The one with no name among named ones: "alarm" asked which, of every alarm.
    (("set an alarm at 8 every weekday and call it go to school",
      "set an alarm at 8 every weekend", "cancel the alarm alarm"),
     [asks("set_timer"), asks("set_timer"), asks("cancel_timer")]),
    # The time and the days in answer to "what time?": the model left the days out.
    (("set a recurring alarm", "7 p.m. every day"),
     [asks("set_timer", {"kind": "alarm", "days": EVERY_DAY})]),
    ("remind me every Sunday at 8 to take out the trash",
     [asks("set_timer", {"kind": "reminder", "days": [6]})]),
    (("set an alarm for 8 am", "make it recurring"),
     [Left(kind="alarm", at="08:00", days=EVERY_DAY)]),
    # One day of an alarm that comes back is skipped, and the alarm kept: "No alarm
    # tomorrow." came as `cancel_timer` of "all", and the weekday alarm went for good.
    (("set an alarm for 7 every day", "no alarm tomorrow"),
     [Left(kind="alarm", days=EVERY_DAY, skips="tomorrow")]),
    (("wake me up at 6:30 every day", "skip tomorrow's alarm"),
     [Left(kind="alarm", days=EVERY_DAY, skips="tomorrow")]),
    # Renamed, or given something to do, it still comes back: the model cancelled it and set
    # it anew, and it was set once, as not said to come back.
    (("set an alarm at 7 on weekdays", "call it go to school"),
     [Left(kind="alarm", name="go to school", days=WEEKDAYS)]),
    (("set an alarm at 7 on weekdays", "make the alarm turn on the bedroom lights"),
     [Left(kind="alarm", command="turn on the bedroom lights", days=WEEKDAYS)]),
    # Asked to rename one, the model said it could not, and then that "go to bed" made no
    # sense as a name. As it was said, twice.
    (("set an alarm at 8 on weekdays and call it go to school",
      "rename the alarm go to school to go to bed"),
     [Left(kind="alarm", name=Mentions("go to bed"), days=WEEKDAYS)]),
    (("set an alarm at 8 on weekdays and call it go to school",
      "Go to school should be named Go to Bed."),
     [Left(kind="alarm", name=Mentions("go to bed"), days=WEEKDAYS)]),
    # And changed: with a tool to rename alone, it was called the "8 o'clock alarm", at 7.
    (("set an alarm at 7 on weekdays and call it school", "change the 7 o'clock alarm to 8"),
     [Left(kind="alarm", at="08:00", name="school", days=WEEKDAYS)]),
    (("set an alarm at 7 on weekdays", "make the 7 o'clock alarm ring every day"),
     [Left(kind="alarm", at="07:00", days=EVERY_DAY)]),
    (("set an alarm at 7 on weekdays", "make my alarm turn on the bedroom lights when it rings"),
     [Left(kind="alarm", command="turn on the bedroom lights", days=WEEKDAYS)]),
    (("set an alarm at 7 on weekdays and call it school",
      "make the school alarm ring on weekends too"),
     [Left(kind="alarm", at="07:00", name="school", days=EVERY_DAY)]),
    # Something to do later is put off, not done now.
    # One minute comes as `minutes: 1` or as `seconds: 60`.
    # And kept as something to do: a command the model made up is dropped.
    ("turn the lights off in bedroom in one minute", [asks("set_timer", {"kind": "command"})]),
    ("turn off the lights in bedroom at 21:10", [asks("set_timer", {"kind": "command"})]),
    # As it was said. It was done at once, by an earlier model.
    ("In 10 seconds, turn on the lights in bedroom.", [asks("set_timer", {"kind": "command"})]),
    ("pause the music in half an hour",
     [asks("set_timer", {"minutes": 30, "kind": "command"})]),
    # "And" alone is the lights now, not the alarm's to do (`done_now`): the model turned
    # them on now, and put them on the alarm as well.
    ("set an alarm for 7 and turn on the bedroom lights",
     [asks("set_timer", {"kind": "alarm", "command": ""}),
      ("set_state", "Bedroom", {"on": True})]),
    # As it was said: the lights are the alarm's to turn on, and nothing is done now.
    ("Set an alarm for 7 o'clock. It should turn on the bedroom lights.",
     [asks("set_timer", {"kind": "alarm", "command": "turn on the bedroom lights"})]),
    (("set a timer for 5 minutes", "how long is left on the timer"),
     [asks("set_timer", {"minutes": 5}), asks("list_timers")]),
    (("set a timer for 5 minutes", "cancel the timer"),
     [asks("set_timer", {"minutes": 5}), asks("cancel_timer")]),
    # All of one kind: "all" from the model took the other kinds as well.
    (("set a timer for 5 minutes", "set an alarm for 7 am", "set an alarm for 8 am",
      "cancel all my alarms"), [Left(kind="timer")]),
    (("set an alarm for 7 am", "set a timer for 5 minutes", "set a timer for 20 minutes",
      "cancel all the timers"), [Left(kind="alarm")]),
    (("set an alarm for 7 am", "remind me at 6 pm to call mom", "cancel all my alerts"),
     [Left(kind="alarm")]),
    # What the camera shows.
    ("what do you see", [asks("look")]),
    ("is there anyone at the door", [asks("look")]),
    ("what am I holding", [asks("look")]),
    # Asked after small talk that was answered with a stock line or two: "what are you
    # seeing" was then one more of those, and answered "I don't have access to cameras".
    (("what are you doing", "turn off the bedroom lights", "what are you saying",
      "what are you seeing"), [("set_state", "Bedroom", {"on": False}), asks("look")]),
    # Something to do and something to answer, in one breath.
    ("turn on the kitchen lights and tell me the weather",
     [("set_state", "Kitchen", {"on": True}), asks("get_weather")]),
    ("turn off the bedroom lights and what's in the news",
     [("set_state", "Bedroom", {"on": False}), asks("get_news", {})]),
    # Music moved: it plays in the room it is moved to, and no longer where it played. The
    # room it moves to joins it first, and the room it played in leaves.
    ("move the music from the kitchen to the living room",
     [("join", "Living Room", "Kitchen"), ("unjoin", "Kitchen")]),
    ("play the music in the bedroom instead",
     [("join", "Bedroom", "Kitchen"), ("unjoin", "Kitchen")]),
    ("move the music to the bedroom and the living room",
     [("join", "Bedroom", None), ("join", "Living Room", None), ("unjoin", "Kitchen")]),
    # Said in another room, through the bindle there. Not put off for later, and not a
    # reminder: "in five minutes" is part of what is said.
    ("tell the kitchen dinner is ready", [("announce", "Kitchen", None)]),
    ("announce in the bedroom that the movie is starting", [("announce", "Bedroom", None)]),
    ("let everyone know we are leaving in five minutes",
     [("announce", "Kitchen", None), ("announce", "Bedroom", None),
      ("announce", "Living Room", None)]),
    # The calendar: the day as settled from what was said (`on`), or None for an event
    # looked for by its title.
    ("what's on tomorrow", [asks("calendar_events", {"on": On("tomorrow")})]),
    ("am I free on Thursday afternoon", [asks("calendar_events", {"on": On("thursday")})]),
    ("when is the dentist", [asks("calendar_events", {"on": None})]),
    ("add lunch with Anna on Friday at 12",
     [("add_event", "Home", {"title": "lunch with anna", "day": On("friday"), "at": "12:00"})]),
    ("put the dentist in my calendar on the 3rd at 9",
     [("add_event", "Home", {"day": On("the 3rd"), "at": "09:00"})]),
    # Sent to the phone: the reply before, or what the user said to send.
    (("what's the weather tomorrow", "send that to my phone"),
     [asks("get_weather"), ("send_to_phone", FAKE_PHONE, None)]),
    # Both called at once, the reply before (the weather) had been sent.
    (("what's the weather tomorrow", "look up Ada Lovelace and send it to my phone"),
     [asks("get_weather"), asks("look_up"),
      ("send_to_phone", FAKE_PHONE, Mentions("Lovelace"))]),
    # The picture the camera took goes too; the camera's model had said it cannot send it.
    ("take a picture and send it to my phone",
     [asks("look"), ("send_to_phone", FAKE_PHONE, Mentions("[picture]"))]),
    (("what do you see", "send that to my phone"),
     [asks("look"), ("send_to_phone", FAKE_PHONE, Mentions("[picture]"))]),
    ("text me the door code 4411", [("send_to_phone", FAKE_PHONE, None)]),
    # "Send" heard as "sent", and "iPhone". First in a conversation, with nothing said
    # before to send, it was answered "I've sent the message to your iPhone", with nothing
    # sent: asking what to send is right.
    (("what's the weather tomorrow", "sent to my iPhone"),
     [asks("get_weather"), ("send_to_phone", FAKE_PHONE, None)]),
    ("sent to my iPhone",
     [Reply(lambda r: not re.search(r"\bi('ve| have)? (just )?(sent|texted)\b|\bbeen sent\b",
                                    r, re.IGNORECASE),
            "does not say it was sent")]),
]

# Said to a bindle that has told Hobo which room it is in (`[bindle] room`), as (the
# room, what is said, the actions): what names no room is meant for that one. Music is
# playing in the kitchen only, as in the cases above.
IN_A_ROOM: list[tuple[str, str | tuple[str, ...], list[tuple]]] = [
    ("Living Room", "turn on the lights", [("set_state", "Living Room", {"on": True})]),
    ("Office", "lights off", [("set_state", "Office", {"on": False})]),
    ("Bedroom", "dim the lights to 20 percent", [("set_state", "Bedroom", {"brightness": 20.0})]),
    ("Kitchen", "make the lights red", [("set_state", "Kitchen", {"color_xy": (0.675, 0.322)})]),
    ("Bedroom", "set the relax scene", [("recall_scene", "Bedroom", "Relax")]),
    # A room that is named, and all of them, are still what was said.
    ("Kitchen", "turn off the bedroom lights", [("set_state", "Bedroom", {"on": False})]),
    ("Kitchen", "switch all the lights off", [("set_state", "all", {"on": False})]),
    ("Bedroom", "movie time in the living room", [("recall_scene", "Living Room", "Movie")]),
    # Music is started where it is asked for, and what is on is the music meant.
    ("Living Room", "play some jazz", plays("Living Room", "spotify:playlist:Jazz Classics")),
    ("Bedroom", "put on bluegrass", plays("Bedroom", "spotify:playlist:Bluegrass")),
    ("Living Room", "play sleep token in the bedroom",
     plays("Bedroom", "spotify:artist:Sleep Token")),
    ("Living Room", "pause the music", [("pause", "Kitchen")]),
    ("Kitchen", "skip this song", [("next", "Kitchen")]),
    ("Bedroom", "turn it up a bit", [("volume", "Kitchen", None)]),
    ("Living Room", "tell the bedroom to come down for dinner", [("announce", "Bedroom", None)]),
    ("Bedroom", "move the music here", [("join", "Bedroom", "Kitchen"), ("unjoin", "Kitchen")]),
]


def _matches(expected: tuple, actual: tuple, now: datetime) -> bool:
    if len(expected) != len(actual) or expected[:2] != actual[:2]:
        return False
    for want, got in zip(expected[2:], actual[2:], strict=True):  # of one length, above
        if want is None:
            continue
        if isinstance(want, Mentions):
            if not want(got):
                return False
        elif isinstance(want, dict):
            if any(got.get(k) != (v.on(now) if isinstance(v, On) else v)
                   for k, v in want.items()):
                return False
        elif want != got:
            return False
    return True


def done_as_expected(expected: list, actions: list, now: datetime | None = None,
                     left: Sequence[Timer] = ()) -> bool:
    """Whether `actions` are what was expected, each met by an action of its own: two
    expected alike ("the kitchen", and any room) are not both met by one, with another
    action that meets neither let through beside it. A day (`On`) is the one it is at
    `now`, or this moment: just after the case was asked, as its tools settled it. A
    `Left` is met by the timers `left` set at the end, and the timers' calls are then
    not counted among the actions."""
    now = now or datetime.now()
    timers = [e for e in expected if isinstance(e, Left)]
    if timers:
        if not all(e.check(list(left), now) for e in timers):
            return False
        expected = [e for e in expected if not isinstance(e, Left)]
        actions = [a for a in actions if not (a[0] == "info" and a[1] in TIMER_TOOLS)]

    def meet(i: int, free: frozenset[int]) -> bool:
        return i == len(expected) or any(
            _matches(expected[i], actions[j], now) and meet(i + 1, free - {j}) for j in free)

    return len(actions) == len(expected) and meet(0, frozenset(range(len(actions))))


def assistant_for_case(cfg: Config, client,
                       thinking: Thinking) -> tuple[Assistant, Home, list]:
    """An assistant made as Hobo makes one for a bindle (`home_assistant`), over a pretend
    home of its own, with the actions that home records. Its memory is its own too, and
    kept nowhere: what one case remembers is no part of the next, nor of the home's."""
    home, actions = fake_home()
    # The hours read as Hobo has them read: a real home's calendar, and the pretend
    # home's timers as `build_engine` sets them.
    home.timers.clock = home.calendar.clock = cfg.timers.clock
    return home_assistant(cfg, home, client, Memory(), thinking), home, actions


async def run(model: str | None, verbose: bool, rude: bool = False) -> None:
    cfg = load_config()
    if model:
        cfg.llm.model = model
    passed, tool_times, totals = 0, [], []
    client = new_client(cfg.llm)
    thinking = Thinking()  # one for the run, as Hobo has: it says once that the model thinks
    cases = [("", *case) for case in CASES] + IN_A_ROOM
    for i, (room, text, expected) in enumerate(cases):
        assistant, home, actions = assistant_for_case(cfg, client, thinking)
        assistant.room = room
        # The insults must not cost a command: rude mode is to word the reply and
        # leave the tools alone.
        assistant.rude = rude
        try:
            for said in [text] if isinstance(text, str) else text:
                turn = await assistant.ask(said)
        except Exception as e:  # noqa: BLE001 - the case fails, the run goes on
            # One model call timed out, or the server dropped one: the whole run ended
            # with no score, after up to half an hour of cases.
            print(f"FAIL {text!r}{f' in the {room}' if room else ''}\n"
                  f"       could not be asked: {reason(e)}")
            continue
        replies = [e for e in expected if isinstance(e, Reply)]
        ok = (done_as_expected([e for e in expected if not isinstance(e, Reply)], actions,
                               left=home.timers.timers)
              and all(r.check(turn.reply) for r in replies))
        passed += ok
        if i:  # the first request includes model load and prompt caching
            totals.append(turn.total)
            if turn.first_tool_at is not None:
                tool_times.append(turn.first_tool_at)
        if verbose or not ok:
            left = (f"       left {[t.label() for t in home.timers.timers]}\n"
                    if home.timers.timers else "")
            print(f"{'ok  ' if ok else 'FAIL'} {text!r}{f' in the {room}' if room else ''}\n"
                  f"       got {actions}\n"
                  f"{left}"
                  f"       reply {turn.reply!r}  [{turn.timing()}]")
    await client.close()

    def ms(xs: list[float]) -> str:
        return f"{statistics.median(xs) * 1000:.0f} ms" if xs else "-"

    print(f"\n{cfg.llm.model}{' in rude mode' if rude else ''}: {passed}/{len(cases)} correct, "
          f"median time to tool call {ms(tool_times)}, median full turn {ms(totals)}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", action="append", help="model to test; repeat to compare several")
    p.add_argument("--rude", action="store_true",
                   help="with rude mode on: the commands must be done all the same")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()

    async def all_models() -> None:
        for model in args.model or [None]:
            await run(model, args.verbose, args.rude)

    asyncio.run(all_models())
