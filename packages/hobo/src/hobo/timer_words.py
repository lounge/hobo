"""What a request for a timer, an alarm or a reminder says, read from the words.

The model's calls to `Timers.set_timer` and `cancel_timer` are corrected from what was said:
which seven "at 7" is, whether it comes back and on which days, whether a command is the
user's or made up, what is an alarm. The cases are in test_timers.py.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from .tools.base import DAYS, ToolError

# A command that is the timer itself and nothing to do when it runs out: "wake me up",
# "remind me to ...", "start a timer for three seconds", "turn on the alarm". The last
# was kept, and the alarm it was given to was a command for the model at eight, and no
# alarm at all.
ITSELF = re.compile(r"^\W*(wake|remind)|\b(alarms?|timers?|reminders?|countdowns?)\b",
                    re.IGNORECASE)

WEEKDAYS, WEEKENDS, EVERY_DAY = [0, 1, 2, 3, 4], [5, 6], list(range(7))
# In what the user said: that it is to come back. Without one of these a `repeat` from
# the model is dropped, or an alarm it filled that in for would never end.
AGAIN = re.compile(r"\b(every|each|daily|weekly|everyday|always|recurring|repeating|repeats?"
                   r"|week ?days|week ?ends|work ?days"
                   r"|(mon|tues|wednes|thurs|fri|satur|sun)days)\b", re.IGNORECASE)
# The ways of saying in what was said that something comes back, and on which days.
_REPEATS = re.compile(r"\b(?:every|each)\s+(?:day|week ?days?|week ?ends?|work ?days?|"
                      r"(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b|\b(?:daily|recurring|"
                      r"repeating|week ?days|week ?ends|work ?days|"
                      r"(?:mon|tues|wednes|thurs|fri|satur|sun)days)\b", re.IGNORECASE)
# Once a week, on a day the model did not say in `repeat`.
WEEKLY = re.compile(r"weekly|(every|each|once a) week", re.IGNORECASE)
# What the user calls an alarm, which the model may pass on as its name ("alarm", "daily
# alarm") or as nothing at all. Its name is then what is left: "wake-up".
ALARM = re.compile(r"\balarm\b|\bwake (me|us|him|her|them)\b|\bwake ?up\b", re.IGNORECASE)
TIMER = re.compile(r"\b(timer|countdown)\b", re.IGNORECASE)
ALARMS = re.compile(r"\balarms?\b", re.IGNORECASE)  # taken out of its name: "wake up" is kept
# The same for a timer: "set a kitchen timer" came named "Kitchen timer", which was then
# the "Kitchen timer timer".
TIMERS = re.compile(r"\btimers?\b", re.IGNORECASE)
# Days, as a model makes an alarm's name of them: "set an alarm at 8 every weekend" came
# named "weekend alarm", and "cancel the alarm alarm" then found two. Not `AGAIN`, which
# says whether it comes back: "an alarm on Monday" does not.
DAY_WORDS = re.compile(r"\b(week ?ends?|week ?days?|work ?days?"
                       r"|(mon|tues|wednes|thurs|fri|satur|sun)days?)\b", re.IGNORECASE)
# What is said to cancel one, around what says which: "cancel the 8 o'clock alarm".
CANCELLING = re.compile(r"\b(cancel|delete|remove|clear|stop|please)\b", re.IGNORECASE)
# The name of all of them, or of all of one kind: "all", "both", "every alarm", "everything".
# Not the days of one: "every day" is when it comes back.
EVERY = re.compile(r"^(?:all|both|everything|every\s*one|"
                   r"every(?=\s*$|\s+(?:of|the|timers?|alarms?|reminders?)\b))\b",
                   re.IGNORECASE)
# The name the user gives it: "call it the wake up alarm", "a timer named pasta". Not
# "remind me to call mom".
CALLED = re.compile(r"\b(?:call(?:ed)? it|name(?:d)? it|called|named)\s+(?:a |an |the |my )?"
                    r"['\"“]?([\w' -]+?)['\"”]?\s*(?:[.,;!?]|\band\b|$)", re.IGNORECASE)


def tidy(value) -> str:
    """A name or a command as the model gave it, which may be null, a number, or have
    line breaks and runs of spaces in it."""
    return " ".join(str(value or "").split())


def repeat_days(repeat) -> list[int]:
    """The days `repeat` names, as the model passed it on: "daily", "weekdays",
    "weekends", "monday, thursday", or nothing for once."""
    said = tidy(repeat).lower()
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
    days |= set(day_names(said))
    if not days:
        raise ToolError(f"'{repeat}' is not days of the week. Give `repeat` as 'daily', "
                        "'weekdays', 'weekends' or the days, such as 'monday, thursday'.")
    return sorted(days)


def repeats_said(said: str) -> list[int]:
    """The days the user said something comes back on: "every day", "every weekday",
    "on Mondays and Thursdays", "make it recurring". [] if they said none."""
    found = " ".join(m[0] for m in _REPEATS.finditer(said))
    if not found:
        return []
    days = repeat_days(re.sub(r"\b(every|each|daily|recurring|repeating|day)\b", " ", found)
                 ) if day_names(found, whole=True) or re.search(
        r"week ?(day|end)|work ?day", found, re.IGNORECASE) else []
    return days or EVERY_DAY


def day_names(text, whole: bool = False) -> list[int]:
    """The days named in `text`: plural or cut short as the model passes them on
    ("mondays", "tues", "sat"; not "monthly"), or only `whole`, for what the user said,
    where "sat" and "sun" are something else."""
    days = set()
    for word in re.findall(r"[a-z]+", str(text or "").lower()):
        days |= {n for n, day in enumerate(DAYS)
                 if word in (day, f"{day}s")
                 or not whole and len(word) >= 3 and day.startswith(word)}
    return sorted(days)


def alarm_hours(said: str) -> set[int] | None:
    """The hours of the clock (0 to 11) the user set an alarm for: the hour said nearest
    each "alarm" or "wake me". None if they said no hour. "Turn off the lights at 11 and
    set an alarm for 7" is {7}: the alarm is not the lights."""
    hours = [(m.start(2), m.end(), (int(m[2]) if m[2].isdigit() else NUMBERS[m[2].lower()]))
             for m in HOUR.finditer(said)]
    if not hours:
        return None
    return {min(hours, key=lambda h: min(abs(h[0] - word.end()), abs(word.start() - h[1])))[2]
            % 12 for word in ALARM.finditer(said)}


def made_up(command: str, said: str) -> bool:
    """Whether the model made `command` up: under half of its words (of four letters or
    more) were said. "Wake me at 7" came with the example's lights to turn off, and one
    word in common was not enough: "start the bedroom lights", from an earlier turn,
    came with "start a recurring alarm ... and call it wake up", and was kept for its
    "start". Half lets the user's words be put otherwise ("switch the lights on")."""
    def words(text: str) -> set[str]:
        return {w.rstrip("s") for w in re.findall(r"[a-z]{4,}", text.lower())}

    wanted, heard = words(command), words(said)
    return bool(heard) and 2 * len(wanted & heard) < len(wanted)


def reminded_of(command: str, said: str) -> bool:
    """Whether `command` is what the user asked to be reminded of: every word of it said
    after "remind". The model passes "remind me at 6 to call mom" on as a command, which
    an assistant would then try to do at six."""
    after = re.search(r"\bremind\b(.*)", said, re.IGNORECASE | re.DOTALL)
    words = set(re.findall(r"[a-z']+", command.lower()))
    return bool(after and words) and words <= set(re.findall(r"[a-z']+", after[1].lower()))


def clock_said(said: str, length: float, at_only: bool) -> str:
    """The time of day the user said that `length` is, as the model passes one on as how
    long: "at 2110" as 21 hours and 10 minutes, "at seven" or "7 p.m." as 19 hours. "" if
    it is none of them. With `at_only`, only an hour said as a time of day ("at 7", "7
    pm", "8 o'clock", "7:30"): "set two timers for 2 hours" is not two o'clock."""
    if not 3600 <= length < 24 * 3600 or length % 60:
        return ""
    hour, minute = int(length // 3600), int(length % 3600 // 60)
    for found in HOUR.finditer(said):
        said_hour = int(found[2]) if found[2].isdigit() else NUMBERS[found[2].lower()]
        timely = found[1] or found[3] or found[5]
        # Its hour as said, not the model's: which seven it is, is settled from what was
        # said ("in the evening", "pm") by `clock_time`, and the model guesses.
        if (timely or not at_only) and said_hour % 12 == hour % 12 and int(
                found[4] or 0) == minute:
            return f"{said_hour}:{minute:02d}"
    return ""


def on_days(when: datetime, days: list[int], now: datetime) -> datetime:
    """The first of the same time of day by the clock, from `when` on, that is after `now`
    and on one of `days`. By the clock: 07:00 is still 07:00 when the clocks change."""
    while when <= now or (days and when.weekday() not in days):
        when += timedelta(days=1)
    return when


CLOCK = re.compile(r"(\d{1,2})(?:\s*[:.]?\s*(\d{2}))?(?::\d{2})?\s*(a|p)?\.?\s*(?:m\.?)?",
                   re.IGNORECASE)
# In what the user said: "7 pm" as Whisper writes it ("7 p.m.", "7PM"), or the part of the day.
_HALF = re.compile(r"\b(\d{1,2})(?:[:.]\d{2})?\s*(a|p)\.?\s?m\b", re.IGNORECASE)
# An hour in what the user said, as Whisper writes it: "at 2110", "7:30", "at seven", and
# on a 24-hour clock "at nineteen".
NUMBERS = {word: n for n, word in enumerate(
    ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
     "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
     "nineteen", "twenty"], 1)} | {
    f"twenty{between}{word}": 20 + n for n, word in enumerate(("one", "two", "three"), 1)
    for between in ("-", " ")}
# The longest first: "twenty-one" is not "twenty", nor "seventeen" "seven".
HOUR = re.compile(r"\b(at\s+)?(\d{1,2}|" + "|".join(sorted(NUMBERS, key=len, reverse=True))
                  + r")(?:\s*([:.]?)\s*(\d{2}))?\b"
                  r"(\s*(?:[ap]\.?\s?m\b|o'?clock\b))?"  # said as a time of day
                  r"(?!\s*(hours?|minutes?|mins?|seconds?|secs?)\b)",  # how long, not when
                  re.IGNORECASE)
# Words the model puts in `at` that say which day or part of it, and not the time.
# And the days it comes back on, which are read from `repeat` or what was said: "at":
# "weekends", with "hours": 8, was refused as how long and when at once.
WHEN = {"on", "at", "every", "each", "next", "this", "in", "the", "today", "tonight",
        "tomorrow", "morning", "afternoon", "evening", "night", "day", "days", "daily",
        "weekday", "weekdays", "weekend", "weekends", "workday", "workdays"}
_MORNING = re.compile(r"^morning$")
_EVENING = re.compile(r"^(afternoon|evening|tonight|night)$")
# Twelve said of the night ("12 tonight", "12 at night", "12 midnight") is 00:00. Read as an
# evening's pm it was noon the next day, and a "00:00" from the model was put back to the
# 12 that was said, which is noon on a 24-hour clock.
_MIDNIGHT = re.compile(r"^(tonight|night|midnight)$")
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


def when_only(name: str) -> bool:
    """Whether `name` says nothing but when it rings: "for 12 midnight", "at 7", "8 am".
    "Alarm for 12 midnight" came as the name, and rang as the "For 12 midnight alarm"."""
    rest = re.findall(r"[a-z']+", HOUR.sub(" ", name).lower())
    return bool(HOUR.search(name)) and all(
        word in WHEN or word in ("for", "midnight", "noon") for word in rest)


def bare_clock(at: str) -> str:
    """`at` as `CLOCK` reads it: "8 o'clock" is "8"."""
    return re.sub(r"o'?clock", "", at, flags=re.IGNORECASE).strip()


def _hour_said(said: str, hour: int, minute: int) -> int:
    """The hour the user said that the model passed on as `hour`, as they said it: "at 7"
    is 7, when the model made it 19. `hour` if they said none."""
    for found in HOUR.finditer(said):
        said_hour = int(found[2]) if found[2].isdigit() else NUMBERS[found[2].lower()]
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
    in what was said, and twelve "tonight" or "midnight" is 00:00. Failing that, on a
    24-hour `clock`, by the hour as it was said: 7 is 07:00 and 19 is 19:00, whichever the
    model made of it. On a 12-hour one it is whichever of the two comes first; or with
    `morning`, the morning: for an alarm that comes back, which comes first today says
    nothing of the days after."""
    hour, hours, minute = hours_meant(at, said, morning, clock)
    day = now.date()
    tomorrow = _near(_TOMORROW, said, hour) and not _near(_TODAY, said, hour)
    if tomorrow and now.hour >= _SMALL_HOURS:
        day += timedelta(days=1)
    times = [datetime(day.year, day.month, day.day, h, minute) for h in hours]
    return min(on_days(t, days or [], now) for t in times)


def hours_meant(at: str, said: str = "", morning: bool = False,
                clock: int = 24) -> tuple[int, list[int], int]:
    """Which hours of the day `at` may be, as `clock_time` reads it, with the minute: one
    hour, or two on a 12-hour clock where nothing said which ("7": 07 and 19). And the
    hour as said, which is where `_near` looks for the words about it. Also for an event
    in the calendar, which is on a day of its own and not the next time the clock shows
    it."""
    found = CLOCK.fullmatch(bare_clock(at))
    hour, minute = (int(found[1]), int(found[2] or 0)) if found else (99, 0)
    if hour > 23 or minute > 59:
        raise ToolError(f"'{at}' is not a time of day. Give it as hours and minutes, like 19:00.")
    half = (found[3] or "").lower()
    if not half:
        # "7 pm" said of this hour, not of another one in the same breath.
        half = next((m[2].lower() for m in _HALF.finditer(said)
                     if int(m[1]) % 12 == hour % 12), "")
    if not half and hour % 12 == 0 and _near(_MIDNIGHT, said, hour):
        half = "a"  # twelve in the night: 00:00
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
    return hour, hours, minute
