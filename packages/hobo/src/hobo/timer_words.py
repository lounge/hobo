"""What a request for a timer, an alarm or a reminder says, read from the words.

The model's calls to `Timers.set_timer` and `cancel_timer` are corrected from what was said:
which seven "at 7" is, whether it comes back and on which days, whether a command is the
user's or made up, what is an alarm. A call to `set_timer` is read into an `Asked` first
(`read_call`), from the words and the call alone; what is set from it is the timers'. The
cases are in test_timers.py, those of `read_call` in a table there (`ASKED`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from .day_words import day_names, tomorrow, without_days
from .tools.base import ToolError, match_name
from .words import NUMBERS, WEEKDAY, squash

if TYPE_CHECKING:
    from .timers import Timer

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
                   rf"|week ?days|week ?ends|work ?days|{WEEKDAY}s)\b", re.IGNORECASE)
# The ways of saying in what was said that something comes back, and on which days.
_REPEATS = re.compile(rf"\b(?:every|each)\s+(?:day|week ?days?|week ?ends?|work ?days?|"
                      rf"{WEEKDAY})\b|\b(?:daily|recurring|repeating|week ?days|week ?ends|"
                      rf"work ?days|{WEEKDAY}s)\b", re.IGNORECASE)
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
DAY_WORDS = re.compile(rf"\b(week ?ends?|week ?days?|work ?days?|{WEEKDAY}s?)\b",
                       re.IGNORECASE)
# What says it is one more, not what it is called: "set a new alarm for seven tomorrow"
# came named "new alarm for seven tomorrow", which rang as the "new for seven tomorrow
# alarm", and "cancel the new for seven alarm" was heard as "new 4-7" and found none.
NEW = re.compile(r"^(?:new|another)\b", re.IGNORECASE)
# What ties something to do to an alarm, to be done as it rings: "then you should start
# the bedroom lights", "it should turn on the bedroom lights", "to turn on the lights",
# "when it rings". Without it, "and" joins something to do now (`done_now`).
# And "the alarm should", as a correction comes: "No, the alarm should turn on the bedroom
# lights", after "... every weekday and turn on the bedroom lights", was something to do now.
# Not what is said of the alarm itself ("it should be at 7", "the alarm will not stop"), a
# "then" that ends what was said ("wake me at 7 then. Turn off the lights"), nor one before
# something to turn off: "set an alarm for 6 and then turn off the lights" is said on the way
# to bed, and the lights stayed on until 6.
TIED = re.compile(r"\b(?:when it|as it|(?:"
                  r"then(?!\s*[.!?;])(?!(?:\s+(?:please|also|just|you|can|could|should))*\s+"
                  r"(?:(?:turn|switch|shut|put)\s+(?:(?!(?:on|and)\b)[\w'-]+\s+){0,5}(?:off|out)|"
                  r"stop|pause)\b)|"
                  r"it(?:'ll| (?:should|will|must|can|has to))|"
                  r"(?<=\balarm )(?:should|will|must|can|has to|is to)|"
                  r"have it|so it|that (?:will|would|should|turns?|switch(?:es)?|starts?)|"
                  r"to (?:turn|switch|start|put|play|open|dim|set))"
                  r"(?!\s+(?:not|never|does|doesn't|be|is|rings?|goes? off|sounds?|repeats?)\b))\b",
                  re.IGNORECASE)
# What asks for an alarm to be set, or changed: before the alarm it asks for.
_SETTING = re.compile(r"\b(?:set|start|make|create|add|put|schedule|need|want|give|have|change"
                      r"|move)\b", re.IGNORECASE)
_WAKE = re.compile(r"\bwake (?:me|us|him|her|them)\b", re.IGNORECASE)
# What is said to end one, or to quiet it: nothing is then an alarm's to do. "No" only right
# before it: "No, the alarm should turn on the lights" is a correction.
_ENDING = re.compile(r"\b(?:cancel|delete|remove|clear|stop|skip|snooze|silence|mute|dismiss|"
                     r"(?:turn|switch|shut)\s+(?:(?:my|the|that|this)\s+)?off|"
                     r"no(?=\s+(?:more\s+)?$))\b|\b(?:turn|switch|shut)\s+off\b", re.IGNORECASE)
_NOW = re.compile(r"\b(?:right )?now\b|\bright away\b|\bat once\b|\bimmediately\b",
                  re.IGNORECASE)
# What is said to cancel one, around what says which: "cancel the 8 o'clock alarm", "no
# alarm tomorrow", "skip Friday's alarm".
CANCELLING = re.compile(r"\b(cancel|delete|remove|clear|stop|skip|no|please)\b",
                        re.IGNORECASE)
# The name of all of them, or of all of one kind: "all", "both", "every alarm", "everything".
# Not the days of one: "every day" is when it comes back.
EVERY = re.compile(r"^(?:all|both|everything|every\s*one|"
                   r"every(?=\s*$|\s+(?:of|the|timers?|alarms?|reminders?)\b))\b",
                   re.IGNORECASE)
# The same, anywhere in what the user said: the model's "all" alone is not enough, as it
# gave that for "no alarm tomorrow", and the weekday alarm went for good.
ALL_SAID = re.compile(r"\b(?:all|both|everything|every\s*one|"
                      r"every(?=\s+(?:of|the|single|timers?|alarms?|reminders?)\b))\b",
                      re.IGNORECASE)
# What each kind is called, besides its name: a reminder may be an "alert".
_KINDS = {"alarm": "alarm", "timer": "timer", "countdown": "timer", "reminder": "reminder",
          "alert": "reminder"}
_KIND_WORD = "|".join(_KINDS)
_KIND = re.compile(rf"\b({_KIND_WORD})(s?)\b", re.IGNORECASE)
# All of a kind, or of several, as the user says it: "all my alarms", "every timer", "both 8
# o'clock alarms", "all the timers and reminders"; and with no "all", right after what
# cancels them: "cancel my alarms". Not "cancel my 7 and 8 o'clock alarms".
_MINE = r"(?:(?:all|the|my|our|these|those)\s+)*"
_ALL_OF = re.compile(
    rf"\b(?:(?:all|both|every)\b(?:\s+(?!and\b)[\w:']+){{0,5}}?\s+(?:{_KIND_WORD})s?"
    rf"|(?:cancel|delete|remove|clear)\s+{_MINE}(?:{_KIND_WORD})s)\b"
    rf"(?:(?:\s*,)?(?:\s*\b(?:and|or)\b)?\s+{_MINE}(?:{_KIND_WORD})s\b)*", re.IGNORECASE)
# What is kept of them: "all my alarms except the 8 o'clock one".
_EXCEPT = re.compile(r"\b(?:except(?:\s+for)?|apart\s+from|other\s+than|besides|"
                     r"but(?=\s+(?:the|my|not|for|keep|leave|don't)\b))\b", re.IGNORECASE)
_AROUND = re.compile(r"\b(?:of|our|these|those|them|single|active|current|existing|running|and|or|"
                     r"not|for|keep|leave|don't|cancel|delete|remove|clear|please)\b|[,.!?]",
                     re.IGNORECASE)
# What makes a weekday one time of an alarm that rings on that day alone: "this Friday".
_ONE_TIME = re.compile(r"\b(this|next|coming)\b", re.IGNORECASE)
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


def name_said(name: str, said: str) -> bool:
    """Whether each word of `name` (of three letters or more) was said: "go to school" of
    "rename it to go to school". Not "at 7 on with bedroom lights", which the model made of
    "make the alarm turn on the bedroom lights", and the alarm rang as."""
    def words(text: str) -> set[str]:
        return set(re.findall(r"[a-z]{3,}", text.lower()))

    return words(name) <= words(said)


# Where another request begins after "remind me ...": "remind me at 6 to call mom, and
# turn off the lights at 7". Not the stop of "6 p.m." (`_DOTTED`), nor of "6.30".
_NEXT = re.compile(r"\b(?:and|plus)\b|,\s*(?:then|also)\b|[.!?;](?=\s|$)", re.IGNORECASE)
_DOTTED = re.compile(r"\b([ap])\.\s?m\b\.?", re.IGNORECASE)


def reminded_of(command: str, said: str) -> bool:
    """Whether `command` (or a name) is what the user asked to be reminded of: every word
    of it said after a "remind", and begun before another request does. The model passes
    "remind me at 6 to call mom" on as a command, which an assistant would then try to do
    at six. But "remind me at 6 to call mom and turn off the lights at 7" has a command of
    its own, which was taken for a second reminder, as the pasta of "... and set a pasta
    timer" was. "Remind me to buy milk and eggs" is all one reminder: it begins before the
    "and"."""
    said = _DOTTED.sub(r"\1m", said)
    words = re.findall(r"[a-z']+", command.lower())
    if not words:
        return False
    for remind in re.finditer(r"\bremind\b", said, re.IGNORECASE):
        after = said[remind.end():]
        if not set(words) <= set(re.findall(r"[a-z']+", after.lower())):
            continue
        # Where it was said: its words in a row as the model passed them on, or its first.
        found = (re.search(r"\b" + r"\W+".join(map(re.escape, words)) + r"\b", after,
                           re.IGNORECASE)
                 or re.search(rf"\b{re.escape(words[0])}\b", after, re.IGNORECASE))
        if found and not _NEXT.search(after, 0, found.start()):
            return True
    return False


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


def one_time_said(heard: str, days: list[int]) -> bool:
    """Whether the day `heard` names (`day_words.heard`) is one time a timer that comes back
    on `days` rings, to be skipped ("no alarm tomorrow", "skip Friday's alarm", "cancel this
    Friday's alarm"), and not what it is known by: "cancel the Friday alarm", of one that
    rings on Fridays alone, is that alarm, for good."""
    named = day_names(heard, whole=True)
    return not named or not set(days) <= set(named) or bool(_ONE_TIME.search(heard))


def instant(when: datetime) -> float:
    """The moment, in seconds since the epoch, this machine's clock shows `when`. One the
    clocks skip has none (02:30 on the night they go from 02:00 to 03:00): it is the moment
    they skip it, 03:00. Python reads it by the hour before, and an alarm for 02:30 rang at
    03:30, an hour after the time it was set for had gone by."""
    seconds = when.timestamp()
    if datetime.fromtimestamp(seconds) == when:
        return seconds
    # Between the two ways of reading it, by the hour before and the hour after, the clock
    # jumps from before `when` to after it: the first second that shows it or later.
    early, late = math.floor(when.replace(fold=1).timestamp()), math.ceil(seconds)
    while early < late:
        middle = (early + late) // 2
        if datetime.fromtimestamp(middle) >= when:
            late = middle
        else:
            early = middle + 1
    return float(early)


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
# on a 24-hour clock "at nineteen" (`NUMBERS`).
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


def done_now(heard: str) -> bool:
    """Whether what an alarm was passed to do was said as something to do now: joined to
    it by "and", with nothing that ties it to when it rings (`TIED`). "Set an alarm for
    seven and turn on the bedroom lights" is the lights now, and the model put them on
    the alarm as well: they were turned on now and again at 7. "Set an alarm for 7
    o'clock. It should turn on the bedroom lights" is the alarm's to do. Naming it is
    not something to do: "... and call it wake up"."""
    said = CALLED.sub(" ", _NAMING.sub(" ", heard))
    return bool(re.search(r"\band\b", said, re.IGNORECASE)) and not TIED.search(said)


def done_as_it_rings(heard: str) -> bool:
    """Whether all that was said to do is an alarm's, to be done as it rings: the alarm
    asked for, and what it does tied to its ringing (`TIED`), with nothing said before the
    alarm, nor joined to it by "and" alone (`done_now`), to be done now. "Start a recurring
    alarm for 8 o'clock every day. Then you should start the bedroom lights and call it a
    wake up alarm" came with the lights put on the alarm, and turned on now as well, ten
    times in ten. A tool that acts is then not called (`Assistant._run_tool`).

    Only of an alarm being set, or changed: "cancel my alarm, then turn off the lights" left
    them on, with the model told to say that the alarm would do it. When in doubt it is
    False: something done now as well can be undone, and something left undone is not seen."""
    said = CALLED.sub(" ", _NAMING.sub(" ", heard))
    alarm, tied = ALARM.search(said), TIED.search(said)
    if not alarm or not tied or tied.start() < alarm.end():
        return False
    before, between = said[:alarm.start()], said[alarm.end():tied.start()]
    if _ENDING.search(before) or _NOW.search(said, tied.end()):
        return False
    # Set, by a word for it, an hour, or as what "the alarm should" do; not asked about:
    # "What time is my alarm? Then turn on the lights".
    if not (_SETTING.search(before) or _WAKE.match(said, alarm.start()) or "?" not in between
            and (HOUR.search(between) or not between.strip())):
        return False
    # "Wake me up at 7 and then turn on the lights": the "and" of "and then" ties it too.
    return not (re.search(r"\band\b|[.!?;](?=\s)", before, re.IGNORECASE)
                or re.search(r"\band\b(?!\s*$)", between, re.IGNORECASE))


# The "and" before naming it, left behind once the name is taken out: "turn on the lights
# and call it wake up" is the alarm's to do.
_NAMING = re.compile(r"\band\s+(?=(?:call(?:ed)? it|name(?:d)? it|called|named)\b)",
                     re.IGNORECASE)


def does_and_when(name: str, command: str) -> bool:
    """Whether `name` says what it does and when, and nothing more: "set an alarm for
    seven and turn on the bedroom lights" came named "alarm for 7 and turn on the lights",
    which rang as the "for 7 and turn on the lights alarm", and the next alarm, said
    otherwise, came with the same name. At least half of what it does is in it, and the
    rest is when it rings: "bedroom", with the bedroom lights to turn on, is a name."""
    def words(text: str) -> list[str]:
        return re.findall(r"[a-z0-9']+", text.lower())

    does = set(words(command))
    held = {w for w in words(name) if w in does}
    rest = " ".join(w for w in words(name)
                    if w not in does and w not in ("and", "then", "it", "should", "to"))
    return bool(does) and 2 * len(held) >= len(does) and (not rest or when_only(rest))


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
    said_tomorrow = _near(_TOMORROW, said, hour) and not _near(_TODAY, said, hour)
    day = tomorrow(now) if said_tomorrow else now.date()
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



@dataclass
class Asked:
    """A timer as the user asked for it: the model's call to `set_timer`, put right from
    what was said (`read_call`). When it is due, and what it replaces, is `Timers`'."""
    kind: str  # "timer", "alarm", "reminder" or "command"
    at: str = ""  # the time of day as the model gave it ("19:00", "7"); "" if by how long
    length: float = 0.0  # seconds, if set by how long
    days: list[int] = field(default_factory=list)  # the days it comes back on
    on: list[int] = field(default_factory=list)  # the day named of one that rings once
    weekly: bool = False  # each week, on the day it first rings
    # The days as the model passed them on, which may be those of one set already.
    asked_days: list[int] = field(default_factory=list)
    name: str = ""
    reminder: str = ""
    command: str = ""
    called: bool = False  # the name is the one the user gave it ("call it ...")
    # What the model gave that the user did not ask for, and is told was not done: a
    # command to do when it runs out, and its coming back.
    no_command: bool = False
    not_again: bool = False
    # What the model put on it that the user said as something to do now (`done_now`),
    # which it is told to do now.
    now: str = ""


def number(value) -> float:
    """A model writes a number as 10, "10" or null, as it pleases."""
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        raise ToolError(f"Not a number: {value!r}") from None


def read_call(heard: str, hours=0, minutes=0, seconds=0, at: str | None = "",
              name: str | None = "", reminder: str | None = "", command: str | None = "",
              repeat: str | None = "") -> Asked:
    """The timer asked for, by the model's call to `set_timer` and what the user said
    (`heard`). Raises ToolError for a call that cannot be set as it is, saying what the
    model is to give or ask instead."""
    length = number(hours) * 3600 + number(minutes) * 60 + number(seconds)
    at = str(at or "").strip()
    # The day put where the time goes, "Sunday 8:00", or alone ("at": "tomorrow", with
    # the hour as "hours": 8, which is then taken from what was said, below). A day of
    # the week is kept; tomorrow, tonight and the like are read from what was said,
    # as they always are.
    on, words = day_names(at), re.findall(r"[^\s,]+", at)
    at = " ".join(w for w in words if not day_names(w) and w.lower() not in WHEN)
    dated = len(at.split()) < len(words)
    # "Weekly" is on the day named, wherever it was put, or on the first one's day.
    weekly = bool(WEEKLY.fullmatch(tidy(repeat)))
    if weekly:
        repeat = ""
    # A time of day comes from the model as how long, as often as not: "at 2110" as 21
    # hours and 10 minutes, "at seven every day" as 19 hours, and "for 8 tomorrow
    # morning" as `at: tomorrow` and 8 hours. Only an hour the user said ("remind me
    # on Sunday" came with an 8 of the model's), and said after "at" unless the call
    # is for a time of day all the same.
    if not at and (clock := clock_said(heard, length,
                                       at_only=not (dated or AGAIN.search(heard)))):
        at, length = clock, 0
    if dated and not at:
        # Or the day would be lost, and "hours": 8 be a timer of eight hours.
        raise ToolError("Give `at` as the time, with the day of the week if it is one: "
                        "'08:00', 'Sunday 08:00'.")
    if at and length > 0 and (clock := CLOCK.fullmatch(bare_clock(at))) and (
            length == (int(clock[1]) % 12 * 60 + int(clock[2] or 0)) * 60
            or length == (int(clock[1]) * 60 + int(clock[2] or 0)) * 60):
        # The same time twice, as the time and as how long: "at": "8", "hours": 8.
        length = 0
    if at and length > 0:
        raise ToolError("Give either how long or a time of day, not both.")
    days, not_again = repeat_days(repeat), False
    asked = days  # as the model passed them on, which may be the days of one set already
    if not days and (weekly or on and AGAIN.search(heard)):
        days = on or day_names(heard, whole=True)
    if at and not days and not weekly and not tidy(repeat):
        # "7 p.m. every day", in answer to "what time?", came without `repeat`, and the
        # model then said it would come back.
        days = repeats_said(heard)
    elif days and repeats_said(heard) == EVERY_DAY and not (
            day_names(heard, whole=True) or re.search(r"week ?(day|end)|work ?day", heard,
                                                       re.IGNORECASE)):
        # Said to come back on no day in particular ("make it recurring", "every day"), it
        # is every day, whatever the model guessed: it passed weekdays.
        days = EVERY_DAY
    if (days or weekly) and not AGAIN.search(heard):
        days, weekly, not_again = [], False, True
    if (days or weekly) and not at:
        raise ToolError("To come back it needs `at`, the time of day, not how long: ask "
                        "the user what time.")
    command = passed = tidy(command).rstrip(".")
    # Naming it is not something to do: "set an alarm for 7 and call it wake up" came
    # with "call it wake up" as the command, all of it said.
    unnamed = re.sub(r"^\W*(and|then)\b|\b(and|then)\W*$", "",
                     CALLED.sub(" ", command).strip(" ,."), flags=re.IGNORECASE).strip()
    no_command = bool(command and not unnamed)
    command = unnamed
    # A model fills in what it was not asked: a command the user did not say is not
    # theirs. Nor is waking, reminding or setting a timer something to do: that is
    # the timer itself.
    if command and (made_up(command, heard) or ITSELF.search(command)):
        # The model is told, or its reply promises what it put in the call ("I'll
        # turn off the bedroom lights when it goes off"), and with that in the
        # conversation it gave every later timer the same command and promise.
        command, no_command = "", True
    name, reminder = tidy(name), tidy(reminder).rstrip(".")
    if command and (command.lower() == reminder.lower() or reminded_of(command, heard)):
        # To be reminded of, not to be done: "remind me at 6 to call mom" came as a
        # command, or as both.
        reminder, command = reminder or command, ""
    elif name and not reminder and not command and reminded_of(name, heard):
        # Or as its name: "remind me every Sunday at 8 to take out the trash" came as a
        # timer called "take out the trash", which rang and said nothing of it.
        reminder, name = name, ""
    # What the user calls it, as well as what the model made of it: "set an alarm for
    # 8" came with the name "alarm", and was a timer called that. An alarm with
    # something to do ("and turn on the bedroom lights") is still an alarm: it rings.
    # Said with other times, it is the one at the hour said nearest the word.
    hours_said, clock = alarm_hours(heard), CLOCK.match(at)
    alarm = bool(ALARM.search(name)) or bool(ALARM.search(heard)) and (
        int(clock[1]) % 12 in hours_said if hours_said is not None and clock
        else not TIMER.search(heard))
    # A timer named, and asked for as one, is still a timer with something to do: it
    # rings. "A pasta timer for ten minutes, and turn off the kitchen lights then" was
    # a command, done without a word, and nobody was told the pasta was ready. Not a
    # bare "set a timer to turn off the lights": that is the lights going out.
    named_timer = bool(command and (name or CALLED.search(heard)) and TIMER.search(heard))
    # A reminder with a command of its own is still a reminder, said as it does it, as an
    # alarm is: "turn off the lights at 6 and remind me then to call mom", in one call,
    # was a command done without a word, and the reminder never said.
    kind = ("reminder" if reminder and not command
            else "alarm" if alarm
            else "timer" if named_timer
            else "reminder" if reminder else "command" if command
            else "timer" if name or not at else "alarm")
    now = ""
    if kind == "alarm" and command and done_now(heard):
        now, command = command, ""
    if called := CALLED.search(heard):
        # The name the user gave, not the model's version of it, nor none: "call it a
        # wake up alarm" came with no name, and the alarm was named after its command.
        name = called[1]
    if kind == "alarm":
        # "daily alarm", "recurring alarm": what it is and when it comes back, again.
        # And its days, unless the user named it so.
        name = ALARMS.sub(" ", name)
        name = " ".join(AGAIN.sub(" ", name if called else DAY_WORDS.sub(" ", name)).split())
    elif kind == "timer":
        name = " ".join(TIMERS.sub(" ", name).split())  # "Kitchen timer" is "Kitchen"
    if not called:
        name = NEW.sub("", name).strip()
        if does_and_when(name, passed):  # what it was passed to do, done with or not
            name = ""
    if at and not called and when_only(name):
        name = ""  # its time is said with it already: "the for 12 midnight alarm"
    return Asked(kind, at, length, days, on, weekly, asked, name, reminder,
                 command, bool(called), no_command, not_again, now)


# One that is set, or several, as they are spoken of: "the 7 o'clock alarm", "my alarm in the
# kids room", "all the timers in the kitchen", "the bedroom one". Not past another "the":
# "turn on the bedroom lights. The kids one".
_SPOKEN_OF = re.compile(
    r"\b(?:the|my|our|his|her|their|that|this|all|both|every)\s+"
    r"(?:(?!(?:the|my|our|his|her|their|that|this|and)\b)[\w':-]+\s+){0,6}?"
    rf"(?:(?:{_KIND_WORD})s?|ones?)\b"
    r"(?:\s+(?:in|from|of)\s+(?:(?:the|my|our)\s+)?[\w'-]+(?:\s+(?:room|\d+)\b)?)?", re.IGNORECASE)
# What asks for one more, and not for one set already to be changed.
_ONE_MORE = re.compile(r"\b(?:(?:an?|another|new)\s+(?:(?!(?:and|the|my)\b)[\w':-]+\s+){0,5}?"
                       r"(?:alarm|reminder|one)|set\s+one|wake\s+(?:me|us)|remind\s+(?:me|us))\b",
                       re.IGNORECASE)
# What gives one a name: "call it", "rename", "should be named", "change its name to".
_NAMES = re.compile(r"\b(?:re-?)?(?:call(?:ed)?|name[ds]?|titled?|label(?:l?ed)?)\b", re.IGNORECASE)
_AS_WELL = re.compile(r"\b(?:too|also|as well|add)\b", re.IGNORECASE)
_NOT_AGAIN = re.compile(r"\b(?:once|one time|only|(?:not|stop|don't|no longer)\s+"
                        r"(?:repeat|recur|com)\w*)\b", re.IGNORECASE)


def spoken_of(heard: str) -> str:
    """The words in which the user spoke of those that are set: "the 7 o'clock alarm"."""
    return " ".join(m[0] for m in _SPOKEN_OF.finditer(heard))


def one_more(heard: str) -> bool:
    """Whether the user asked for a new one: "set an alarm for 7", "wake me at 7"."""
    return bool(_ONE_MORE.search(heard))


def rooms_named(text: str, rooms: set[str]) -> tuple[set[str], str]:
    """The `rooms` named in `text`, and `text` without them: "the 7 o'clock alarm in the kids
    room" is the Kids Room's. "Bedroom" is not said in "bedroom 2", but it is in "the
    bedroom 7 o'clock alarm"."""
    found = set()
    for room in sorted(rooms, key=len, reverse=True):
        words = [re.escape(w) for w in re.findall(r"\w+", room.lower())]
        if not words:
            continue
        if len(words) > 1 and words[-1] == "room":  # "the kids alarm"
            words[-1:] = []
            end = r"(?:'?s)?(?:\W*room)?"
        else:
            end = r"(?:'s)?"
        said = re.compile(r"(?:\b(?:in|from|of)\s+(?:(?:the|my|our)\s+)?)?\b" + r"\W*".join(words)
                          + end + r"\b(?!\s+\d+\b(?!\s*(?:o'?clock|[ap]\.?m|[:.]\d)))",
                          re.IGNORECASE)
        text, n = said.subn(" ", text)
        if n:
            found.add(room)
    return found, tidy(text)


def new_name(name: str, heard: str) -> str:
    """The `name` the model gives one that is set, or "" if the user gave it none: only what
    they said, and said as a name. The model gave "8 o'clock alarm" for "change the 7 o'clock
    alarm to 8", which then rang at 7 as before, by that name."""
    name = tidy(name).strip(" \"'“”.")
    if heard and not (_NAMES.search(heard) and name_said(name, heard)):
        return ""
    return name


def new_command(command: str, heard: str) -> str:
    """What one that is set is to do from now on, as the model passes it on, or "" if the
    user said no such thing (`read_call`)."""
    command = tidy(CALLED.sub(" ", tidy(command))).strip(" ,.")
    command = re.sub(r"^(?:and|then|to)\s+", "", command, flags=re.IGNORECASE)
    return "" if made_up(command, heard) or ITSELF.search(command) else command


def new_days(repeat: str, heard: str, old: list[int]) -> list[int] | None:
    """The days one that is set, for the `old` ones, is to come back on from now on: [] for
    once, and None for as it is, where the user said nothing of it."""
    if not tidy(repeat):
        return None
    if not (days := repeat_days(repeat)):
        return [] if not heard or _NOT_AGAIN.search(heard) else None
    if not heard:
        return days
    if not AGAIN.search(heard) and not day_names(heard, whole=True):
        return None
    # "Make it recurring" is every day, whatever the model guessed.
    plain = repeats_said(heard) == EVERY_DAY and not (
        day_names(heard, whole=True) or re.search(r"week ?(day|end)|work ?day", heard,
                                                   re.IGNORECASE))
    # "On weekends too" came as "weekends", and the weekdays were gone.
    return EVERY_DAY if plain else sorted({*old, *days}) if _AS_WELL.search(heard) else days


def new_time(at: str, heard: str, old: datetime, days: list[int], now: datetime,
             clock: int = 24) -> datetime:
    """When one due at `old` rings next once it is set for `at`: a time ("8"), a day
    ("Friday", "tomorrow"), or both; what is not given stays as it was. It stays in its half
    of the day, unless the user said another: the 7 pm alarm changed "to 8" is at 20:00."""
    on, words = day_names(at), re.findall(r"[^\s,]+", at.lower())
    time = " ".join(w for w in words if not day_names(w) and w not in WHEN)
    hour, minute = old.hour, old.minute
    if time:
        _, hours, minute = hours_meant(time, heard, clock=12)
        if len(hours) > 1 and clock == 24 and re.match(r"0\d", time) and old.hour < 12:
            hours = hours[:1]
        hour = next((h for h in hours if (h >= 12) == (old.hour >= 12)), hours[0])
    day = tomorrow(now) if "tomorrow" in words else (
        now.date() if on or days or {"today", "tonight"} & set(words) else old.date())
    return on_days(datetime(day.year, day.month, day.day, hour, minute), days or on, now)


def kinds_in(text: str) -> set[str]:
    """The kinds of timer `text` names: "alarm", "timer", "reminder"."""
    return {_KINDS[m[1].lower()] for m in _KIND.finditer(text)}


def of_kinds(timers: Sequence[Timer], kinds: set[str]) -> list[Timer]:
    """Those of the `kinds`, or all if none is given. The commands set for later are timers."""
    return [t for t in timers
            if not kinds or t.kind in kinds or "timer" in kinds and t.kind == "command"]


def all_said(heard: str) -> tuple[str, set[str], str]:
    """What the user said is all to be cancelled ("all my alarms"), in the words `which`
    reads, or "" if they said it of none; the kinds that is of, or else those they named at
    all; and what is to be kept ("except the 8 o'clock one"), or "". The model passes on a
    bare "all" for it, and "cancel all my alarms" took the timers and reminders as well."""
    apart = _EXCEPT.search(heard)
    before = heard[:apart.start()] if apart else heard
    found = _ALL_OF.search(before)
    return (_tidied(found[0]) if found else "", kinds_in(found[0] if found else before),
            _tidied(heard[apart.end():]) if apart else "")


def _tidied(text: str) -> str:
    return tidy(_AROUND.sub(" ", _KIND.sub(lambda m: _KINDS[m[1].lower()] + m[2], text)))


def names_none(name: str) -> bool:
    """Whether what the model gave says no more than the kind: "all", "alarms", ""."""
    return not squash(re.sub(r"\b(?:all|both|everything|every|the|my)\b", " ",
                             _KIND.sub(" ", _AROUND.sub(" ", name)), flags=re.IGNORECASE))


def which(said: str, timers: Sequence[Timer], every: bool = False) -> list[Timer]:
    """The `timers` `said` names, as the model passes on what the user said: by name,
    or by what it is, its time of day and the days it rings on ("the 8 o'clock alarm",
    "alarm, at 08:00" from the list, "the weekday alarm", "the Sunday reminder"). Two
    alarms both called "alarm" were told apart by nothing, and neither could be
    cancelled. With `every`, all of those it names ("all the timers")."""
    # Its name as it is, first: "alarm" is the one with no name, not every alarm.
    bare = squash(re.sub(r"^(the|my)\s+", "", said.lower()))
    if len(exact := [t for t in timers if bare in (squash(t.title()), squash(t.label()))]) == 1:
        return exact
    found = list(timers)
    words = said.lower()
    # What it is, if any is: "the lights timer" may be a command.
    kinds = {k for k in ("alarm", "timer", "reminder") if re.search(rf"\b{k}s?\b", words)}
    of_kind = [t for t in found if t.kind in kinds
               or every and "timer" in kinds and t.kind == "command"]
    # One that is not of the kind named may still be the one meant ("the lights timer"
    # is a command), but not all of them: "cancel all the timers" with none set took
    # every alarm and reminder there was. All timers are the commands set for later too.
    found = of_kind if every and kinds else of_kind or found
    if clock := next((m for m in HOUR.finditer(words) if m[1] or m[3] or m[5]
                      or not m[2].isalpha()), None):
        hour = int(clock[2]) if clock[2].isdigit() else NUMBERS[clock[2]]
        half = re.match(r"\s*([ap])", clock[5] or "")
        # "21:00", and "09:00" as the list gives it, are of the 24 hours: one of them.
        whole = hour > 12 or clock[2].startswith("0")
        # By the clock it was set for (`Timer.clock`), not when it is due: "the 2:30 alarm"
        # was none on the night it rang at 03:30.
        found = [t for t in found if not t.length and (
            (set_for := tuple(map(int, t.clock().split(":"))))[0] % 12 == hour % 12
            and set_for[1] == int(clock[4] or 0)
            and (not whole or set_for[0] == hour)
            and (not half or (set_for[0] >= 12) == (half[1] == "p")))]
    # Or the days it is for, said of it: "the weekday alarm", "the workday one".
    of_days = sorted({*(WEEKDAYS if re.search(r"\b(week ?days?|work ?days?)\b", words)
                        else []),
                      *(WEEKENDS if re.search(r"\bweek ?ends?\b", words) else [])})
    if days := repeats_said(words) or of_days:
        found = [t for t in found if t.days == days]
    elif on := day_names(words, whole=True):
        # Or a day it rings on, once or not: "the Sunday reminder" was none that was set,
        # as one that rings once has no days, and its day was taken for its name.
        found = [t for t in found
                 if set(on) & set(t.days or [datetime.fromtimestamp(t.due).weekday()])]
    # What is left of it is a name: "the wake up alarm", "pasta". Not the day said of it:
    # "tomorrow's alarm" is the one that rings tomorrow, and was none that was set.
    rest = HOUR.sub(" ", re.sub(
        r"\b(all|both|every(thing)?|the|a|an|my|at|for|on|set|alarms?|timers?|reminders?|"
        r"one|called|named|call(ed)? it|name(d)? it|this|coming|"
        r"o'?clock|[ap]\.?m\.?|every|each|daily|recurring|week ?days?|week ?ends?|"
        rf"work ?days?|day|{WEEKDAY}s?)\b",
        " ", without_days(words)))
    if rest := squash(rest):
        named = [t for t in found if rest in squash(t.label())]
        fuzzy = match_name(said, found, lambda t: t.label())
        found = named or ([fuzzy] if fuzzy else [])
    return found
