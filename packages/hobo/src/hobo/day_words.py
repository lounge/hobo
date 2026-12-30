"""The day said: "tomorrow", "friday", "the 3rd", "next week", as the model passes it on
and as the user said it, for the calendar, the weather and timers alike. Each had read days
by a rule of its own, and "tomorrow" in the small hours was one day to an alarm and
another to the calendar.

In the small hours (before `SMALL_HOURS`), "tomorrow" is the day about to begin: at one at
night, "wake me at 7 tomorrow" is in six hours, not thirty, and "what's on tomorrow" is the
day that begins when they wake. "Today", "tonight" and "yesterday" stay the calendar's.
"""

from __future__ import annotations

import re
from contextlib import suppress
from datetime import date, datetime, timedelta

from .tools.base import ToolError
from .words import DAYS, WEEKDAY

# Before this hour "tomorrow" is the day about to begin, not the one after it.
SMALL_HOURS = 5


def tomorrow(now: datetime) -> date:
    """The day "tomorrow" means, said at `now`."""
    return now.date() + timedelta(days=0 if now.hour < SMALL_HOURS else 1)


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


_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december")
_WEEKDAYS = rf"{WEEKDAY}s?"
# The days the user may name. "Day after tomorrow" before "tomorrow", which it holds.
DAY_WORDS = re.compile(rf"\b(?:(?:next|last)\s+)?(?:day after tomorrow|tomorrow|today|tonight|"
                       rf"yesterday|{_WEEKDAYS})\b", re.IGNORECASE)
# A month's name or its short form, whole: "3 maybe" and "3 marching" were dates.
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b")
# A date as Whisper writes it: "the 3rd", "3rd of January", "January 3rd", "3 January".
_DATE_SAID = re.compile(rf"\b(?:\d{{1,2}}(?:st|nd|rd|th)(?:\s+of)?(?:\s+{_MONTH})?|"
                        rf"\d{{1,2}}\s+{_MONTH}|{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?)"
                        r"(?:,?\s+\d{4})?\b", re.IGNORECASE)  # with its year, if said
_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})")


def _month(word: str) -> int | None:
    return next((n for n, name in enumerate(_MONTHS, 1)
                 if len(word) >= 3 and name.startswith(word)), None)


def _next_dated(month: int, day: int, today: date) -> date | None:
    """The first `day` of `month` from `today` on: this year's, or a later year's. The 29th
    of February is in the next leap year: a year on from one, it is no date at all, and
    moving it so raised. None for a day the month never has (31 April)."""
    for year in range(today.year, today.year + 9):  # leap years are at most 8 apart
        with suppress(ValueError):
            if (when := date(year, month, day)) >= today:
                return when
    return None


def _next_numbered(day: int, today: date) -> date:
    """The first day numbered `day` (1 to 31) from `today` on: this month's, or the first
    later month's that has one. "The 30th" said on 31 January is 30 March: February has none,
    and it was refused."""
    year, month = today.year, today.month
    while True:  # within three months: no two months in a row are both short of a day
        with suppress(ValueError):
            if (when := date(year, month, day)) >= today:
                return when
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def in_days(text: str, now: datetime) -> tuple[date, int | None] | None:
    """The day `text` names, said at `now`, and how many it spans if more than one ("this
    week"), or None if it names no day. A date with its month over a weekday beside it:
    "Friday 2 January" is not the coming Friday if that is another."""
    today = now.date()
    if found := _ISO.search(text):
        try:
            return date(*map(int, found.groups())), None
        except ValueError:
            return None
    words = re.findall(r"[a-z]+|\d+", text.lower())
    said = " ".join(words)
    if "day after tomorrow" in said:
        return tomorrow(now) + timedelta(days=1), None
    if "tomorrow" in words:
        return tomorrow(now), None
    if "yesterday" in words:
        return today - timedelta(days=1), None
    if "today" in words or "tonight" in words or "now" in words:
        return today, None
    numbers = [int(w) for w in words if w.isdigit()]
    days = [n for n in numbers if 1 <= n <= 31]
    month = next((m for w in words if not w.isdigit() and (m := _month(w))), None)
    year = next((n for n in numbers if n > 1900), None)
    if month and days:
        if year is None:  # this year's, or next year's if it has gone by
            when = _next_dated(month, days[0], today)
            return (when, None) if when else None
        try:
            return date(year, month, days[0]), None
        except ValueError:
            return None
    weekday = day_names(" ".join(w for w in words if not w.startswith("week")))
    monday = today - timedelta(days=today.weekday())
    # "Last Friday" is the one gone by: it was answered with the coming one.
    last = "last" in words
    if re.search(r"\bweek ?ends?\b", said):
        if today.weekday() == 6:  # on a Sunday, this weekend is what is left of it
            return ((today + timedelta(days=6), 2) if "next" in words
                    else (today - timedelta(days=8), 2) if last else (today, 1))
        saturday = today + timedelta(days=5 - today.weekday())
        return saturday + timedelta(days=7 if "next" in words else -7 if last else 0), 2
    if len(weekday) == 1:
        if re.search(r"\bnext week\b", said):
            return monday + timedelta(days=7 + weekday[0]), None
        if re.search(r"\blast week\b", said):
            return monday - timedelta(days=7 - weekday[0]), None
        if last:
            return today - timedelta(days=(today.weekday() - weekday[0]) % 7 or 7), None
        ahead = (weekday[0] - today.weekday()) % 7
        if ahead == 0 and "next" in words:
            ahead = 7  # "next Friday" said on a Friday
        return today + timedelta(days=ahead), None
    if "week" in words:
        if "next" in words:
            return monday + timedelta(days=7), 7
        if last:
            return monday - timedelta(days=7), 7
        return today, 7 - today.weekday()  # what is left of this one, Sunday too
    if not days:
        return None
    # "The 3rd": this month's, or next month's if it has gone by (or the one after, for a
    # 30th that February has not).
    return _next_numbered(days[0], today), None


def without_days(text: str) -> str:
    """`text` with the days it names taken out, with an "'s" after one: what is left of
    "tomorrow's alarm" is " alarm", for what names a timer. Not every "'s": "mom's" is part
    of a reminder's name."""
    return _DATE_SAID.sub(" ", re.sub(rf"(?:{DAY_WORDS.pattern})(?:'s)?", " ", text,
                                      flags=re.IGNORECASE))


def heard(said: str, now: datetime) -> date | None:
    """The one day the user named, if they named one: "on Friday", "tomorrow", "the 3rd".
    None if they named none, or more than one ("Friday and Saturday")."""
    named = DAY_WORDS.findall(said) + _DATE_SAID.findall(said)
    week = re.search(r"\b(next|last) week\b", said, re.IGNORECASE)
    week = f" {week[1].lower()} week" if week else ""
    days = {found[0] for phrase in named if (found := in_days(phrase + week, now))}
    return days.pop() if len(days) == 1 else None


def day_said(day: str, now: datetime, said: str = "") -> tuple[date, int | None]:
    """The day `day` names as the model passed it on: "tomorrow", "friday", "2027-01-03",
    "the 3rd", "next week", with how many days it spans if more than one. `said` is what
    the user said, and wins when it names one day and the model's is another: the model
    does not know today's date, and worked one out for "friday" from the year it learnt
    in. Nor does a date it gave in the past, with no year said, mean the past."""
    today = now.date()
    found = in_days(day, now) if day.strip() else (today, None)
    if found is None:
        raise ToolError(f"'{day}' is not a day. Give it as today, tomorrow, a weekday, or a "
                        "date such as 2027-01-03.")
    when, span = found
    if span is None and (named := heard(said, now)) is not None:
        when = named
    elif when < today - timedelta(days=1) and not re.search(r"\b(19|20)\d\d\b", said) and (
            not re.search(r"\blast\b", f"{day} {said}", re.IGNORECASE)):  # "last Friday"
        when = _next_dated(when.month, when.day, today) or when
    return when, span


def day_name(day: date, today: date) -> str:
    """"Monday 22 December (tomorrow)": the year too if it is not this one."""
    name = f"{day:%A} {day.day} {day:%B}" + (f" {day.year}" if day.year != today.year else "")
    near = {-1: " (yesterday)", 0: " (today)", 1: " (tomorrow)"}.get((day - today).days, "")
    return name + near
