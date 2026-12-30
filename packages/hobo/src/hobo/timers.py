"""Timers, alarms and reminders. They are set by voice, and when one runs out Hobo says
so without having been asked, on the bindle it was set from. One set with a command
("turn off the bedroom lights in ten minutes") has that done when it runs out. Each is a
`Timer` of a `kind`, and one set for a time of day can come back on days of the week."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from datetime import time as clock_of
from pathlib import Path
from typing import TYPE_CHECKING

from .config import set_aside, write_private
from .day_words import day_name
from .day_words import heard as day_heard
from .llm import the_day_asked
from .timer_words import (
    ALARM,
    ALARMS,
    ALL_SAID,
    CANCELLING,
    EVERY,
    EVERY_DAY,
    TIMER,
    TIMERS,
    WEEKDAYS,
    WEEKENDS,
    all_said,
    clock_time,
    instant,
    kinds_in,
    name_said,
    names_none,
    new_command,
    new_days,
    new_time,
    number,
    of_kinds,
    on_days,
    one_more,
    one_time_said,
    read_call,
    rooms_named,
    spoken_of,
    tidy,
    which,
)
from .timer_words import new_name as name_given
from .tools.base import Tool, ToolError, asker, turn_number, utterance
from .words import DAYS

if TYPE_CHECKING:
    from .bindles import Bindles
    from .llm import Answer, Assistant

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
# An alarm set for before this hour is a morning's, after which the day is summed up
# (`Timers._good_morning`), with `[timers] morning_summary`.
MORNING_ENDS = 12

# Set while the command of a timer that ran out is carried out (`Timers._do`). Nothing
# can be set for later then: "start a timer for three seconds", kept as the command of
# a three second timer, set itself again every three seconds until Hobo was stopped,
# and from `timers.json` after that.
doing: ContextVar[bool] = ContextVar("doing", default=False)

# Added to the result when the model gave a command the user did not (see `set_timer`).
NOTHING_TO_DO = (". The user asked for nothing to be done when it runs out, and nothing "
                 "will be: say only that it is set")
# And when it put on an alarm what the user said as something to do now (`done_now`):
# the model mostly does that as well, and is not to do it twice.
DO_IT_NOW = (". It will not {} as it rings: the user said that as something to do now. "
             "Do it now with its own tool, unless it is done already")
# And when it made one come back that the user did not ask to.
NOT_AGAIN = ". The user did not ask for it to come back, and it will not: it is set once"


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
    # The time of day by the clock it was set for, "02:30"; "" if by how long, or if kept
    # from before this was. Not always that of `due`: on the night the clocks go forward,
    # 02:30 never comes and it rings at 03:00 (`instant`), and its next day is at 02:30.
    at: str = ""
    # The days, "2026-12-31", one that comes back is not to ring on ("no alarm tomorrow"),
    # passed over as its next day is worked out (`Timers._set_due`), and dropped once gone
    # by.
    skip: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.kind:
            self.kind = ("command" if self.command else "reminder" if self.reminder
                         else "timer" if self.name or self.length else "alarm")

    def called(self) -> str:
        """Its name, without the word for what it is: "Kitchen timer" is "Kitchen". Taken
        out as it is set, and here too for one kept from before that was not."""
        kind = {"alarm": ALARMS, "timer": TIMERS}.get(self.kind)
        return " ".join((kind.sub(" ", self.name) if kind else self.name).split())

    def title(self) -> str:
        """What it is, without when it comes back: "pasta timer", "alarm"."""
        if self.kind == "command":
            return f"'{self.command}'"
        if self.kind == "reminder":
            return f"reminder: {self.reminder}"
        if self.kind == "alarm":
            return f"{self.called()} alarm" if self.called() else "alarm"
        if self.called():
            return f"{self.called()} timer"
        return f"{_length(self.length)} timer" if self.length else "timer"

    def clock(self) -> str:
        """The time of day it is set for: "07:00". As it was set, where that is kept: one for
        02:30 rings at 03:00 on the night the clocks go forward, and is not the one for
        03:00."""
        return self.at or f"{datetime.fromtimestamp(self.due):%H:%M}"

    def again(self) -> str:
        """When it comes back, in words: "every day", "on weekdays"; "" if it does not."""
        return _days_said(self.days)

    def label(self) -> str:
        """What it is called: in a list of them, and to find the one to cancel. When it
        comes back is part of it: two alarms are told apart by that."""
        return f"{self.title()} {self.again()}" if self.days else self.title()

    def rings_on(self, day: date) -> bool:
        """Whether it is still to ring on `day`: one that rings once, if it is due then; one
        that comes back, if `day` is one of its days, from its next on, and not one it
        skips."""
        if not self.days:
            return _date(self) == day
        return (day >= _date(self) and day.weekday() in self.days
                and day.isoformat() not in self.skip)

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

    def shown(self) -> dict:
        """For the dashboard: its kind, and set by how long (counted down) or for a time of
        day (`length` 0), and when it comes back: an alarm looked like any timer. And what
        it does then, the command it runs or the words it says: a model can fill in a
        command no one asked for.

        Called beside its icon, which says what kind it is: a named alarm or timer by its
        name alone ("wake up", "pasta"), a reminder by what it reminds of ("call mom").
        "Pasta timer" and "reminder: call mom" said it twice. The model is still told them
        so (`title`): it has no icon."""
        if self.kind == "reminder":
            label = self.reminder or "reminder"
        elif self.kind in ("alarm", "timer") and self.called():
            label = self.called()
        else:
            label = self.title()
        # And the days it skips, which `due`, its next, says nothing of past the first.
        again = self.again() + "".join(
            f", not {day:%a} {day.day} {day:%b}" for day in map(date.fromisoformat, self.skip))
        return {"label": label, "kind": self.kind, "again": again,
                "length": self.length, "due": self.due, "bindle": self.bindle,
                "command": self.command,
                "says": "" if self.kind == "command" else self.announcement()}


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
                                                  timer.command, timer.kind, timer.failed,
                                                  timer.at)):
        raise TypeError(f"not words: {entry!r}")
    if timer.at:
        datetime.strptime(timer.at, "%H:%M")  # or `_again` fails on it, at every ring
    if not isinstance(timer.days, list) or not all(
            isinstance(d, int) and not isinstance(d, bool) and 0 <= d < 7 for d in timer.days):
        raise TypeError(f"not days of the week: {entry!r}")
    if not isinstance(timer.skip, list) or not all(isinstance(d, str) for d in timer.skip):
        raise TypeError(f"not days to skip: {entry!r}")
    for day in timer.skip:
        date.fromisoformat(day)  # or `shown` fails on it, and the dashboard with it
    if timer.kind not in KINDS:
        raise ValueError(f"no such kind: {entry!r}")
    return timer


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


def _date(timer: Timer):
    """The day it is due on."""
    return datetime.fromtimestamp(timer.due).date()


def _not_skipped(when: datetime, timer: Timer) -> datetime:
    """`when`, a day `timer` comes back on, or the first of its days after it that it does
    not skip."""
    while when.date().isoformat() in timer.skip:
        when = on_days(when, timer.days, when)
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


class Timers:
    """Shared by all bindles. Without a path nothing is written to disk."""

    def __init__(self, path: Path | None = None,
                 now: Callable[[], datetime] = datetime.now, clock: int = 24) -> None:
        self.path, self.now = path, now
        self.clock = clock  # 24 or 12 hours: how "at 7" is read (`clock_time`)
        self.timers: list[Timer] = []
        # Says that a timer has run out, on its bindle, or does what it was set to do.
        # False: it could not be said yet, as no bindle is connected. Set by `reach`, or
        # by a stand-in.
        self.ring: Callable[[Timer], Awaitable[bool]] | None = None
        # The bindles to ring on, and what makes an assistant to do a command, once
        # `reach` has them.
        self._sessions: Bindles = {}
        self._new_assistant: Callable[[], Assistant] | None = None
        self._changed = asyncio.Event()
        # Those that could not be rung, and when (time.monotonic()): see `RETRY_S`.
        self._unrung: dict[Timer, float] = {}
        self._connected = 0  # how many times a bindle has connected (`retry`)
        self._doing = 0  # the commands being done now, each asking the model (`busy`)
        # The day's events and the weather, said after the first alarm of a morning
        # (`_good_morning`): set from `[timers] morning_summary` by `build_engine`, and off
        # for timers of their own, as a test's are. The day each bindle was last told
        # them, and the tasks that tell them.
        self.morning_summary = False
        self._summed: dict[str, date] = {}
        self._summing: set[asyncio.Task] = set()
        # Those cancelled in a turn, by the turn (`_turn`): set again in it, one is the same
        # one set anew (`set_timer`).
        self._cancelled: tuple[tuple, list[Timer]] = ((), [])
        self._load()

    @staticmethod
    def _turn() -> tuple:
        """The turn a tool is called in: of which bindle, which of its turns, and what was
        said, as Sonos tells one by."""
        return asker.get(), turn_number.get(), utterance.get()

    def busy(self) -> bool:
        """A timer's command is being done, by the model: for `Engine.idle`, so that the
        model is not reloaded under it."""
        return self._doing > 0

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
        self._connected += 1
        self._unrung.clear()
        self._changed.set()

    def did(self, timer: Timer, failed: str, due: float | None = None) -> None:
        """Note that what `timer` was set to do has been done for the time it is `due` (now,
        if not given: it may be set for another day while it is done), and what of it could
        not be (`failed`), to be said when it rings."""
        timer.done_for, timer.failed = timer.due if due is None else due, failed
        if self.has(timer):
            self._save()

    def shown(self) -> list[dict]:
        """For the dashboard: each, the soonest first."""
        return [t.shown() for t in sorted(self.timers, key=lambda t: t.due)]

    def reach(self, sessions: Bindles,
              new_assistant: Callable[[], Assistant]) -> None:
        """Ring on the bindles connected now, by their id, as whoever has them keeps them
        (`Engine.sessions`), and carry out what a timer was set to do with an assistant
        made by `new_assistant`."""
        self._sessions, self._new_assistant = sessions, new_assistant
        self.ring = self._ring_on_bindles

    async def _ring_on_bindles(self, timer: Timer) -> bool:
        """Say that a timer has run out: on the bindle it was set from, or if that one
        is away on another, rather than not at all. False if none is connected."""
        name = timer.bindle if timer.bindle in self._sessions else next(iter(self._sessions), "")
        session = self._sessions.get(name)
        if timer.kind == "command":
            # Done whether a bindle is there or not, and without a word: the lights
            # going out says it. Only what could not be done is said.
            if (failed := await self._do_once(timer)) and session:
                await session.announce(failed, lambda: True, failed=True)
            return True
        if session is None:
            return False
        # An alarm with something to do ("and turn on the bedroom lights") does it as it
        # rings, and says after its words what could not be done. Not before a bindle is
        # there to ring on: the lights would come on with nobody woken. Once only: one that
        # could not be said is rung again, and does not do it again.
        due = timer.due
        rang: bool | None = None  # whether it was still wanted when it was first asked

        def wanted() -> bool:
            # Not one set for another day since: "no alarm today", said as it rang, moved it
            # to the next, and it rang on.
            nonlocal rang
            still = self.has(timer) and timer.due == due
            rang = still if rang is None else rang
            return still

        failed = await self._do_once(timer) if timer.command else ""
        heard = await session.announce(" ".join(filter(None, (timer.announcement(), failed))),
                                       wanted, sound=timer.sound, failed=bool(failed))
        if heard and rang is not False:  # not after one no longer wanted before it rang at all
            self._good_morning(timer, name, due)
        return heard

    def _good_morning(self, timer: Timer, bindle: str, due: float) -> None:
        """After the first alarm of a morning, `due` then, heard on `bindle`, say there what the day
        holds (`_sum_up`), in a task of its own: the alarm is over, and is set for its next
        day meanwhile. Once a morning, whichever alarm it follows: one set ten minutes after
        another is for the person who slept on."""
        when = datetime.fromtimestamp(due)
        if not self.morning_summary or timer.kind != "alarm" or when.hour >= MORNING_ENDS:
            return
        if self._summed.get(bindle) == when.date():
            return
        self._summed[bindle] = when.date()
        task = asyncio.create_task(self._sum_up(bindle))
        self._summing.add(task)
        task.add_done_callback(self._summing.discard)

    async def _sum_up(self, bindle: str) -> None:
        """Say on `bindle`, unasked, the day's events and the weather, as far as the home has
        them: an assistant of its own is asked for them (`the_day_asked`), and its reply is
        said after the chime once the bindle is free. "Stop" ends it, as it does a reply."""
        try:
            assistant = self._assistant()
            asked = the_day_asked(assistant.tools)
            if not asked:
                return  # neither a calendar nor the weather: nothing to tell of the day
            turn = await self._ask(assistant, f"Good morning! {asked}", bindle)
            session = self._sessions.get(bindle)  # the newer connection, if it came back
            if session is None or not turn.reply:
                return
            log.info("[%s] the morning summed up: %r", bindle, turn.reply)
            await session.announce(turn.reply, failed=any(not c.ok for c in turn.calls))
        except Exception:  # the model server is away, for one: the alarm has rung all the same
            log.exception("[%s] could not sum the morning up", bindle)

    async def _do_once(self, timer: Timer) -> str:
        """Carry out the command a timer was set with, if it has not been for this time it
        is due. Returns what to tell the user of what could not be done, then or before."""
        if timer.done_for != (due := timer.due):
            self.did(timer, await self._do(timer), due)
        return timer.failed

    def _assistant(self) -> Assistant:
        """An assistant made as `reach` says, for what a timer does: the bindles are rung on
        only once it has."""
        assert self._new_assistant is not None
        return self._new_assistant()

    async def _ask(self, assistant: Assistant, said: str, bindle: str) -> Answer:
        """Ask `assistant`, one of its own, `said` as if it were said on `bindle` now: it is
        no part of any bindle's conversation. "Turn off the lights in ten minutes" still
        means those of the room it was said in, which only the bindle knows: one that has
        gone leaves it unsaid."""
        # A timer set from here would be the command putting itself off for ever, so
        # `set_timer` refuses while this is on.
        on = doing.set(True)
        self._doing += 1
        try:
            session = self._sessions.get(bindle)
            if session and session.room:
                assistant.room = session.room
            return await assistant.ask(said, asker=bindle)
        finally:
            doing.reset(on)
            self._doing -= 1

    async def _do(self, timer: Timer) -> str:
        """Carry out the command a timer was set with, as if it were said now. Returns
        what to tell the user if it could not be done, and "" if it was."""
        could_not = f"I could not {timer.command}, as you asked me to do now."
        try:
            turn = await self._ask(self._assistant(), timer.command, timer.bindle)
        except Exception:  # the model server is away, for one
            log.exception("could not '%s', set for now", timer.command)
            return could_not
        done = [call.name for call in turn.calls if call.ok]
        # Nor does one that got set all the same count as the command done.
        if done and len(done) == len(turn.calls) and "set_timer" not in done:
            log.info("did '%s', set for now -> %s | %r", timer.command, done, turn.reply)
            return ""
        log.warning("could not '%s', set for now: %r", timer.command, turn.reply)
        return could_not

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
                                            f"{timer.clock()}, and it is too late now.")
                    ringing[timer] = task = asyncio.create_task(self._ring(timer))

                    def rung(_, timer=timer) -> None:
                        ringing.pop(timer, None)
                        # Looked at again once it is over: one that could not be rung is
                        # still due, to be tried again when `_ring` says. With nothing
                        # else set, it waited for whatever came next to wake this.
                        self._changed.set()

                    task.add_done_callback(rung)
                now = self.now().timestamp()
                ahead = [t.due - now for t in self.timers if t.due > now]
                ahead += [w for t in self._unrung if (w := self._waits(t)) and self.has(t)]
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._changed.wait(),
                                           min(*ahead, LOOK_EVERY_S) if ahead else None)
        finally:
            for task in [*ringing.values(), *self._summing]:
                task.cancel()

    async def _ring(self, timer: Timer) -> None:
        # One that cannot be rung stays, and is tried again when a bindle connects, or a
        # while later (`RETRY_S`): a timer is not lost to a bindle that was away when it
        # ran out.
        if not self.has(timer):
            return
        connected, due = self._connected, timer.due
        if not await self._rang(timer):
            # Not if a bindle connected as it was rung, as one does that comes back in
            # place of the connection it was rung on (`Session.close`): tried again on that
            # one at once, and not a minute later.
            if self._connected == connected:
                self._unrung[timer] = time.monotonic()
            return
        self._unrung.pop(timer, None)
        # Not one set for another day as it rang: taken on from there, the day it was moved
        # to was passed over, and "no alarm today" cost the next day's alarm as well.
        if self.has(timer) and timer.due == due:
            if timer.days:
                self._again(timer)
            else:
                self.timers.remove(timer)
                self._save()

    def _again(self, timer: Timer) -> None:
        """Set a repeating one for its next day, once it has rung or was missed."""
        self._set_due(timer, self.now())

    def _set_due(self, timer: Timer, after: datetime) -> None:
        """Set a repeating one for the first of its days after `after` and its last, and not
        one it skips, at the same time by the clock: the time it was set for, not the one it
        last rang at. On the night the clocks go forward 02:30 never comes, and it rings at
        03:00 (`instant`); taken from that, one at 02:30 every day rang at 03:30 every day
        after."""
        last = datetime.fromtimestamp(timer.due)
        if timer.at:
            hour, minute = map(int, timer.at.split(":"))
            last = last.replace(hour=hour, minute=minute)
        when = _not_skipped(on_days(last, timer.days, max(last, after)), timer)
        timer.due = instant(when)
        # Not one between: "no alarm tomorrow", said again, was to skip it already.
        timer.skip = [day for day in timer.skip if day >= f"{self.now():%Y-%m-%d}"]
        self._save()

    def _skip(self, timer: Timer, day: date, now: datetime) -> str:
        """Leave `day` out of the days one that comes back rings on, and keep it for the rest:
        "no alarm tomorrow" cancelled the weekday alarm for good. Says what came of it."""
        named = day_name(day, now.date())
        if day.isoformat() in timer.skip:
            done = f"OK: the {timer.label()} was to skip {named} already"
        elif not timer.rings_on(day):
            done = f"OK: nothing changed, as the {timer.label()} does not ring on {named}"
        else:
            timer.skip = sorted({*timer.skip, day.isoformat()})
            if day == _date(timer):
                self._set_due(timer, datetime.fromtimestamp(timer.due))
            done = (f"OK: the {timer.label()} will not ring on {named}, and is kept for its "
                    "other days")
        next_day = day_name(_date(timer), now.date())
        return f"{done}; it rings next on {next_day} at {timer.clock()}"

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
        now, heard = self.now(), utterance.get()
        cancelled = self._cancelled[1] if self._cancelled[0] == self._turn() else []
        if len(cancelled) == 1 and not at and not any(
                number(n) for n in (hours, minutes, seconds)) and not cancelled[0].length:
            # Set anew with no time, the one cancelled in this turn is meant, at its time and
            # on its days: to rename the alarm, the model cancelled it before it knew when
            # it rang, then set it with no time, and it was gone.
            old = cancelled[0]
            at = old.clock() if old.days else f"{DAYS[_date(old).weekday()]} {old.clock()}"
            repeat = repeat or ", ".join(DAYS[d] for d in old.days)
        asked = read_call(heard, hours, minutes, seconds, at, name, reminder, command, repeat)
        kind, at, length, days, weekly = (asked.kind, asked.at, asked.length, asked.days,
                                          asked.weekly)
        dropped = NOTHING_TO_DO if asked.no_command else ""
        not_again = NOT_AGAIN if asked.not_again else ""
        do_now = DO_IT_NOW.format(asked.now) if asked.now else ""
        if at:
            due = clock_time(at, now, heard, days or asked.on,
                             morning=bool(days or weekly) and kind == "alarm", clock=self.clock)
            if weekly and not days:
                days = [due.weekday()]
        elif 0 < length <= LONGEST:
            # From this moment, not from the time on the clock: ten minutes after 02:55 on
            # the night the clocks go back are not at 03:05 by the clock, which comes an
            # hour later.
            due = datetime.fromtimestamp(now.timestamp() + length)
        else:
            if length <= 0 and self.timers and heard and not one_more(heard):
                # "Make my alarm turn on the lights" came here, and the user was asked when.
                if spoken_of(heard):
                    return await self.change_timer(repeat=repeat, command=command, new_name=name)
                raise ToolError("If the user means one that is set, call change_timer. If "
                                "not, ask the user how long, or for what time.")
            raise ToolError("Ask the user how long, or for what time." if length <= 0
                            else "A timer can be at most a week long.")
        timer = Timer(instant(due), asker.get(), asked.name, asked.reminder,
                      0 if at else max(1, round(length)), asked.command, days, kind,
                      at=f"{due:%H:%M}" if at else "")
        # One set for the time of day one of its kind is set for already takes its place:
        # "make it recurring" is the alarm just set, set again, and two alarms at one time
        # are one too many. Not one that comes back on other days: 7 on Mondays and 7 on
        # Thursdays are two. Nor one set by how long: two ten minute timers can be meant.
        # Nor one that rings once on another day: 7 tomorrow and 7 on Saturday are two.
        # And one cancelled in this turn: to rename an alarm, or give it something to do, the
        # model cancels it and sets it anew, and its weekdays went as not said to come back.
        # Nor what it is, when nothing said: "call it go to school", of the alarm just set,
        # was a timer for a time of day, set beside the alarm.
        unsaid = bool(heard) and kind == "timer" and not (TIMER.search(heard)
                                                          or ALARM.search(heard))
        # Set anew after it was cancelled in this turn, it is the same one from any room, and
        # rings where it did: from Telegram, it lost its days, and rang on some bindle or
        # other. Unless one more is asked for: "cancel the bedroom alarm and set one here".
        again = [] if one_more(heard) else cancelled
        if len(again) == 1 and again[0].kind == kind:
            timer.bindle = again[0].bindle
        replaced = [t for t in [*self.timers, *cancelled]
                    if at and not t.length and (t.bindle == timer.bindle
                                                or any(t is a for a in again))
                    and (t.kind == kind or unsaid and t.kind == "alarm")
                    and t.clock() == timer.clock()
                    and (t.kind == "alarm" or t.title() == timer.title())
                    and (set(t.days) & set(days or asked.asked_days) if t.days
                         else bool(days) or _date(t) == _date(timer))]
        if replaced:
            # The same one set again keeps its name and what it does, unless given new
            # ones: "make it recurring" lost both, the wakna alarm and its lights.
            old = replaced[0]
            timer.bindle = old.bindle
            kind = timer.kind = old.kind
            # Not a name the model made up of what it does: the "at 7 on with bedroom lights
            # alarm" of "make the alarm turn on the bedroom lights".
            if heard and not name_said(timer.name, heard):
                timer.name = ""
            timer.name = timer.name or old.name
            if not timer.command and old.command:
                timer.command, dropped = old.command, ""
            if not days and old.days and not_again:
                # And the days it comes back on, which the model passed on as they are:
                # "make the 8 o'clock alarm turn on the kitchen lights" says nothing of them.
                days, not_again = old.days, ""
                due = on_days(due, days, now)
                timer.days, timer.due = days, instant(due)
            if timer.days and old.skip:
                # And the days it skips: "no alarm tomorrow", then "call it go to school".
                timer.skip = list(old.skip)
                due = _not_skipped(due, timer)
                timer.due = instant(due)
        # An alarm to ring once, at the time one that comes back rings that day, is not set:
        # both rang, the one after the other had been stopped. Unless it does more than that.
        rings = next((t for t in self.timers
                      if kind == "alarm" and at and not days and t.kind == "alarm" and t.days
                      and t.bindle == timer.bindle and t.clock() == timer.clock()
                      and due.weekday() in t.days and timer.command in ("", t.command)), None)
        if rings and due.date().isoformat() in rings.skip:
            # Unless it is to skip that day: "set an alarm for 7 tomorrow" after "no alarm
            # tomorrow" is that alarm on that day after all.
            rings.skip.remove(due.date().isoformat())
            rings.due = min(rings.due, instant(due))
            self._save()
            return (f"OK: no other alarm set, as the {rings.label()} rings at {due:%H:%M} "
                    f"{_day(due, now)} after all: it was to skip that day")
        if rings:
            return (f"OK: no other alarm set, as the {rings.label()} rings at {due:%H:%M} "
                    f"{_day(due, now)} already")
        if len(self.timers) - len([r for r in replaced if self.has(r)]) >= MAX_TIMERS:
            raise ToolError("Too many timers are set. Ask the user which to cancel first.",
                            final=True)
        self.timers = [t for t in self.timers if not any(t is r for r in replaced)] + [timer]
        self._save()
        notes = f"{dropped}{not_again}{do_now}{self._elsewhere(timer)}"
        if at and kind == "alarm" and asker.get() == "telegram" and not timer.days and (
                also_then := next((t for t in self.timers if t is not timer and self._room(t)
                                   and t.kind == "alarm" and t.clock() == timer.clock()
                                   and t.rings_on(_date(timer))), None)):
            # The chat has no room of its own: the one there is may be all that was meant.
            notes += (f". Tell the user that the {also_then.label()} in the "
                      f"{self._room(also_then)} rings then as well")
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
        when, now = datetime.fromtimestamp(timer.due), self.now()
        # And the day, for one that rings once and not the next time the clock shows its
        # time: one for Sunday at 8 was listed as "at 08:00", and taken for tomorrow's.
        first = on_days(datetime.combine(now.date(), when.time()), [], now)
        day = f" {_day(when, now)}" if not timer.days and first.date() != when.date() else ""
        skips = "".join(f", not on {day_name(date.fromisoformat(d), now.date())}"
                        for d in timer.skip)
        # By the clock it was set for (`Timer.clock`): on the night the clocks go forward, one
        # for 02:30 was listed at 03:30, when it rang then.
        # And the room, once there are some in more than one: asked which of two alarms, the
        # user said "the bedroom one", which the list did not tell.
        room = f", in the {self._room(timer)}" if self._many_rooms() and self._room(timer) else ""
        return f"{timer.title()}, at {timer.clock()}{day}{again}{skips}{also}{room}"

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
        heard, now = utterance.get(), self.now()
        said = tidy(name)
        name = " ".join(filter(None, (said, tidy(at), tidy(repeat))))
        # All of them, by the name the model gave, not by the days it passed on: `repeat:
        # "every day"` cancelled every timer, alarm and reminder that was set. And as the
        # user said it (`ALL_SAID`), where what they said is known.
        every = bool(EVERY.match(said)) and (not heard or bool(ALL_SAID.search(heard)))
        of_all, of_kind, kept = all_said(heard)
        # Of the kinds they said it of: the model's "all" names none.
        kinds = kinds_in(said) or (of_kind if every or of_all else set())
        if of_all and kinds & of_kind:
            every = True  # whatever the model made of it
            if names_none(name):
                name = of_all  # with what else was said of them: "all the 8 o'clock alarms"
        # Of the room they named, if they did: "all the alarms in the kids room".
        pool = self._of_room(spoken_of(heard), of_kinds(self.timers, kinds))[0] if every else []
        if every:
            found = which(self._of_room(name, pool)[1], pool, every) if name else pool
        else:
            found = self._which(name) if name else list(self.timers)
        if every and kept and found:
            keep = which(kept, self.timers, every=True)
            if not keep:
                known = "; ".join(self._describe(t) for t in self.timers)
                raise ToolError(f"Ask the user which one to keep. Set: {known}")
            found = [t for t in found if not any(t is k for k in keep)]
        if not found:
            # Not "which one": there is none to choose, as one cancelled already was not.
            known = "; ".join(self._describe(t) for t in self.timers)
            raise ToolError(f"None that is set is that one; tell the user. Set: {known}")
        if len(found) > 1 and not every and heard:
            # The model passes on less than was said: "cancel the 8 o'clock alarm" came as
            # "alarm", which both alarms were, and the user was asked which.
            said = [t for t in self._which(CANCELLING.sub(" ", heard).strip())
                    if any(t is f for f in found)]
            said = said or self._of_room(spoken_of(heard), found)[0]
            if len(said) == 1:
                found = said
        # The day said, if one is: of two alarms, "no alarm tomorrow" is the one that rings
        # tomorrow, and "all alarms tomorrow" are those that do.
        day = day_heard(heard, now) if heard else None
        if day and (len(found) > 1 or every):
            then = [t for t in found if t.rings_on(day)]
            if every and not then:
                known = "; ".join(self._describe(t) for t in found)
                raise ToolError(f"None that is set rings on {day_name(day, now.date())}; tell "
                                f"the user. Set: {known}")
            found = then or found
        if len(found) != 1 and not every:
            known = "; ".join(self._describe(t) for t in found)
            raise ToolError(f"Ask the user which one to cancel. Set: {known}")
        # One that comes back, said of one time it rings ("no alarm tomorrow"), skips that
        # day and is kept for the others.
        skipping = [t for t in found if day and t.days and one_time_said(heard, t.days)]
        gone = [t for t in found if not any(t is s for s in skipping)]
        self.timers = [t for t in self.timers if not any(t is g for g in gone)]
        self._cancelled = (self._turn(), gone)
        done = [self._skip(t, day, now) for t in skipping if day]
        self._save()
        if gone:
            done.insert(0, "OK: cancelled " + ", ".join(t.label() for t in gone))
        return "; ".join(done)

    async def change_timer(self, name: str | None = "", at: str | None = "",
                           repeat: str | None = "", command: str | None = "",
                           new_name: str | None = "", **_) -> str:
        """Change one that is set, whichever room it was set in, and keep the rest of it: its
        time, its days, what it does, its name. Set again instead (`set_timer`), it was a
        second one when it was changed from another room or from Telegram, and one renamed is
        all the model could do to it before: "change the 7 o'clock alarm to 8" gave it the
        name "8 o'clock", and it rang at 7."""
        if doing.get():
            raise ToolError("This is to be done now and cannot change what is set.", final=True)
        if not self.timers:
            raise ToolError("No timers are set.")
        heard, now, at = utterance.get(), self.now(), tidy(at)
        timer = self._one(tidy(name), heard)
        called, does = name_given(new_name or "", heard), new_command(command or "", heard)
        days = new_days(repeat or "", heard, timer.days)
        if days == timer.days:
            days = None
        if called and timer.kind == "command":
            raise ToolError(f"The {timer.label()} is something to do later, called by what it "
                            "does: it has no name to change.", final=True)
        if not (at or does or called or days is not None):
            if tidy(new_name):
                raise ToolError(f"The user did not say '{tidy(new_name)}' as its name. To "
                                "change when it rings give `at`, its days `repeat`, what it "
                                "does `command`; to rename it, ask the user what to call it.")
            raise ToolError("Nothing to change was given: ask the user what to change.")
        if timer.length and (at or days):
            raise ToolError("That one is set by how long. Cancel it and set a new one.")
        if at and timer.days and days is None and (day := day_heard(heard, now)) and (
                one_time_said(heard, timer.days)):
            # "Move tomorrow's alarm to 8", of one that rings every weekday, is not all of them.
            raise ToolError(f"It comes back, and this would change every day it rings. For "
                            f"{day_name(day, now.date())} alone, call cancel_timer for that "
                            "day, then set_timer for the new time.")
        before = timer.label()
        if at or days is not None:
            old = datetime.combine(_date(timer), clock_of.fromisoformat(timer.clock()))
            days = timer.days if days is None else days
            due = new_time(at, heard, old, days, now, self.clock)
            timer.days, timer.at = days, f"{due:%H:%M}"
            timer.due = instant(_not_skipped(due, timer) if days else due)
        if does:
            timer.command = does
        if called:
            if timer.kind == "reminder":
                timer.reminder = called
            else:  # "the go to bed alarm" is called "go to bed"
                timer.name = " ".join((ALARMS if timer.kind == "alarm" else TIMERS).sub(
                    " ", called).split())
        self._save()
        log.info("%s changed: %s", before, self._describe(timer))
        if called and not (at or does or days is not None):
            return f"OK: the {before} is now the {timer.label()}{self._elsewhere(timer)}"
        when = "" if timer.length else f", next {_day(datetime.fromtimestamp(timer.due), now)}"
        return f"OK: the {before} is changed. It is now: {self._describe(timer)}{when}" + (
            "" if self._many_rooms() else self._elsewhere(timer))

    def _room(self, timer: Timer) -> str:
        """The room it rings in: that of the bindle it was set from, or that one's id while it
        is away. "" if it was set from the Telegram chat, which is no room."""
        session = self._sessions.get(timer.bindle)
        return (session.room if session else "") or (
            "" if timer.bindle == "telegram" else timer.bindle)

    def _many_rooms(self) -> bool:
        return len({self._room(t) for t in self.timers}) > 1

    def _elsewhere(self, timer: Timer) -> str:
        """Which room it rings in, for the user to be told, if not the one they are in."""
        room = "" if timer.bindle == asker.get() else self._room(timer)
        return f". It rings in the {room}" if room else ""

    def _of_room(self, said: str, timers: list[Timer]) -> tuple[list[Timer], str]:
        """Those of the `timers` set in the room `said` names, and `said` without it; or all
        of them, and `said` as it is, if it names none: nor one that is one's name, as of the
        kitchen timer set in the bedroom."""
        rooms, rest = rooms_named(said, {r for t in self.timers if (r := self._room(t))})
        if not rooms or any(rooms_named(t.title(), rooms)[0] for t in timers):
            return timers, said
        return [t for t in timers if self._room(t) in rooms], rest

    def _which(self, said: str) -> list[Timer]:
        """Those `said` names (`which`), by their room too: "the bedroom alarm". And "the
        alarm", with some set in more rooms than one, is that of the room it is said in, or
        any of them: not the one that has no name, in whichever room."""
        of_room, rest = self._of_room(said, self.timers)
        if names_none(rest) and len({t.bindle for t in of_room}) > 1:
            of_kind = of_kinds(of_room, kinds_in(rest))
            return [t for t in of_kind if t.bindle == asker.get()] or of_kind
        return which(rest, of_room) if rest else of_room

    def _one(self, name: str, heard: str) -> Timer:
        """The one to change: by the name the model gave, then by the words the user spoke of
        it in, and then the one of the room they are in. Raises ToolError, for the user to be
        asked, if that is none, or still more than one."""
        found = self._which(name) if name else list(self.timers)
        spoken = spoken_of(heard)
        if not found:
            # The model's name for it may be what it is to be: "8 o'clock alarm". And "call it
            # go to school" says nothing of which: the one there is, or that of this room.
            found = self._which(spoken) if spoken else list(self.timers)
        if len(found) > 1 and spoken:
            for narrowed in (self._which(spoken), self._of_room(spoken, found)[0]):
                found = [t for t in found if any(t is n for n in narrowed)] or found
        if len(found) > 1 and len(own := [t for t in found if t.bindle == asker.get()]) == 1:
            found = own
        if len(found) == 1:
            return found[0]
        known = "; ".join(self._describe(t) for t in found or self.timers)
        raise ToolError(f"Nothing is changed yet: ask the user which one to change. Set: {known}"
                        if found else
                        f"None that is set is that one; tell the user. Set: {known}")

    def tools(self) -> list[Tool]:
        number = {"type": "number"}
        return [
            Tool(
                "set_timer",
                "Set a timer, alarm or reminder. Also for anything to be done later and "
                "not now ('lights off in 10 seconds', 'play music at 9'): give `command`. "
                "Give how long, or `at` for a time of day, and `repeat` for one that comes "
                "back. Not to change one that is set.",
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
            Tool(
                "change_timer",
                # All of it in one tool: with one to rename alone, the model gave the name "8
                # o'clock alarm" to one to be moved to 8.
                "Change a timer, alarm or reminder that is set, in any room: when it rings, "
                "its days, what it does or its name. The rest of it stays as it is.",
                {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string",
                                 "description": "Which one, as listed or as the user said it, "
                                                "with its room if said. Leave out if only one "
                                                "is set."},
                        "at": {"type": "string",
                               "description": "Its new time of day, or day: '8:00', 'Friday'"},
                        "repeat": {"type": "string",
                                   "description": "Its new days: 'daily', 'weekdays', "
                                                  "'monday, thursday', or 'once'"},
                        "command": {"type": "string",
                                    "description": "What it is to do as it rings: 'turn on "
                                                   "the bedroom lights'"},
                        "new_name": {"type": "string",
                                     "description": "What to call it, only if the user "
                                                    "gives it a name"},
                    },
                },
                self.change_timer,
            ),
        ]
