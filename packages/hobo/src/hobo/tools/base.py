"""Tool definition shared by all home-control integrations."""

from __future__ import annotations

import difflib
import re
from collections.abc import Awaitable, Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass

from ..words import NUMBER_WORDS, squash


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict  # JSON schema for the arguments
    handler: Callable[..., Awaitable[str]]
    # Its result is the reply, in words fit to be spoken: when it is the one thing a
    # command asked for, it is said as it is, and while it is being made (`say`). The
    # LLM is then not asked to put it in its own words, which took a second more.
    speaks: bool = False
    # It changes something now, in the home or beyond it: the lights, the music, a message,
    # the calendar. Not called in a turn that asks only for an alarm that does it as it
    # rings (`Assistant._run_tool`): the model did it now as well.
    acts: bool = False

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


# What the user actually said this turn, for tools that must not rely on the
# LLM's paraphrase of it.
utterance: ContextVar[str] = ContextVar("utterance", default="")
# Which bindle the user is talking to, for tools whose effect comes back to it later:
# a timer is said to have run out where it was set.
asker: ContextVar[str] = ContextVar("asker", default="")
# The room that bindle is in, if it has said (`[bindle] room`): what is asked for with
# no room named is meant for there.
here: ContextVar[str] = ContextVar("here", default="")
# The reply before this turn, as it was given (the plain one in rude mode): what "send that
# to my phone" sends. The model copying it into an argument took a second or more, and put
# it in its own words.
answered: ContextVar[str] = ContextVar("answered", default="")
# The tools called so far this turn, by name, each added as it starts: "look up Africa and
# send it to my phone" means what was found, not the reply before (`answered`).
called: ContextVar[list[str] | None] = ContextVar("called", default=None)
# This bindle's turns, counted, for a tool to tell what it did in the turn before from what
# it did earlier: the page sent with "send that to my phone" is the one just read.
turn_number: ContextVar[int] = ContextVar("turn_number", default=0)
# A picture the user sent with what they said (from the Telegram chat): what `look` looks
# at, in place of a camera's, and what a plain question with it is taken to be about.
shown: ContextVar[bytes] = ContextVar("shown", default=b"")
# Set while a tool that `speaks` runs as the one thing asked for: give it the result
# piece by piece as it is made, and it is spoken then, before the tool has returned.
say: ContextVar[Callable[[str], None] | None] = ContextVar("say", default=None)


def cap(text: str, limit: int) -> str:
    """`text` cut to `limit` characters at most: at the end of a sentence past half of it,
    so the model is not handed half of one, else at a word's end, with "..." to say it
    goes on. The calendar's notes and what is read from the internet each had their own."""
    if len(text) <= limit:
        return text
    cut = text[:limit - 4]
    end = max(cut.rfind(". "), cut.rfind(".\n"))
    if end > limit // 2:
        return cut[:end + 1]
    return (cut.rsplit(" ", 1)[0] if " " in cut else cut).rstrip() + " ..."


def reason(e: BaseException) -> str:
    """What a failure says of itself, or its kind where it says nothing: a timeout and many
    connection errors have no words, and "could not connect ()" said nothing."""
    return str(e) or type(e).__name__


class ToolError(Exception):
    """A failure the LLM should hear about and explain to the user.

    `final` means there is nothing sensible to try instead: the LLM gets no
    further tool calls this turn, so it cannot improvise a different action.
    """

    def __init__(self, message: str, final: bool = False) -> None:
        super().__init__(message)
        self.final = final


def whole_number(value, what: str) -> int | None:
    """A number the model gave, which it writes as 10, "10", "+10", "10%" or 10.0 as it
    pleases, or None for none. Anything else is said to the model, not met later as a
    TypeError far from where it came in."""
    if value is None or value == "":
        return None
    if not isinstance(value, bool):
        try:
            return round(float(str(value).strip().removesuffix("%")))
        except (ValueError, OverflowError):
            pass
    raise ToolError(f"{what} must be a number, not {value!r}.")


def _norm(s: str) -> str:
    s = re.sub(r"\b(the|lights?|lamps?|speakers?|room)\b", " ", s.lower())
    return re.sub(r"[^a-z0-9åäö]+", " ", s).strip()


def significant(s: str) -> str:
    """The words of a name that tell it apart: no 'the', 'lights' or 'room'."""
    return _norm(s)


def _numbers(s: str) -> list[str]:
    return sorted(NUMBER_WORDS.get(w, w) for w in s.split() if w.isdigit() or w in NUMBER_WORDS)


def match_name[T](
    query: str, items: Iterable[T], name: Callable[[T], str], fuzzy: bool = True,
    rooms: bool = False,
) -> T | None:
    """Find the item whose name best matches what was said.

    Speech recognition and the LLM both vary wording ("the living room lights",
    "livingroom"), so compare on a normalized form and, if `fuzzy`, allow a close match.

    `rooms`: the names are of rooms, which a number tells apart. With no speaker in the
    bedroom, its music started in "Bedroom 2". Not of all names: "my summer playlist" is
    "Summer 2026".
    """
    items = list(items)
    # The name as written, spaces and punctuation aside: "tvroom", "bed room".
    for item in items:
        if squash(name(item)) == squash(query):
            return item
    q = _norm(query) or query.lower().strip()
    by_norm: dict[str, T] = {}
    for item in items:
        by_norm.setdefault(_norm(name(item)) or name(item).lower(), item)
    if q in by_norm:
        return by_norm[q]
    squashed = {k.replace(" ", ""): v for k, v in by_norm.items()}
    if q.replace(" ", "") in squashed:
        return squashed[q.replace(" ", "")]
    # Same words in another order, or only some of them ("swiss jazz"), if unambiguous.
    words = set(q.split())
    subset = [v for k, v in by_norm.items() if words and words <= set(k.split())
              and (not rooms or _numbers(k) == _numbers(q))]
    if len(subset) == 1:
        return subset[0]
    if not fuzzy:
        return None
    close = difflib.get_close_matches(q, by_norm.keys(), n=max(1, len(by_norm)), cutoff=0.75)
    # A number tells names apart: "bedroom 2" is close to "bedroom" in spelling, but it is
    # another room, and one that may only be missing from this system.
    close = [c for c in close if _numbers(c) == _numbers(q)]
    return by_norm[close[0]] if close else None
