"""Turns of the protocol, step by step, as a bindle is to take them: what Hobo sends, and
what the bindle does and sends back. Both bindles run every one, the Python bindle in
`packages/bindle/tests/test_bindle_cases.py` and the firmware under QEMU in
`firmware/tests/test_firmware.py`. Kept in step by hand, the two once had the same bug, an
`idle` lost on a reply held as it played out, and neither test saw it.

A case begins with the bindle idle and connected, and ends with it idle again. Its steps
are taken one after another. What the bindle does is looked for in order: `Becomes` is
the next state it comes to, and `Sends` the next message of its kind that has those
fields, after any looked for before. `Shows` is the lights of a board, which the Python
bindle has none of: it skips them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import Msg

RATE = 24000  # of the speech in these cases
PIECE_SECONDS = 0.1  # what Hobo sends at a time (SPEAK_CHUNK_MS in Hobo's pipeline.py)


class _Placeholder:
    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return self.name


# In a field of what Hobo sends: the number of the bindle's last `wake`, or of the one
# before it, as what is left of a turn the wake word cut off is marked.
TURN = _Placeholder("TURN")
TURN_BEFORE = _Placeholder("TURN_BEFORE")
# In a field of what the bindle sends: not there at all.
ABSENT = _Placeholder("ABSENT")


@dataclass(frozen=True)
class Wake:
    """The wake word is heard, and a command after it; the bindle sends `wake` with
    `fields`, and its `turn` is the case's TURN from then on."""

    fields: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Hobo:
    """Hobo sends this message."""

    kind: Msg
    fields: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Speech:
    """Hobo sends this many seconds of speech at RATE, in pieces of PIECE_SECONDS, at
    once: as it does a reply that is made faster than it is said."""

    seconds: float


@dataclass(frozen=True)
class Becomes:
    """The next state the bindle comes to is this: `client.State`'s value, and what
    `bindle.c` logs."""

    state: str


@dataclass(frozen=True)
class Shows:
    """A board's lights come to show this (`lights.c`'s names)."""

    lights: str


@dataclass(frozen=True)
class Sends:
    """The bindle sends this message, with each of `fields` equal to its value, or true
    of it where that is a function; a `wake` it sends sets the case's TURN."""

    kind: Msg
    fields: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Wait:
    """Nothing for this many seconds: the bindle plays on meanwhile."""

    seconds: float


Step = Wake | Hobo | Speech | Becomes | Shows | Sends | Wait


@dataclass(frozen=True)
class Case:
    name: str
    steps: tuple[Step, ...]


def hobo(kind: Msg, **fields) -> Hobo:
    return Hobo(kind, fields)


def sends(kind: Msg, **fields) -> Sends:
    return Sends(kind, fields)


def between(low: float, high: float) -> Callable[[Any], bool]:
    def within(value: Any) -> bool:
        return isinstance(value, (int, float)) and low <= value <= high

    within.__qualname__ = f"between({low}, {high})"
    return within


def resolved(fields: dict, turns: list[int]) -> dict:
    """`fields` with TURN and TURN_BEFORE as the bindle's last wake and the one before."""
    numbers = {TURN: turns[-1] if turns else None,
               TURN_BEFORE: turns[-2] if len(turns) > 1 else None}
    return {name: numbers.get(value, value) if isinstance(value, _Placeholder) else value
            for name, value in fields.items()}


def matches(wanted: dict, got: dict, turns: list[int]) -> bool:
    """Whether a message the bindle sent, `got`, has what `wanted` asks of it."""
    for name, value in wanted.items():
        if value is ABSENT:
            if name in got:
                return False
        elif callable(value) and not isinstance(value, _Placeholder):
            if name not in got or not value(got[name]):
                return False
        elif got.get(name, ABSENT) != resolved({name: value}, turns)[name]:
            return False
    return True


def _replying(*, listen: bool = False, asked: bool = False, seconds: float = 0.3) -> tuple:
    """What Hobo sends for a command it answers in `seconds` of speech."""
    end = {"listen": listen, **({"asked": True} if asked else {})}
    return (hobo(Msg.LISTENING_END, turn=TURN), hobo(Msg.TRANSCRIPT, text="lights off", turn=TURN),
            hobo(Msg.SPEAK_START, rate=RATE, turn=TURN), Speech(seconds),
            hobo(Msg.SPEAK_END, turn=TURN, **end))


_HEARD = (Wake(), Becomes("listening"))
# The model server is down: Hobo says so in its own voice, after the `error`.
_BROKE_OFF = (
    *_HEARD, hobo(Msg.LISTENING_END, turn=TURN),
    hobo(Msg.TRANSCRIPT, text="lights off", turn=TURN),
    hobo(Msg.ERROR, message="Something went wrong.", turn=TURN),
    hobo(Msg.SPEAK_START, rate=RATE, turn=TURN), Speech(0.3),
    hobo(Msg.SPEAK_END, listen=False, failed=True, turn=TURN),
    Becomes("waiting"), Becomes("speaking"), Shows("trouble"),
    sends(Msg.PLAYED, done=True, turn=TURN),
    Becomes("idle"),
)
_UNASKED = (
    hobo(Msg.SPEAK_START, rate=RATE), Speech(0.5), hobo(Msg.SPEAK_END, listen=False),
    Becomes("speaking"),
    sends(Msg.PLAYED, done=True, turn=ABSENT),  # no turn: it answers none
    Becomes("idle"),
)

CASES = (
    Case("a command answered", (
        *_HEARD, *_replying(),
        Becomes("waiting"), Becomes("speaking"),
        # Played out, it says so, for the turn the reply was for.
        sends(Msg.PLAYED, done=True, left=0, turn=TURN),
        Becomes("idle"), Shows("idle"),
    )),
    Case("how far it has come is said as it plays", (
        *_HEARD, *_replying(seconds=1.5),
        Becomes("waiting"), Becomes("speaking"),
        sends(Msg.PLAYED, left=between(0.05, 1.45), turn=TURN, done=ABSENT),
        sends(Msg.PLAYED, done=True, left=0, turn=TURN),
        Becomes("idle"),
    )),
    Case("a question is answered without the wake word", (
        *_HEARD, *_replying(listen=True, asked=True),
        Becomes("waiting"), Becomes("speaking"),
        sends(Msg.PLAYED, done=True, turn=TURN),  # before it listens on
        sends(Msg.WAKE, follow_up=True),
        Becomes("listening"), Shows("answer"),
        # Nothing said: the turn is over.
        hobo(Msg.IDLE, turn=TURN),
        Becomes("idle"),
    )),
    Case("a turn that broke off says so", _BROKE_OFF),
    # As a bindle whose name a newer connection has taken is answered (`server._replaced`):
    # the turn is over at once, and failed.
    Case("a command refused is over, and failed", (
        *_HEARD,
        hobo(Msg.ERROR, message="another bindle connected as 'kitchen': give each its own id",
             turn=TURN),
        hobo(Msg.IDLE, turn=TURN),
        Becomes("idle"), Shows("trouble"),
    )),
    Case("what is said unasked", _UNASKED),
    # Said to have failed once, not again at the end of what is said unasked after it, which
    # answers no command: a board did, amber, after a timer that rang well.
    Case("what is said unasked after a turn that broke off", (*_BROKE_OFF, *_UNASKED)),
    Case("what is said unasked is stopped once it is not to be said", (
        # An alarm cancelled from another room as it rings: quiet at once.
        hobo(Msg.SPEAK_START, rate=RATE), Speech(3.0),
        Becomes("speaking"),
        hobo(Msg.STOP, listen=False),
        Becomes("idle"),
    )),
    Case("a reply held and played on", (
        *_HEARD, hobo(Msg.LISTENING_END, turn=TURN),
        hobo(Msg.SPEAK_START, rate=RATE, turn=TURN), Speech(2.0),
        Becomes("waiting"), Becomes("speaking"),
        hobo(Msg.PAUSE, turn=TURN), Shows("held"),
        Wait(0.5),
        hobo(Msg.RESUME, turn=TURN), Shows("speaking"),
        hobo(Msg.SPEAK_END, listen=False, turn=TURN),
        sends(Msg.PLAYED, done=True, turn=TURN),
        Becomes("idle"),
    )),
    Case("an idle ends a hold on a reply that has ended", (
        *_HEARD, *_replying(seconds=1.5),
        Becomes("waiting"), Becomes("speaking"),
        # Held as it plays out, after its speak_end: then the turn is over. Neither bindle
        # let go of the hold then, and waited for ever for the reply to play out.
        hobo(Msg.PAUSE, turn=TURN), Shows("held"),
        hobo(Msg.IDLE, turn=TURN),
        sends(Msg.PLAYED, done=True, turn=TURN),
        Becomes("idle"),
    )),
    Case("a stop that wants more said listens on", (
        *_HEARD, hobo(Msg.LISTENING_END, turn=TURN),
        hobo(Msg.SPEAK_START, rate=RATE, turn=TURN), Speech(2.0),
        Becomes("waiting"), Becomes("speaking"),
        hobo(Msg.STOP, listen=True, turn=TURN),
        sends(Msg.WAKE, follow_up=True),
        Becomes("listening"), Shows("listening"),
        hobo(Msg.IDLE, turn=TURN),
        Becomes("idle"),
    )),
    Case("a stop that wants more said after a question listens for its answer", (
        # Stopped as the question plays out: Hobo takes what follows as its answer
        # (`Session.on_wake`), and the dashboard shows that. A board showed a command.
        *_HEARD, *_replying(listen=True, asked=True, seconds=2.0),
        Becomes("waiting"), Becomes("speaking"),
        hobo(Msg.STOP, listen=True, turn=TURN),
        sends(Msg.WAKE, follow_up=True),
        Becomes("listening"), Shows("answer"),
        hobo(Msg.IDLE, turn=TURN),
        Becomes("idle"),
    )),
    # Read alike by both, as a board's cJSON reads them: `listen` is true or it is not, and
    # 1 is not; a rate is one a board can play, at least a sample in each 40 ms it plays in
    # (`LEAST_RATE`), or the reply is not played and the turn goes on. The Python bindle
    # listened on at 1, and played what a board would not.
    Case("a stop whose listen is not true does not listen on", (
        *_HEARD, hobo(Msg.LISTENING_END, turn=TURN),
        hobo(Msg.SPEAK_START, rate=RATE, turn=TURN), Speech(2.0),
        Becomes("waiting"), Becomes("speaking"),
        hobo(Msg.STOP, listen=1, turn=TURN),
        Becomes("idle"),
    )),
    Case("a reply at a rate too low to be played is not, and the turn goes on", (
        *_HEARD, hobo(Msg.LISTENING_END, turn=TURN),
        hobo(Msg.SPEAK_START, rate=10, turn=TURN), Speech(0.3),
        hobo(Msg.SPEAK_END, listen=1, turn=TURN),
        Becomes("waiting"), Becomes("speaking"),
        sends(Msg.PLAYED, done=True, turn=TURN),
        Becomes("idle"),
    )),
    Case("the wake word over a reply is a new command", (
        *_HEARD, hobo(Msg.LISTENING_END, turn=TURN),
        hobo(Msg.SPEAK_START, rate=RATE, turn=TURN), Speech(3.0),
        Becomes("waiting"), Becomes("speaking"),
        Wake({"interrupted": True}),
        Becomes("listening"),
        # What is left of the turn it cut off is dropped, its end too.
        hobo(Msg.SPEAK_END, listen=True, turn=TURN_BEFORE),
        hobo(Msg.LISTENING_END, turn=TURN), Becomes("waiting"),
        hobo(Msg.IDLE, turn=TURN),
        Becomes("idle"),
    )),
    Case("a reply that comes as the bindle listens is not played", (
        *_HEARD,
        # What Hobo had sent of a reply before it heard the new command.
        hobo(Msg.SPEAK_START, rate=RATE), Speech(0.3),
        hobo(Msg.LISTENING_END, turn=TURN), Becomes("waiting"),
        hobo(Msg.IDLE, turn=TURN),
        Becomes("idle"),
    )),
)
