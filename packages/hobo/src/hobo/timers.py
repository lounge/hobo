"""Timers, alarms and reminders. They are set by voice, and when one runs out Hobo says
so without having been asked, on the bindle it was set from. One set with a command
("turn off the bedroom lights in ten minutes") has that done when it runs out. Each is a
`Timer` of a `kind`, and one set for a time of day can come back on days of the week."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .config import set_aside, write_private
from .tools.base import DAYS, Tool, ToolError, asker, match_name, utterance

log = logging.getLogger(__name__)

TIMERS_FILE = "timers.json"
MAX_TIMERS = 20
LONGEST = 7 * 24 * 3600  # seconds ahead; anything further is a slip of the model's
# The longest the ringing waits before it looks at the clock again. The wait is counted
# on a clock that stands still while a Mac sleeps: waited out in one, a timer that ran
# out meanwhile rang only as long after waking as the machine had slept.
LOOK_EVERY_S = 1.0
# A repeating one found this much past its time is not rung but set for its next day:
# Friday's 6:30 alarm is no use when Hobo starts again on Monday at ten. Nor is what one
# that rings once was set to do done so late: "play some jazz at nine" is not for three.
MISSED_S = 3600
# One that could not be rung (no bindle heard it) is tried again when a bindle connects,
# or after this long: not every time the clock is looked at, which did what an alarm was
# set to do once a second.
RETRY_S = 60.0
KINDS = ("timer", "alarm", "reminder", "command")

# Set while the command of a timer that ran out is carried out (`Engine._do`). Nothing
# can be set for later then: "start a timer for three seconds", kept as the command of
# a three second timer, set itself again every three seconds until Hobo was stopped,
# and from `timers.json` after that.
doing: ContextVar[bool] = ContextVar("doing", default=False)

# A command that is the timer itself and nothing to do when it runs out: "wake me up",
# "remind me to ...", "start a timer for three seconds", "turn on the alarm". The last
# was kept, and the alarm it was given to was a command for the model at eight, and no
# alarm at all.
_ITSELF = re.compile(r"^\W*(wake|remind)|\b(alarms?|timers?|reminders?|countdowns?)\b",
                     re.IGNORECASE)

# Added to the result when the model gave a command the user did not (see `set_timer`).
NOTHING_TO_DO = (". The user asked for nothing to be done when it runs out, and nothing "
                 "will be: say only that it is set")
# And when it made one come back that the user did not ask to.
NOT_AGAIN = ". The user did not ask for it to come back, and it will not: it is set once"

WEEKDAYS, WEEKENDS, EVERY_DAY = [0, 1, 2, 3, 4], [5, 6], list(range(7))
# In what the user said: that it is to come back. Without one of these a `repeat` from
# the model is dropped, or an alarm it filled that in for would never end.
_AGAIN = re.compile(r"\b(every|each|daily|weekly|everyday|always|recurring|repeating|repeats?"
                    r"|week ?days|week ?ends|work ?days"
                    r"|(mon|tues|wednes|thurs|fri|satur|sun)days)\b", re.IGNORECASE)
# The ways of saying in what was said that something comes back, and on which days.
_REPEATS = re.compile(r"\b(?:every|each)\s+(?:day|week ?days?|week ?ends?|work ?days?|"
                      r"(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b|\b(?:daily|recurring|"
                      r"repeating|week ?days|week ?ends|work ?days|"
                      r"(?:mon|tues|wednes|thurs|fri|satur|sun)days)\b", re.IGNORECASE)
# Once a week, on a day the model did not say in `repeat`.
_WEEKLY = re.compile(r"weekly|(every|each|once a) week", re.IGNORECASE)
# What the user calls an alarm, which the model may pass on as its name ("alarm", "daily
# alarm") or as nothing at all. Its name is then what is left: "wake-up".
_ALARM = re.compile(r"\balarm\b|\bwake (me|us|him|her|them)\b|\bwake ?up\b", re.IGNORECASE)
_TIMER = re.compile(r"\b(timer|countdown)\b", re.IGNORECASE)
_ALARMS = re.compile(r"\balarms?\b", re.IGNORECASE)  # taken out of its name: "wake up" is kept
# Days, as a model makes an alarm's name of them: "set an alarm at 8 every weekend" came
# named "weekend alarm", and "cancel the alarm alarm" then found two. Not `_AGAIN`, which
# says whether it comes back: "an alarm on Monday" does not.
_DAY_WORDS = re.compile(r"\b(week ?ends?|week ?days?|work ?days?"
                        r"|(mon|tues|wednes|thurs|fri|satur|sun)days?)\b", re.IGNORECASE)
# What is said to cancel one, around what says which: "cancel the 8 o'clock alarm".
_CANCELLING = re.compile(r"\b(cancel|delete|remove|clear|stop|please)\b", re.IGNORECASE)
# The name the user gives it: "call it the wake up alarm", "a timer named pasta". Not
# "remind me to call mom".
_CALLED = re.compile(r"\b(?:call(?:ed)? it|name(?:d)? it|called|named)\s+(?:a |an |the |my )?"
                     r"['\"“]?([\w' -]+?)['\"”]?\s*(?:[.,;!?]|\band\b|$)", re.IGNORECASE)


@dataclass(eq=False)  # two timers set alike are still two timers
class Timer:
    due: float  # seconds since the epoch, not from now: a timer outlasts a restart of Hobo
    bindle: str = ""  # the bindle it was set from, which says when it runs out
    name: str = ""  # "pasta"
    reminder: str = ""  # "call mom"
    length: int = 0  # seconds, if it was set by its length; 0 if for a time of day
    # "turn off the bedroom lights": done when it runs out, as if it were said then.
    command: str = ""
    # The days of the week it comes back on, Monday 0; none if it rings once.
    days: list[int] = field(default_factory=list)
    # "timer", "alarm", "reminder" or "command": what it is called, how it rings and how
    # the dashboard shows it. Decided as it is set, by what the user said too
    # (`set_timer`); one kept from before there were kinds is given one here.
    kind: str = ""
    # The `due` its command was last done for, and what of it could not be done then. An
    # alarm nobody heard is rung again when a bindle is there, and does not do it twice.
    done_for: float | None = None
    failed: str = ""

    def __post_init__(self) -> None:
        if not self.kind:
            self.kind = ("command" if self.command else "reminder" if self.reminder
                         else "timer" if self.name or self.length else "alarm")

    def title(self) -> str:
        """What it is, without when it comes back: "pasta timer", "alarm"."""
        if self.kind == "command":
            return f"'{self.command}'"
        if self.kind == "reminder":
            return f"reminder: {self.reminder}"
        if self.kind == "alarm":
            return f"{self.name} alarm" if self.name else "alarm"
        if self.name:
            return f"{self.name} timer"
        return f"{_length(self.length)} timer" if self.length else "timer"

    def again(self) -> str:
        """When it comes back, in words: "every day", "on weekdays"; "" if it does not."""
        return _days_said(self.days)

    def label(self) -> str:
        """What it is called: in a list of them, and to find the one to cancel. When it
        comes back is part of it: two alarms are told apart by that."""
        return f"{self.title()} {self.again()}" if self.days else self.title()

    @property
    def sound(self) -> str:
        """How it is rung, by `Session.announce`. An alarm rings until it is stopped, as
        one by the bed does; a timer too, unless `[timers] ring_times` gives it a number
        of rings, as one on a stove has; a reminder only chimes, as one on a phone does."""
        return {"alarm": "alarm", "timer": "ring"}.get(self.kind, "chime")

    def announcement(self) -> str:
        """What is said when it runs out."""
        if self.kind == "reminder":
            return f"Reminder: {self.reminder}."
        if self.kind == "alarm":
            return f"This is your {self.title()}."
        return f"Your {self.title()} is done."


def _read(entry) -> Timer:
    """A timer as `timers.json` keeps it. Raises TypeError or ValueError for one that is
    not: one with a `due` of null loaded, and stopped the ringing of every timer at the
    first look at the clock."""
    if not isinstance(entry, dict):
        raise TypeError(f"not a timer: {entry!r}")
    timer = Timer(**entry)
    numbers = (timer.due, timer.length, 0.0 if timer.done_for is None else timer.done_for)
    if not all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
               for n in numbers):
        raise TypeError(f"not a time: {entry!r}")
    if not all(isinstance(text, str) for text in (timer.bindle, timer.name, timer.reminder,
                                                  timer.command, timer.kind, timer.failed)):
        raise TypeError(f"not words: {entry!r}")
    if not isinstance(timer.days, list) or not all(
            isinstance(d, int) and not isinstance(d, bool) and 0 <= d < 7 for d in timer.days):
        raise TypeError(f"not days of the week: {entry!r}")
    if timer.kind not in KINDS:
        raise ValueError(f"no such kind: {entry!r}")
    return timer


def _days(repeat) -> list[int]:
    """The days `repeat` names, as the model passed it on: "daily", "weekdays",
    "weekends", "monday, thursday", or nothing for once."""
    said = _tidy(repeat).lower()
    if said in ("", "no", "none", "once", "never", "false", "null"):
        return []
    if said in ("yes", "true") or re.search(
            r"\b(daily|every ?day|each day|all days|always|recurring|repeating)\b", said):
        return EVERY_DAY
    days = set()
    if re.search(r"\b(week ?days?|work ?days?)\b|monday to friday|mon-fri", said):
        days |= set(WEEKDAYS)
    if re.search(r"\bweek ?ends?\b", said):
        days |= set(WEEKENDS)
    days |= set(_day_names(said))
    if not days:
        raise ToolError(f"'{repeat}' is not days of the week. Give `repeat` as 'daily', "
                        "'weekdays', 'weekends' or the days, such as 'monday, thursday'.")
    return sorted(days)


def _repeats(said: str) -> list[int]:
    """The days the user said something comes back on: "every day", "every weekday",
    "on Mondays and Thursdays", "make it recurring". [] if they said none."""
    found = " ".join(m[0] for m in _REPEATS.finditer(said))
    if not found:
        return []
    days = _days(re.sub(r"\b(every|each|daily|recurring|repeating|day)\b", " ", found)
                 ) if _day_names(found, whole=True) or re.search(
        r"week ?(day|end)|work ?day", found, re.IGNORECASE) else []
    return days or EVERY_DAY


def _day_names(text, whole: bool = False) -> list[int]:
    """The days named in `text`: plural or cut short as the model passes them on
    ("mondays", "tues", "sat"; not "monthly"), or only `whole`, for what the user said,
    where "sat" and "sun" are something else."""
    days = set()
    for word in re.findall(r"[a-z]+", str(text or "").lower()):
        days |= {n for n, day in enumerate(DAYS)
                 if word in (day, f"{day}s")
                 or not whole and len(word) >= 3 and day.startswith(word)}
    return sorted(days)


def _alarm_hours(said: str) -> set[int] | None:
    """The hours of the clock (0 to 11) the user set an alarm for: the hour said nearest
    each "alarm" or "wake me". None if they said no hour. "Turn off the lights at 11 and
    set an alarm for 7" is {7}: the alarm is not the lights."""
    hours = [(m.start(2), m.end(), (int(m[2]) if m[2].isdigit() else _NUMBERS[m[2].lower()]))
             for m in _HOUR.finditer(said)]
    if not hours:
        return None
    return {min(hours, key=lambda h: min(abs(h[0] - word.end()), abs(word.start() - h[1])))[2]
            % 12 for word in _ALARM.finditer(said)}


def _made_up(command: str, said: str) -> bool:
    """Whether the model made `command` up: under half of its words (of four letters or
    more) were said. "Wake me at 7" came with the example's lights to turn off, and one
    word in common was not enough: "start the bedroom lights", from an earlier turn,
    came with "start a recurring alarm ... and call it wake up", and was kept for its
    "start". Half lets the user's words be put otherwise ("switch the lights on")."""
    def words(text: str) -> set[str]:
        return {w.rstrip("s") for w in re.findall(r"[a-z]{4,}", text.lower())}

    wanted, heard = words(command), words(said)
    return bool(heard) and 2 * len(wanted & heard) < len(wanted)


def _reminded_of(command: str, said: str) -> bool:
    """Whether `command` is what the user asked to be reminded of: every word of it said
    after "remind". The model passes "remind me at 6 to call mom" on as a command, which
    an assistant would then try to do at six."""
    after = re.search(r"\bremind\b(.*)", said, re.IGNORECASE | re.DOTALL)
    words = set(re.findall(r"[a-z']+", command.lower()))
    return bool(after and words) and words <= set(re.findall(r"[a-z']+", after[1].lower()))


def _clock_said(said: str, length: float, at_only: bool) -> str:
    """The time of day the user said that `length` is, as the model passes one on as how
    long: "at 2110" as 21 hours and 10 minutes, "at seven" or "7 p.m." as 19 hours. "" if
    it is none of them. With `at_only`, only an hour said as a time of day ("at 7", "7
    pm", "8 o'clock", "7:30"): "set two timers for 2 hours" is not two o'clock."""
    if not 3600 <= length < 24 * 3600 or length % 60:
        return ""
    hour, minute = int(length // 3600), int(length % 3600 // 60)
    for found in _HOUR.finditer(said):
        said_hour = int(found[2]) if found[2].isdigit() else _NUMBERS[found[2].lower()]
        timely = found[1] or found[3] or found[5]
        # Its hour as said, not the model's: which seven it is, is settled from what was
        # said ("in the evening", "pm") by `clock_time`, and the model guesses.
        if (timely or not at_only) and said_hour % 12 == hour % 12 and int(
                found[4] or 0) == minute:
            return f"{said_hour}:{minute:02d}"
    return ""


def _days_said(days: list[int]) -> str:
    days = sorted(set(days))
    if not days:
        return ""
    if days == EVERY_DAY:
        return "every day"
    if days == WEEKDAYS:
        return "on weekdays"
    if days == WEEKENDS:
        return "on weekends"
    names = [DAYS[d].capitalize() + "s" for d in days]
    return "on " + (" and ".join(names) if len(names) < 3
                    else ", ".join(names[:-1]) + " and " + names[-1])


def _day(when: datetime, now: datetime) -> str:
    """Which day `when` is, said from `now`: "today", "tomorrow", "on Monday"."""
    ahead = (when.date() - now.date()).days
    return "today" if ahead == 0 else "tomorrow" if ahead == 1 else f"on {when:%A}"


def _clock(timer: Timer) -> str:
    """The time of day it is set for: "07:00"."""
    return f"{datetime.fromtimestamp(timer.due):%H:%M}"


def _date(timer: Timer):
    """The day it is due on."""
    return datetime.fromtimestamp(timer.due).date()


def _on_days(when: datetime, days: list[int], now: datetime) -> datetime:
    """The first of the same time of day by the clock, from `when` on, that is after `now`
    and on one of `days`. By the clock: 07:00 is still 07:00 when the clocks change."""
    while when <= now or (days and when.weekday() not in days):
        when += timedelta(days=1)
    return when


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
# An hour in what the user said, as Whisper writes it: "at 2110", "7:30", "at seven", and
# on a 24-hour clock "at nineteen".
_NUMBERS = {word: n for n, word in enumerate(
    ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
     "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
     "nineteen", "twenty"], 1)} | {
    f"twenty{between}{word}": 20 + n for n, word in enumerate(("one", "two", "three"), 1)
    for between in ("-", " ")}
# The longest first: "twenty-one" is not "twenty", nor "seventeen" "seven".
_HOUR = re.compile(r"\b(at\s+)?(\d{1,2}|" + "|".join(sorted(_NUMBERS, key=len, reverse=True))
                   + r")(?:\s*([:.]?)\s*(\d{2}))?\b"
                   r"(\s*(?:[ap]\.?\s?m\b|o'?clock\b))?"  # said as a time of day
                   r"(?!\s*(hours?|minutes?|mins?|seconds?|secs?)\b)",  # how long, not when
                   re.IGNORECASE)
# Words the model puts in `at` that say which day or part of it, and not the time.
# And the days it comes back on, which are read from `repeat` or what was said: "at":
# "weekends", with "hours": 8, was refused as how long and when at once.
_WHEN = {"on", "at", "every", "each", "next", "this", "in", "the", "today", "tonight",
         "tomorrow", "morning", "afternoon", "evening", "night", "day", "days", "daily",
         "weekday", "weekdays", "weekend", "weekends", "workday", "workdays"}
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


def _bare_clock(at: str) -> str:
    """`at` as `_CLOCK` reads it: "8 o'clock" is "8"."""
    return re.sub(r"o'?clock", "", at, flags=re.IGNORECASE).strip()


def _hour_said(said: str, hour: int, minute: int) -> int:
    """The hour the user said that the model passed on as `hour`, as they said it: "at 7"
    is 7, when the model made it 19. `hour` if they said none."""
    for found in _HOUR.finditer(said):
        said_hour = int(found[2]) if found[2].isdigit() else _NUMBERS[found[2].lower()]
        if said_hour <= 23 and said_hour % 12 == hour % 12 and int(found[4] or 0) == minute:
            return said_hour
    return hour


def clock_time(at: str, now: datetime, said: str = "", days: list[int] | None = None,
               morning: bool = False, clock: int = 24) -> datetime:
    """The next time the clock shows `at`, which is the time of day as the model passed it
    on: "19:00", "7:30 pm", "7", on one of `days` if they are given. `said` is what the
    user said.

    "At 7" is seven in the morning or in the evening. The model cannot tell which, and
    does not know what time it is now, so it is settled here: by "pm" or "in the morning"
    in what was said. Failing that, on a 24-hour `clock`, by the hour as it was said: 7 is
    07:00 and 19 is 19:00, whichever the model made of it. On a 12-hour one it is
    whichever of the two comes first; or with `morning`, the morning: for an alarm that
    comes back, which comes first today says nothing of the days after."""
    found = _CLOCK.fullmatch(_bare_clock(at))
    hour, minute = (int(found[1]), int(found[2] or 0)) if found else (99, 0)
    if hour > 23 or minute > 59:
        raise ToolError(f"'{at}' is not a time of day. Give it as hours and minutes, like 19:00.")
    half = (found[3] or "").lower()
    if not half:
        # "7 pm" said of this hour, not of another one in the same breath.
        half = next((m[2].lower() for m in _HALF.finditer(said)
                     if int(m[1]) % 12 == hour % 12), "")
    if not half:
        half = "a" if _near(_MORNING, said, hour) else "p" if _near(_EVENING, said, hour) else ""
    if not half and clock != 12:
        hour = _hour_said(said, hour, minute)
        hours = [hour]
    elif hour > 12 or hour == 0:
        hours = [hour]  # only one reading: 19:00, 00:30
    elif half or morning:
        hours = [hour % 12 + (12 if half == "p" else 0)]
    else:
        hours = [hour, (hour + 12) % 24]
    day = now.date()
    tomorrow = _near(_TOMORROW, said, hour) and not _near(_TODAY, said, hour)
    if tomorrow and now.hour >= _SMALL_HOURS:
        day += timedelta(days=1)
    times = [datetime(day.year, day.month, day.day, h, minute) for h in hours]
    return min(_on_days(t, days or [], now) for t in times)


class Timers:
    """Shared by all bindles. Without a path nothing is written to disk."""

    def __init__(self, path: Path | None = None,
                 now: Callable[[], datetime] = datetime.now, clock: int = 24) -> None:
        self.path, self.now = path, now
        self.clock = clock  # 24 or 12 hours: how "at 7" is read (`clock_time`)
        self.timers: list[Timer] = []
        # Says that a timer has run out, on its bindle, or does what it was set to do.
        # False: it could not be said yet, as no bindle is connected. Set by whoever
        # has the bindles (`Engine`).
        self.ring: Callable[[Timer], Awaitable[bool]] | None = None
        self._changed = asyncio.Event()
        # Those that could not be rung, and when (time.monotonic()): see `RETRY_S`.
        self._unrung: dict[Timer, float] = {}
        self._load()

    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            kept = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(kept, list):
                raise TypeError("not a list of timers")
            self.timers = [_read(t) for t in kept]
        except OSError as e:  # not a file, or not Hobo's to read: the timers still ring
            log.warning("%s cannot be read (%s); starting without timers", self.path, e)
        except (ValueError, TypeError) as e:
            # Not worth stopping Hobo for, nor overwriting with the next timer set: kept
            # under another name for the person to look at.
            if not set_aside(self.path, e, "starting without timers"):
                self.path = None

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
        self._unrung.clear()
        self._changed.set()

    def did(self, timer: Timer, failed: str) -> None:
        """Note that what `timer` was set to do has been done for this time it is due, and
        what of it could not be (`failed`), to be said when it rings."""
        timer.done_for, timer.failed = timer.due, failed
        if self.has(timer):
            self._save()

    def _waits(self, timer: Timer) -> float:
        """Seconds until one that could not be rung is tried again; 0 if it may be now."""
        failed_at = self._unrung.get(timer)
        return 0.0 if failed_at is None else max(0.0, failed_at + RETRY_S - time.monotonic())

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
                    if timer in ringing or self._waits(timer):
                        continue
                    if now - timer.due > MISSED_S:
                        # Hobo was not running, or no bindle was there, when it was due.
                        if timer.days:
                            log.info("the %s was missed; set for its next day", timer.label())
                            self._again(timer)
                            continue
                        if timer.command and timer.done_for != timer.due:
                            log.info("the %s was missed; too late to %s", timer.label(),
                                     timer.command)
                            self.did(timer, f"I did not {timer.command}: that was for "
                                            f"{_clock(timer)}, and it is too late now.")
                    ringing[timer] = task = asyncio.create_task(self._ring(timer))
                    task.add_done_callback(lambda _, t=timer: ringing.pop(t, None))
                now = self.now().timestamp()
                ahead = [t.due - now for t in self.timers if t.due > now]
                ahead += [w for t in self._unrung if (w := self._waits(t)) and self.has(t)]
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._changed.wait(),
                                           min(*ahead, LOOK_EVERY_S) if ahead else None)
        finally:
            for task in ringing.values():
                task.cancel()

    async def _ring(self, timer: Timer) -> None:
        # One that cannot be rung stays, and is tried again when a bindle connects, or a
        # while later (`RETRY_S`): a timer is not lost to a bindle that was away when it
        # ran out.
        if not self.has(timer):
            return
        if not await self._rang(timer):
            self._unrung[timer] = time.monotonic()
            return
        self._unrung.pop(timer, None)
        if self.has(timer):
            if timer.days:
                self._again(timer)
            else:
                self.timers.remove(timer)
                self._save()

    def _again(self, timer: Timer) -> None:
        """Set a repeating one for its next day, at the same time by the clock."""
        last = datetime.fromtimestamp(timer.due)
        timer.due = _on_days(last, timer.days, max(last, self.now())).timestamp()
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
                        command: str | None = "", repeat: str | None = "") -> str:
        if doing.get():
            raise ToolError("This is to be done now and cannot be set for later.", final=True)
        length = _number(hours) * 3600 + _number(minutes) * 60 + _number(seconds)
        at = str(at or "").strip()
        now = self.now()
        heard = utterance.get()
        # The day put where the time goes, "Sunday 8:00", or alone ("at": "tomorrow", with
        # the hour as "hours": 8, which is then taken from what was said, below). A day of
        # the week is kept; tomorrow, tonight and the like are read from what was said,
        # as they always are.
        on, words = _day_names(at), re.findall(r"[^\s,]+", at)
        at = " ".join(w for w in words if not _day_names(w) and w.lower() not in _WHEN)
        dated = len(at.split()) < len(words)
        # "Weekly" is on the day named, wherever it was put, or on the first one's day.
        weekly = bool(_WEEKLY.fullmatch(_tidy(repeat)))
        if weekly:
            repeat = ""
        # A time of day comes from the model as how long, as often as not: "at 2110" as 21
        # hours and 10 minutes, "at seven every day" as 19 hours, and "for 8 tomorrow
        # morning" as `at: tomorrow` and 8 hours. Only an hour the user said ("remind me
        # on Sunday" came with an 8 of the model's), and said after "at" unless the call
        # is for a time of day all the same.
        if not at and (clock := _clock_said(heard, length,
                                            at_only=not (dated or _AGAIN.search(heard)))):
            at, length = clock, 0
        if dated and not at:
            # Or the day would be lost, and "hours": 8 be a timer of eight hours.
            raise ToolError("Give `at` as the time, with the day of the week if it is one: "
                            "'08:00', 'Sunday 08:00'.")
        if at and length > 0 and (clock := _CLOCK.fullmatch(_bare_clock(at))) and (
                length == (int(clock[1]) % 12 * 60 + int(clock[2] or 0)) * 60
                or length == (int(clock[1]) * 60 + int(clock[2] or 0)) * 60):
            # The same time twice, as the time and as how long: "at": "8", "hours": 8.
            length = 0
        if at and length > 0:
            raise ToolError("Give either how long or a time of day, not both.")
        days, not_again = _days(repeat), ""
        asked = days  # as the model passed them on, which may be the days of one set already
        if not days and (weekly or on and _AGAIN.search(heard)):
            days = on or _day_names(heard, whole=True)
        if at and not days and not weekly and not _tidy(repeat):
            # "7 p.m. every day", in answer to "what time?", came without `repeat`, and the
            # model then said it would come back.
            days = _repeats(heard)
        if (days or weekly) and not _AGAIN.search(heard):
            days, weekly, not_again = [], False, NOT_AGAIN
        if (days or weekly) and not at:
            raise ToolError("To come back it needs `at`, the time of day, not how long: ask "
                            "the user what time.")
        command = _tidy(command).rstrip(".")
        # Naming it is not something to do: "set an alarm for 7 and call it wake up" came
        # with "call it wake up" as the command, all of it said.
        unnamed = re.sub(r"^\W*(and|then)\b|\b(and|then)\W*$", "",
                         _CALLED.sub(" ", command).strip(" ,."), flags=re.IGNORECASE).strip()
        named_only = command and not unnamed
        command = unnamed
        # A model fills in what it was not asked: a command the user did not say is not
        # theirs. Nor is waking, reminding or setting a timer something to do: that is
        # the timer itself.
        dropped = NOTHING_TO_DO if named_only else ""
        if command and (_made_up(command, heard) or _ITSELF.search(command)):
            # The model is told, or its reply promises what it put in the call ("I'll
            # turn off the bedroom lights when it goes off"), and with that in the
            # conversation it gave every later timer the same command and promise.
            command, dropped = "", NOTHING_TO_DO
        name, reminder = _tidy(name), _tidy(reminder).rstrip(".")
        if command and (command.lower() == reminder.lower() or _reminded_of(command, heard)):
            # To be reminded of, not to be done: "remind me at 6 to call mom" came as a
            # command, or as both.
            reminder, command = reminder or command, ""
        elif name and not reminder and not command and _reminded_of(name, heard):
            # Or as its name: "remind me every Sunday at 8 to take out the trash" came as a
            # timer called "take out the trash", which rang and said nothing of it.
            reminder, name = name, ""
        # What the user calls it, as well as what the model made of it: "set an alarm for
        # 8" came with the name "alarm", and was a timer called that. An alarm with
        # something to do ("and turn on the bedroom lights") is still an alarm: it rings.
        # Said with other times, it is the one at the hour said nearest the word.
        hours, clock = _alarm_hours(heard), _CLOCK.match(at)
        alarm = bool(_ALARM.search(name)) or bool(_ALARM.search(heard)) and (
            int(clock[1]) % 12 in hours if hours is not None and clock
            else not _TIMER.search(heard))
        kind = ("reminder" if reminder and not command
                else "alarm" if alarm
                else "command" if command else "reminder" if reminder
                else "timer" if name or not at else "alarm")
        if called := _CALLED.search(heard):
            # The name the user gave, not the model's version of it, nor none: "call it a
            # wake up alarm" came with no name, and the alarm was named after its command.
            name = called[1]
        if kind == "alarm":
            # "daily alarm", "recurring alarm": what it is and when it comes back, again.
            # And its days, unless the user named it so.
            name = _ALARMS.sub(" ", name)
            name = " ".join(_AGAIN.sub(" ", name if called else _DAY_WORDS.sub(" ", name)).split())
        if at:
            due = clock_time(at, now, heard, days or on,
                             morning=bool(days or weekly) and kind == "alarm", clock=self.clock)
            if weekly and not days:
                days = [due.weekday()]
        elif 0 < length <= LONGEST:
            # From this moment, not from the time on the clock: ten minutes after 02:55 on
            # the night the clocks go back are not at 03:05 by the clock, which comes an
            # hour later.
            due = datetime.fromtimestamp(now.timestamp() + length)
        else:
            raise ToolError("Ask the user how long, or for what time." if length <= 0
                            else "A timer can be at most a week long.")
        timer = Timer(due.timestamp(), asker.get(), name, reminder,
                      0 if at else max(1, round(length)), command, days, kind)
        # One set for the time of day one of its kind is set for already takes its place:
        # "make it recurring" is the alarm just set, set again, and two alarms at one time
        # are one too many. Not one that comes back on other days: 7 on Mondays and 7 on
        # Thursdays are two. Nor one set by how long: two ten minute timers can be meant.
        # Nor one that rings once on another day: 7 tomorrow and 7 on Saturday are two.
        replaced = [t for t in self.timers
                    if at and not t.length and t.bindle == timer.bindle and t.kind == kind
                    and _clock(t) == _clock(timer)
                    and (kind == "alarm" or t.title() == timer.title())
                    and (set(t.days) & set(days or asked) if t.days
                         else bool(days) or _date(t) == _date(timer))]
        if replaced:
            # The same one set again keeps its name and what it does, unless given new
            # ones: "make it recurring" lost both, the wakna alarm and its lights.
            old = replaced[0]
            timer.name = timer.name or old.name
            if not timer.command and old.command:
                timer.command, dropped = old.command, ""
            if not days and old.days and not_again:
                # And the days it comes back on, which the model passed on as they are:
                # "make the 8 o'clock alarm turn on the kitchen lights" says nothing of them.
                days, not_again = old.days, ""
                due = _on_days(due, days, now)
                timer.days, timer.due = days, due.timestamp()
        if len(self.timers) - len(replaced) >= MAX_TIMERS:
            raise ToolError("Too many timers are set. Ask the user which to cancel first.",
                            final=True)
        self.timers = [t for t in self.timers if not any(t is r for r in replaced)] + [timer]
        self._save()
        notes = f"{dropped}{not_again}"
        also = f", and will {timer.command} then" if timer.command else ""
        if not at:
            if kind == "command":
                return f"OK: will {timer.command} in {_left(timer.length)}"
            # When an alarm rings, said back: one the model passed on as 19 hours was said
            # to be at "7 p.m. every day". A timer's name has its length, or the user knows.
            rings = "" if kind == "timer" else f", rings in {_left(timer.length)}"
            return f"OK: {timer.label()} set{rings}{also}{notes}"
        # Said back, since which seven o'clock it is was decided here.
        day = _day(due, now)
        when = f"{due:%H:%M} {timer.again()}, first {day}" if days else f"{due:%H:%M} {day}"
        if replaced:
            notes = f", in place of the {replaced[0].label()} set for that time{notes}"
        if kind == "command":
            return f"OK: will {timer.command} at {when}{notes}"
        return f"OK: {timer.title()} set for {when}{also}{notes}"

    def _describe(self, timer: Timer) -> str:
        if timer.length:
            left = timer.due - self.now().timestamp()
            return f"{timer.label()}, {_left(left)} left" if left > 0 else f"{timer.label()}, done"
        again = f" {timer.again()}" if timer.days else ""
        also = f", and then {timer.command}" if timer.command and timer.kind != "command" else ""
        return f"{timer.title()}, at {datetime.fromtimestamp(timer.due):%H:%M}{again}{also}"

    async def list_timers(self) -> str:
        if not self.timers:
            return "No timers are set."
        return "; ".join(self._describe(t) for t in sorted(self.timers, key=lambda t: t.due))

    async def cancel_timer(self, name: str | None = "", at: str | None = "",
                           repeat: str | None = "", **_) -> str:
        # The time and the days, which the model passes on as it does to set one ("the
        # one at 8 o'clock" came as `at`), are part of saying which; and what else it
        # passes on of `set_timer`'s is no reason to refuse: it was refused, and the
        # model said it could not cancel an alarm by its time.
        if not self.timers:
            raise ToolError("No timers are set.")
        name = " ".join(filter(None, (_tidy(name), _tidy(at), _tidy(repeat))))
        found = self._which(name) if name else list(self.timers)
        every = re.match(r"^(all|both|every(thing)?)\b", name, re.IGNORECASE)
        if not found:
            # Not "which one": there is none to choose, as one cancelled already was not.
            known = "; ".join(self._describe(t) for t in self.timers)
            raise ToolError(f"None that is set is that one; tell the user. Set: {known}")
        if len(found) > 1 and not every and (heard := utterance.get()):
            # The model passes on less than was said: "cancel the 8 o'clock alarm" came as
            # "alarm", which both alarms were, and the user was asked which.
            said = [t for t in self._which(_CANCELLING.sub(" ", heard).strip())
                    if any(t is f for f in found)]
            if len(said) == 1:
                found = said
        if len(found) != 1 and not every:
            known = "; ".join(self._describe(t) for t in found)
            raise ToolError(f"Ask the user which one to cancel. Set: {known}")
        self.timers = [t for t in self.timers if not any(t is f for f in found)]
        self._save()
        return "OK: cancelled " + ", ".join(t.label() for t in found)

    def _which(self, said: str) -> list[Timer]:
        """The timers `said` names, as the model passes on what the user said: by name,
        or by what it is, its time of day and the days it comes back on ("the 8 o'clock
        alarm", "alarm, at 08:00" from the list, "the weekday alarm"). Two alarms both
        called "alarm" were told apart by nothing, and neither could be cancelled."""
        # Its name as it is, first: "alarm" is the one with no name, not every alarm.
        bare = re.sub(r"[^a-z0-9]", "", re.sub(r"^(the|my)\s+", "", said.lower()))
        if len(exact := [t for t in self.timers if bare in (
                re.sub(r"[^a-z0-9]", "", t.title().lower()),
                re.sub(r"[^a-z0-9]", "", t.label().lower()))]) == 1:
            return exact
        found = list(self.timers)
        words = said.lower()
        # What it is, if any is: "the lights timer" may be a command.
        kinds = {k for k in ("alarm", "timer", "reminder") if re.search(rf"\b{k}s?\b", words)}
        found = [t for t in found if t.kind in kinds] or found
        if clock := next((m for m in _HOUR.finditer(words) if m[1] or m[3] or m[5]
                          or not m[2].isalpha()), None):
            hour = int(clock[2]) if clock[2].isdigit() else _NUMBERS[clock[2]]
            half = re.match(r"\s*([ap])", clock[5] or "")
            # "21:00", and "09:00" as the list gives it, are of the 24 hours: one of them.
            whole = hour > 12 or clock[2].startswith("0")
            found = [t for t in found if not t.length and (
                (due := datetime.fromtimestamp(t.due)).hour % 12 == hour % 12
                and due.minute == int(clock[4] or 0)
                and (not whole or due.hour == hour)
                and (not half or (due.hour >= 12) == (half[1] == "p")))]
        if days := _repeats(words):
            found = [t for t in found if t.days == days]
        # What is left of it is a name: "the wake up alarm", "pasta".
        rest = _HOUR.sub(" ", re.sub(
            r"\b(all|both|every(thing)?|the|a|an|my|at|for|on|set|alarms?|timers?|reminders?|"
            r"one|called|named|call(ed)? it|name(d)? it|"
            r"o'?clock|[ap]\.?m\.?|every|each|daily|recurring|week ?days|week ?ends|day)\b",
            " ", words))
        if rest := "".join(re.findall(r"[a-z0-9]+", rest)):
            named = [t for t in found if rest in re.sub(r"[^a-z0-9]", "", t.label().lower())]
            fuzzy = match_name(said, found, Timer.label)
            found = named or ([fuzzy] if fuzzy else [])
        return found

    def tools(self) -> list[Tool]:
        number = {"type": "number"}
        return [
            Tool(
                "set_timer",
                "Set a timer, alarm or reminder. Also for anything to be done later and "
                "not now ('lights off in 10 seconds', 'play music at 9'): give `command`. "
                "Give how long, or `at` for a time of day, and `repeat` for one that comes "
                "back.",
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
                        # Its example is for qwen3.5-35b-a3b. qwen3-8b lost commands with
                        # it, and has the wording before it on feature/hobo-pc-qwen-8b.
                        "command": {"type": "string",
                                    "description": "What to do then, in the user's words "
                                                   "without the time: 'turn off the bedroom "
                                                   "lights'. 'An alarm for 7 and turn on the "
                                                   "lights' is one call, with the lights as "
                                                   "its command"},
                        "repeat": {"type": "string",
                                   "description": "Only if the user said it comes back: "
                                                  "'daily', 'weekdays', 'weekends' or days, "
                                                  "'monday, thursday'"},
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
