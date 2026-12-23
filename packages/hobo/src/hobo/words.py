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


def squash(s: str) -> str:
    """`s` as letters and digits alone, for comparing what was said with a name however
    it was spaced or written: "Living-room" is "livingroom", "Kök" is "kök"."""
    return re.sub(r"[\W_]", "", s.lower())


def plain(text: str) -> str:
    """What was said as bare words, without numbers, for the rules of `heard`: "Don't,
    Hobo!" is "dont hobo". Not `squash`, which keeps the numbers and the spaces out: these
    rules go word by word, and a number is no word of theirs."""
    return " ".join(re.sub(r"[^a-z ]", " ", text.lower().replace("'", "")).split())
