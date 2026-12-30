"""The words every rule about what was said is made of, in one place: how what was said is
made plain to compare, the days of the week, and numbers said as words. The rules
themselves are each where they are used: `heard` (stop, no, look...), `timer_words`,
`day_words` and `tools/sonos_words`. Each had its own copy of these, and the copies had
begun to differ: two tables of numbers, the weekdays written out six times, and a name
compared by letters in one place and by letters that left out "å" in another."""

from __future__ import annotations

import re

# The days of the week, Monday first, as `datetime.weekday()` counts them.
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
# A weekday's name in a pattern: add `s?` for "on Mondays" too, or `s` for that alone.
WEEKDAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"

# Numbers said as words, as Whisper writes them: "at seven", on a 24-hour clock "at
# nineteen" and "twenty-one".
NUMBERS = {word: n for n, word in enumerate(
    ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
     "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
     "nineteen", "twenty"], 1)} | {
    f"twenty{between}{word}": 20 + n for n, word in enumerate(("one", "two", "three"), 1)
    for between in ("-", " ")}
# A number in a name, as it may be said: "Bedroom 2" and "bedroom two" are one room. One
# word each, as a name is compared word by word.
NUMBER_WORDS = {word: str(n) for word, n in NUMBERS.items() if word.isalpha()}

_ONES = ("zero", *list(NUMBERS)[:19])  # to nineteen
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")


def in_words(n: int) -> str:
    """A number from 0 to 99 as it is said: "seven", "twenty-one", "forty-five", for the
    voice, which reads "21:05" as "twenty one zero five"."""
    if n < 20:
        return _ONES[n]
    tens, ones = divmod(n, 10)
    return _TENS[tens] + (f"-{_ONES[ones]}" if ones else "")


def straight(text: str) -> str:
    """`text` with the quotes and apostrophes a phone types made the plain ones, as Whisper
    writes them and every rule has them: "What\u2019s my day like?", sent from an iPhone, was
    no question about the day to any of them."""
    return text.translate(_QUOTES)


_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u02bc": "'",
                         "\u201c": '"', "\u201d": '"', "\u201e": '"'})


def squash(s: str) -> str:
    """`s` as letters and digits alone, for comparing what was said with a name however
    it was spaced or written: "Living-room" is "livingroom", "Kök" is "kök"."""
    return re.sub(r"[\W_]", "", s.lower())


def plain(text: str) -> str:
    """What was said as bare words, without numbers, for the rules of `heard`: "Don't,
    Hobo!" is "dont hobo". Not `squash`, which keeps the numbers and the spaces out: these
    rules go word by word, and a number is no word of theirs."""
    return " ".join(re.sub(r"[^a-z ]", " ", text.lower().replace("'", "")).split())
