"""Timers, alarms and reminders. They are set by voice, and when one runs out Hobo says
so without having been asked, on the bindle it was set from. One set with a command
("turn off the bedroom lights in ten minutes") has that done when it runs out."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .config import write_private
from .tools.base import Tool, ToolError, asker, match_name, utterance

log = logging.getLogger(__name__)

TIMERS_FILE = "timers.json"
MAX_TIMERS = 20
LONGEST = 7 * 24 * 3600  # seconds ahead; anything further is a slip of the model's
# The longest the ringing waits before it looks at the clock again. The wait is counted
# on a clock that stands still while a Mac sleeps: waited out in one, a timer that ran
# out meanwhile rang only as long after waking as the machine had slept.
LOOK_EVERY_S = 1.0

# Set while the command of a timer that ran out is carried out (`Engine._do`). Nothing
# can be set for later then: "start a timer for three seconds", kept as the command of
# a three second timer, set itself again every three seconds until Hobo was stopped,
# and from `timers.json` after that.
doing: ContextVar[bool] = ContextVar("doing", default=False)

# A command that is the timer itself and nothing to do when it runs out: "wake me up",
# "remind me to ...", "start a timer for three seconds".
_ITSELF = re.compile(r"(wake|remind|alarm|timer|countdown)"
                     r"|(set|start|make|begin|create|run|put on|give me)\b.*"
                     r"\b(timer|alarm|reminder|countdown)", re.IGNORECASE)

# Added to the result when the model gave a command the user did not (see `set_timer`).
NOTHING_TO_DO = (". The user asked for nothing to be done when it runs out, and nothing "
                 "will be: say only that it is set")

@dataclass(eq=False)  # two timers set alike are still two timers
class Timer:
    due: float  # seconds since the epoch, not from now: a timer outlasts a restart of Hobo
    bindle: str = ""  # the bindle it was set from, which says when it runs out
    name: str = ""  # "pasta"
    reminder: str = ""  # "call mom"
    length: int = 0  # seconds, if it was set by its length; 0 if for a time of day
    # "turn off the bedroom lights": done when it runs out, as if it were said then.
    command: str = ""

    def label(self) -> str:
        """What it is called: in a list of them, and to find the one to cancel."""
        if self.command:
            return f"'{self.command}'"
        if self.reminder:
            return f"reminder: {self.reminder}"
        if self.name:
            return f"{self.name} timer"
        return f"{_length(self.length)} timer" if self.length else "alarm"

    def announcement(self) -> str:
        """What is said when it runs out."""
        if self.reminder:
            return f"Reminder: {self.reminder}."
        if self.name or self.length:
            return f"Your {self.label()} is done."
        return "This is your alarm."


def _parts(seconds: int) -> list[tuple[int, str]]:
    hours, rest = divmod(max(0, seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    return [(n, unit) for n, unit in ((hours, "hour"), (minutes, "minute"), (seconds, "second"))
            if n]


def _length(seconds: int) -> str:
    """As it is said before "timer": "10 minute", "1 hour 30 minute"."""
    return " ".join(f"{n} {unit}" for n, unit in _parts(seconds))


def _left(seconds: float) -> str:
    """Time that remains, in words. Without the seconds once it is hours."""
    seconds = round(seconds)
    if seconds >= 3600:
        seconds -= seconds % 60
    parts = _parts(seconds)
    return " ".join(f"{n} {unit}{'' if n == 1 else 's'}" for n, unit in parts) or "no time"


def _tidy(value) -> str:
    """A name or a command as the model gave it, which may be null, a number, or have
    line breaks and runs of spaces in it."""
    return " ".join(str(value or "").split())


def _number(value) -> float:
    """A model writes a number as 10, "10" or null, as it pleases."""
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        raise ToolError(f"Not a number: {value!r}") from None


_CLOCK = re.compile(r"(\d{1,2})(?:\s*[:.]?\s*(\d{2}))?(?::\d{2})?\s*(a|p)?\.?\s*(?:m\.?)?",
                    re.IGNORECASE)
# In what the user said: "7 pm" as Whisper writes it ("7 p.m.", "7PM"), or the part of the day.
_HALF = re.compile(r"\b(\d{1,2})(?:[:.]\d{2})?\s*(a|p)\.?\s?m\b", re.IGNORECASE)
_AT = re.compile(r"\bat\s+(\d{1,2})(?:\s*[:.]?\s*(\d{2}))?\b", re.IGNORECASE)  # "at 2110"
_MORNING = re.compile(r"^morning$")
_EVENING = re.compile(r"^(afternoon|evening|tonight|night)$")
# Not "tomorrow's meeting": that is what to be reminded of, not when.
_TOMORROW = re.compile(r"^tomorrow$")
_TODAY = re.compile(r"^(today|tonight)$")
# "Good night, wake me at 7" is said at night, and means the morning.
_GREETING = re.compile(r"\bgood (morning|afternoon|evening|night)\b", re.IGNORECASE)
# How many words from the hour a word about it may be: "at 7 tomorrow morning",
# "tomorrow at 7", "7 in the evening". What was said before a question the assistant
# asked is in `said` too ("what's the weather tonight? ... wake me at 7"), and is not.
_NEAR = 4
# Before this hour "tomorrow" is the day about to begin: at one at night, "wake me at 7
# tomorrow" is in six hours, not thirty.
_SMALL_HOURS = 5


def _near(word: re.Pattern, said: str, hour: int) -> bool:
    """Whether a word matching `word` was said about the hour: near where it was said,
    or anywhere when the hour was not said in figures (Whisper writes it so, mostly)."""
    words = [w.strip(".,!?;:'\"").lower() for w in _GREETING.sub(" ", said).split()]
    hours = [i for i, w in enumerate(words)
             if (m := re.match(r"(\d{1,2})(?:[:.]?\d{2})?(?:[ap]\.?m\.?)?$", w))
             and int(m[1]) % 12 == hour % 12]
    found = [i for i, w in enumerate(words) if word.match(w)]
    if not hours:
        return bool(found)
    return any(abs(i - j) <= _NEAR for i in found for j in hours)


def clock_time(at: str, now: datetime, said: str = "") -> datetime:
    """The next time the clock shows `at`, which is the time of day as the model passed it
    on: "19:00", "7:30 pm", "7". `said` is what the user said.

    "At 7" is seven in the morning or in the evening. The model cannot tell which, and
    does not know what time it is now, so it is settled here: by "pm" or "in the morning"
    in what was said, and failing that it is whichever of the two comes first."""
    found = _CLOCK.fullmatch(re.sub(r"o'?clock", "", at, flags=re.IGNORECASE).strip())
    hour, minute = (int(found[1]), int(found[2] or 0)) if found else (99, 0)
    if hour > 23 or minute > 59:
        raise ToolError(f"'{at}' is not a time of day. Give it as hours and minutes, like 19:00.")
    half = (found[3] or "").lower()
    if not half:
        # "7 pm" said of this hour, not of another one in the same breath.
        half = next((m[2].lower() for m in _HALF.finditer(said)
                     if int(m[1]) % 12 == hour % 12), "")
    if not half:
        half = ("a" if _near(_MORNING, said, hour)
                else "p" if _near(_EVENING, said, hour) else "")
    if hour > 12 or hour == 0:
        hours = [hour]  # only one reading: 19:00, 00:30
    elif half:
        hours = [hour % 12 + (12 if half == "p" else 0)]
    else:
        hours = [hour, (hour + 12) % 24]
    day = now.date()
    tomorrow = _near(_TOMORROW, said, hour) and not _near(_TODAY, said, hour)
    if tomorrow and now.hour >= _SMALL_HOURS:
        day += timedelta(days=1)
    times = [datetime(day.year, day.month, day.day, h, minute) for h in hours]
    return min(t if t > now else t + timedelta(days=1) for t in times)


class Timers:
    """Shared by all bindles. Without a path nothing is written to disk."""

    def __init__(self, path: Path | None = None,
                 now: Callable[[], datetime] = datetime.now) -> None:
        self.path, self.now = path, now
        self.timers: list[Timer] = []
        # Says that a timer has run out, on its bindle, or does what it was set to do.
        # False: it could not be said yet, as no bindle is connected. Set by whoever
        # has the bindles (`Engine`).
        self.ring: Callable[[Timer], Awaitable[bool]] | None = None
        self._changed = asyncio.Event()
        self._load()

    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            self.timers = [Timer(**t) for t in json.loads(self.path.read_text(encoding="utf-8"))]
        except (OSError, ValueError, TypeError) as e:
            # Not worth stopping Hobo for, nor keeping: the timers in it are mostly over.
            log.warning("%s cannot be read (%s); starting without timers", self.path, e)

    def _save(self) -> None:
        self._changed.set()
        if not self.path:
            return
        try:
            write_private(self.path, json.dumps([asdict(t) for t in self.timers], indent=1))
        except OSError:
            # The timers still ring, as they are held here: only a restart loses what
            # changed. Raised, it ended the loop that rings them, and nothing rang again.
            log.exception("the timers cannot be kept in %s", self.path)

    def has(self, timer: Timer) -> bool:
        """False once it has been cancelled."""
        return any(t is timer for t in self.timers)

    def retry(self) -> None:
        """Try again to ring those that have run out: a bindle has connected."""
        self._changed.set()

    async def run(self) -> None:
        """Ring each timer when it runs out, for as long as Hobo runs.

        Each is rung by a task of its own. Saying one waits until its bindle is free and
        has played it out, and one bindle in a long conversation held up every other
        bindle's alarms, and the timers set to do something, which need no bindle."""
        ringing: dict[Timer, asyncio.Task] = {}  # those being rung
        try:
            while True:
                self._changed.clear()
                now = self.now().timestamp()
                for timer in [t for t in self.timers if t.due <= now]:
                    if timer not in ringing:
                        ringing[timer] = task = asyncio.create_task(self._ring(timer))
                        task.add_done_callback(lambda _, t=timer: ringing.pop(t, None))
                now = self.now().timestamp()
                ahead = [t.due - now for t in self.timers if t.due > now]
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._changed.wait(),
                                           min(*ahead, LOOK_EVERY_S) if ahead else None)
        finally:
            for task in ringing.values():
                task.cancel()

    async def _ring(self, timer: Timer) -> None:
        # One that cannot be rung stays, and is tried again at the next change: a timer
        # is not lost to a bindle that was away when it ran out.
        if self.has(timer) and await self._rang(timer) and self.has(timer):
            self.timers.remove(timer)
            self._save()

    async def _rang(self, timer: Timer) -> bool:
        if self.ring is None:
            return False
        try:
            return await self.ring(timer)
        except Exception:  # the other timers still have to ring
            log.exception("could not ring the %s", timer.label())
            return False

    async def set_timer(self, hours=0, minutes=0, seconds=0, at: str | None = "",
                        name: str | None = "", reminder: str | None = "",
                        command: str | None = "") -> str:
        if doing.get():
            raise ToolError("This is to be done now and cannot be set for later.", final=True)
        length = _number(hours) * 3600 + _number(minutes) * 60 + _number(seconds)
        at = str(at or "").strip()
        now = self.now()
        # "At 2110" comes from the model as 21 hours and 10 minutes, as often as not.
        if not at and (clock := _AT.search(utterance.get())) and length == (
                int(clock[1]) * 3600 + int(clock[2] or 0) * 60):
            at, length = clock[0].split(None, 1)[1], 0
        if at and length > 0:
            raise ToolError("Give either how long or a time of day, not both.")
        if at:
            due = clock_time(at, now, utterance.get())
        elif 0 < length <= LONGEST:
            # From this moment, not from the time on the clock: ten minutes after 02:55 on
            # the night the clocks go back are not at 03:05 by the clock, which comes an
            # hour later.
            due = datetime.fromtimestamp(now.timestamp() + length)
        else:
            raise ToolError("Ask the user how long, or for what time." if length <= 0
                            else "A timer can be at most a week long.")
        if len(self.timers) >= MAX_TIMERS:
            raise ToolError("Too many timers are set. Ask the user which to cancel first.",
                            final=True)
        command = _tidy(command).rstrip(".")
        # A model fills in what it was not asked: a command with no word of what the
        # user said in it ("wake me at 7" with the example's lights to turn off) is not
        # theirs. Nor is waking, reminding or setting a timer something to do: that is
        # the timer itself.
        said = set(re.findall(r"[a-z]{4,}", utterance.get().lower()))
        dropped = ""
        if command and (said and not said & set(re.findall(r"[a-z]{4,}", command.lower()))
                        or _ITSELF.match(command)):
            # The model is told, or its reply promises what it put in the call ("I'll
            # turn off the bedroom lights when it goes off"), and with that in the
            # conversation it gave every later timer the same command and promise.
            command, dropped = "", NOTHING_TO_DO
        timer = Timer(due.timestamp(), asker.get(), _tidy(name), _tidy(reminder).rstrip("."),
                      0 if at else max(1, round(length)), command)
        self.timers.append(timer)
        self._save()
        if not at:
            return (f"OK: will {timer.command} in {_left(timer.length)}" if timer.command
                    else f"OK: {timer.label()} set{dropped}")
        # Said back, since which seven o'clock it is was decided here.
        day = "today" if due.date() == now.date() else "tomorrow"
        if timer.command:
            return f"OK: will {timer.command} at {due:%H:%M} {day}"
        return f"OK: {timer.label()} set for {due:%H:%M} {day}{dropped}"

    def _describe(self, timer: Timer) -> str:
        if timer.length:
            left = timer.due - self.now().timestamp()
            return f"{timer.label()}, {_left(left)} left" if left > 0 else f"{timer.label()}, done"
        return f"{timer.label()}, at {datetime.fromtimestamp(timer.due):%H:%M}"

    async def list_timers(self) -> str:
        if not self.timers:
            return "No timers are set."
        return "; ".join(self._describe(t) for t in sorted(self.timers, key=lambda t: t.due))

    async def cancel_timer(self, name: str | None = "") -> str:
        if not self.timers:
            raise ToolError("No timers are set.")
        name = _tidy(name)
        everything = name.lower() in ("all", "all timers", "everything")
        if everything or (not name and len(self.timers) == 1):
            found = list(self.timers)
        else:
            one = match_name(name, self.timers, Timer.label) if name else None
            if one is None:
                known = "; ".join(self._describe(t) for t in self.timers)
                raise ToolError(f"Ask the user which one to cancel. Set: {known}")
            found = [one]
        self.timers = [t for t in self.timers if not any(t is f for f in found)]
        self._save()
        return "OK: cancelled " + ", ".join(t.label() for t in found)

    def tools(self) -> list[Tool]:
        number = {"type": "number"}
        return [
            Tool(
                "set_timer",
                "Set a timer, alarm or reminder. Also for anything to be done later and "
                "not now ('lights off in 10 seconds', 'play music at 9'): give `command`. "
                "Give how long, or `at` for a time of day.",
                {
                    "type": "object",
                    "properties": {
                        "hours": number, "minutes": number, "seconds": number,
                        "at": {"type": "string",
                               "description": "The time of day as the user said it: "
                                              "'19:00', '7:30 pm', '7'"},
                        "name": {"type": "string",
                                 "description": "What the timer is for, if said: 'pasta'"},
                        "reminder": {"type": "string",
                                     "description": "For 'remind me to ...': what to remind "
                                                    "the user of, e.g. 'call mom'"},
                        "command": {"type": "string",
                                    "description": "What to do then, in the user's words "
                                                   "without the time: 'turn off the bedroom "
                                                   "lights'"},
                    },
                },
                self.set_timer,
            ),
            Tool("list_timers", "The timers, alarms and reminders that are set, and the time "
                 "left on each.", {"type": "object", "properties": {}}, self.list_timers),
            Tool(
                "cancel_timer",
                "Cancel a timer, alarm or reminder.",
                {
                    "type": "object",
                    "properties": {"name": {"type": "string",
                                            "description": "Which one, as listed; 'all' for "
                                                           "all of them. Leave out if only "
                                                           "one is set."}},
                },
                self.cancel_timer,
            ),
        ]
