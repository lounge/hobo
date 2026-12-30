"""One bindle's conversation: audio in, action, speech out."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Protocol

from protocol import MIC_RATE, Msg, encode
from protocol.sounds import chime, ring

from .config import Config
from .heard import (
    ASKS,
    bare,
    cuts_in,
    declines,
    is_command,
    is_stop,
    may_cut_in,
    may_take_an_object,
)
from .llm import BROKE_OFF, Assistant, Thinking
from .tts import Sentences
from .turns import KEPT_TURNS, kept_turn
from .vad import Endpointer
from .vision import LookError

if TYPE_CHECKING:
    from .firmware import Firmware
    from .intercom import Intercom
    from .telegram import Chat
    from .timers import Timers
    from .vision import Vision

log = logging.getLogger(__name__)

SPEAK_CHUNK_MS = 100
# While someone talks over a reply, what they have said so far is transcribed this often,
# so that a "stop" is obeyed while they are still talking and not when they pause.
OVERHEAR_EVERY_MS = 300
# Someone a reply is held for has this long a quiet before they are taken to have
# finished, where a command has `end_silence_ms`. People pause after "no, wait", and
# the words before the pause were then answered as if they were all of it: "No wait"
# was heard as "No way" and "way" answered. The reply is held meanwhile, so the wait
# costs little.
HELD_END_SILENCE_MS = 800
# Nothing is said unasked until the bindle's speaker has been quiet this long, as Hobo
# reckons it; or, of a bindle that says how far it has come (`played`), this long after it
# said it had played out, if it is to listen on then and its `wake` has not come.
SPEAKER_SPARE_SECONDS = 1.0
# Nor, reckoned, while the bindle is to listen on (`speak_end` or `stop` with `listen`) and
# its `wake` for that has not come, for up to this long after: a board whose speaker ran
# behind Hobo's reckoning sent it later than the spare second above, and was spoken to
# as it listened. It took nothing of that in, and a "no" to the reply's question then
# counted as the timer heard and stopped. Long enough for a `wake` that is coming, and no
# longer: one lost (a board that dropped the `speak_end`) holds back what is due. And as
# long past the reckoning for a bindle that says how far it has come to say it has played
# out, before it is taken not to have.
LISTEN_ON_SECONDS = 5.0
# What is said unasked, and not said to have been played by a bindle that says so, is said
# again this many times at most: a connection gone dead unseen took it, where it was not
# heard, and a bindle that never says it would have it said for ever.
SAID_AGAIN_AT_MOST = 2
# What is said unasked is sent at most this far ahead of the bindle's speaker. An alarm
# rings for minutes, which sent at once is megabytes for the bindle to hold.
AHEAD_SECONDS = 3.0
# While it is said, whether it still is to be said is looked at this often at least: an
# alarm cancelled as it rings falls quiet within this (`_say_unasked`).
STILL_WANTED_EVERY_S = 0.5
# And a reply at most this far: a long answer ("tell me about Africa") is made in seconds
# and takes minutes to say, more than a board holds (firmware/main/audio.c). Further ahead
# than what is said unasked, so that the next sentence is always made before the speaker
# has said the last, however busy the voice is with other bindles.
REPLY_AHEAD_SECONDS = 20.0
# A bindle sends audio for as long as it holds a reply. One that has sent none for this
# long holds nothing: the `pause` reached it after it had played the reply out, and it
# let it pass. Without this, nothing would be said unasked until its next wake word. A
# bindle that says how far it has come says so sooner (`on_played`), but may have lost the
# word on the way.
HOLD_LOST_SECONDS = 2.0
# What the bindle's speaker says is heard in its microphone, and reaches Hobo, this much
# later at most than Hobo reckons it was played: the way there and back, and the speaker's
# own latency. What it was saying that long before what was heard is its own voice too.
OWN_VOICE_LAG_SECONDS = 2.0
LOOK_SECONDS = 8.0  # the longest a bindle is waited for to send a picture it was asked for
# As much of a tool's result as the dashboard is given: the news is long, and is kept
# for every one of those turns.
# How long a board's lights say that a turn went wrong, after it (`WARN_US` in
# firmware/main/bindle.c), and so the dashboard's ring of each bindle too.
TROUBLE_SECONDS = 3.0


def _those_set(**flags: bool) -> dict[str, bool]:
    """The flags of a message that are set, and no others: a bindle takes one left out as
    unset, and one older than the flag knows nothing of it either way."""
    return {name: True for name, value in flags.items() if value}


async def exclusive(lock: asyncio.Lock, work: Callable, *args):
    """Run a blocking model call in a worker thread, one call at a time.

    A thread cannot be stopped. If the caller is cancelled, the lock is still held
    until the thread has finished, or the next call would run beside it on the model.
    What went wrong in it then is logged here, as nobody is left to be given it: left
    in the task, it was lost, and Python said at exit that it was never retrieved.
    """
    async with lock:
        running = asyncio.ensure_future(asyncio.to_thread(work, *args))
        try:
            return await asyncio.shield(running)
        except asyncio.CancelledError:
            while not running.done():
                try:
                    await asyncio.wait([running])
                except asyncio.CancelledError:
                    pass  # cancelled once more: the thread still has to finish first
            if not running.cancelled() and (err := running.exception()):
                log.warning("%s, given up on, failed: %s",
                            getattr(work, "__qualname__", work), err)
            raise


class SpeechToText(Protocol):
    def transcribe(self, pcm: bytes) -> str: ...  # blocking; 16 kHz 16-bit mono


class TextToSpeech(Protocol):
    sample_rate: int

    def synthesize(self, text: str) -> bytes: ...  # blocking; 16-bit mono at sample_rate


@dataclass
class TurnedAway:
    """A hello as one of the bindles with a token of their own, turned away for a wrong
    token: the last one's address and time, and how many since the bindle was last let in.
    Not that the bindle itself was: anyone on the network may say hello as it. A board
    that was shows it by its lights, red, and does not try again."""

    address: str
    at: float  # seconds since 1970
    times: int = 1


@dataclass
class Engine:
    """The loaded models and the home, shared by all bindles, and the bindles connected now
    (`sessions`): the timers, the camera and the intercom reach them through those."""

    cfg: Config
    stt: SpeechToText
    tts: TextToSpeech
    new_endpointer: Callable[[], Endpointer]
    new_assistant: Callable[[], Assistant]
    timers: Timers | None = None
    vision: Vision | None = None
    intercom: Intercom | None = None
    # What was last heard and answered, by any bindle, with how long each step took:
    # for the dashboard. In memory, unless given as `KeptTurns`, which also keeps
    # them in a file.
    turns: deque[dict] = field(default_factory=lambda: deque(maxlen=KEPT_TURNS))
    # Whether the model thinks before it answers, as the assistants find: the one they
    # are given (`new_assistant`).
    thinking: Thinking = field(default_factory=Thinking)
    # The Telegram chat, which asks the models beside the bindles (`Chat.busy`), and is
    # shown on the dashboard as one of them. None without [telegram].
    chat: Chat | None = None
    # The firmware offered to the boards that can take it (`update` in `protocol`).
    firmware: Firmware | None = None

    def __post_init__(self) -> None:
        # One request at a time per model (see `exclusive`); a second bindle simply
        # waits its turn.
        self.stt_lock, self.tts_lock = asyncio.Lock(), asyncio.Lock()
        self.sessions: dict[str, Session] = {}  # the bindles connected now, by their id
        # The hellos turned away for a wrong token as each bindle with a token of its own,
        # by its id, until it is let in (`Door`): for the dashboard.
        self.turned_away: dict[str, TurnedAway] = {}
        self._assistants: dict[str, Assistant] = {}  # the conversation with each, by its id
        self._warming: asyncio.Task | None = None  # `warm_anew`
        # The timers, the camera and the intercom reach the bindles through this Engine,
        # and are tools of the assistants it makes: made first, they are given the bindles
        # here, and the timers what makes an assistant to do a command with. Each still
        # works alone, as a stand-in does in a test.
        if self.timers:
            self.timers.reach(self.sessions, self.new_assistant)
        if self.vision:
            self.vision.reach(self.sessions)
        if self.intercom:
            self.intercom.reach(self.sessions)

    def assistant_for(self, bindle: str) -> Assistant:
        """The conversation with `bindle`, for as long as Hobo runs. Made anew for each
        connection, it was lost each time a bindle's Wi-Fi dropped: "Which room?", and
        after it "The kitchen." answered nothing, and rude mode was over."""
        if bindle not in self._assistants:
            self._assistants[bindle] = self.new_assistant()
        return self._assistants[bindle]

    async def transcribe(self, pcm: bytes) -> str:
        """What was said in 16 kHz 16-bit mono PCM, by the model the bindles are heard by,
        in its turn: for a voice message to the Telegram chat."""
        return await exclusive(self.stt_lock, self.stt.transcribe, pcm)

    async def synthesize(self, text: str) -> tuple[bytes, int]:
        """`text` in Hobo's voice, and its rate: 16-bit mono PCM, made sentence by
        sentence, each in its turn on the voice model, so that a bindle's reply need not
        wait for all of a long one. For the Telegram chat's reply to a voice message."""
        sentences = Sentences()
        pieces = [await exclusive(self.tts_lock, self.tts.synthesize, sentence)
                  for sentence in [*sentences.feed(text), *sentences.flush()]]
        return b"".join(pieces), self.tts.sample_rate

    def warm_anew(self) -> asyncio.Task:
        """The home's tools or its description have changed (`Home.follow`), and with them
        every conversation's prompt, which the model server keeps no more: each bindle's
        next command read it all again, more than its warm-up at the wake word does while
        the command is said. Read now, while nobody waits for the model, each connected
        bindle's in turn (`_warm_anew`), for the home as it is now. Returns what does it."""
        if self._warming and not self._warming.done():
            self._warming.cancel()  # for what the home was before
        self._warming = asyncio.create_task(self._warm_anew())
        return self._warming

    async def _warm_anew(self) -> None:
        for name, session in list(self.sessions.items()):
            # Until a bindle is spoken to: its own warm-up reads its prompt then, and one of
            # another's would only hold its command up.
            if not self.idle():
                return
            try:
                await session.assistant.warm_up()
            except Exception as e:  # noqa: BLE001 - only to save the next command time
                log.debug("[%s] the warm-up for what the home has now failed: %s", name, e)
                return

    def idle(self) -> bool:
        """No bindle is being listened to, answered or spoken to, nor anything else
        answered (`chat`), nor a timer's command being done: each asks the model, which
        `Keeper` reloads only while this is so."""
        return (all(s.status()["doing"] == "idle" for s in self.sessions.values())
                and not (self.chat and self.chat.busy())
                and not (self.timers and self.timers.busy()))


class Phase(Enum):
    """What Hobo is doing with a bindle (`Session.phase`): one of these at a time."""

    IDLE = "idle"  # nothing: the bindle waits for the wake word, or plays out what it was sent
    LISTENING = "listening"  # hearing a command (`Session._endpointer`)
    ANSWERING = "answering"  # a turn runs (`Session._turn`): a command answered, or words unasked


@dataclass(eq=False)
class Turn:
    """A command being answered, or something being said unasked: one at a time
    (`Session._turn`). What it is, and what became of it, is the turn's own, not the
    session's: kept in flags of the session's, what one turn left set was found by the
    next, and replies and what was said unasked were taken for each other."""

    no: int | None  # the bindle's number for the command; None for what is said unasked
    unasked: bool = False
    task: asyncio.Task | None = None
    begun: bool = False  # its speak_start has gone: the bindle may be playing it
    stopped: bool = False  # "stop" cut it off, or "hey hobo, stop": it was heard
    woken_over: bool = False  # the wake word cut it off as the bindle played it
    saying: str = ""  # what it says, as far as it has been written

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


class Speaker:
    """The bindle's speaker as far as Hobo knows it. A bindle that says `played` in its
    hello says how far it has come (`heard`); of any other it is reckoned from what was sent
    and when, which a speaker that starts late, or a board's that runs slow, puts out by
    seconds: what was said unasked was taken for heard, and sent as a board listened."""

    def __init__(self, told: bool = False) -> None:
        self.told = told  # the bindle says how far it has come
        self.quiet_at = 0.0  # when it will have played all it was sent (monotonic)
        # Holding what it was sent, for someone who talks over it, with this much to play.
        self.held, self.left = False, 0.0
        # What it was last sent has ended and been played out, as the bindle said, or it was
        # cut off; since when (monotonic).
        self.played_out, self.quiet_since = True, 0.0
        self.started = False  # it has said how far it has come in what it is saying now
        self.listens_on = False  # it is to listen on once played out, and its wake has not come
        # What it is saying now: its speak_start's `turn`, how much has been sent, and from
        # when to when in that each sentence is said.
        self.turn: int | None = None
        self.sent = 0.0
        self.spans: list[tuple[float, float, str]] = []

    def begin(self, turn: int | None) -> None:
        """Something new is to be said: for the command numbered `turn`, or unasked."""
        self.turn, self.sent, self.spans = turn, 0.0, []
        self.played_out = self.started = False

    def will_say(self, text: str, seconds: float, after: float = 0.0) -> None:
        """`text` is said in what is sent next, `after` seconds into it, for `seconds`."""
        start = self.sent + after
        self.spans.append((start, start + seconds, text))

    def sending(self, seconds: float) -> None:
        if self.held:
            self.left += seconds  # kept for later, with the rest
        else:
            self.quiet_at = max(self.quiet_at, time.monotonic()) + seconds
        self.sent += seconds

    def ahead(self) -> float:
        """Seconds of what it was sent still to play. While it holds what it has, that is
        what it held, which nothing plays until it lets go."""
        return self.left if self.held else max(0.0, self.quiet_at - time.monotonic())

    def playing(self, seconds: float) -> str:
        """What it has been saying for the last `seconds`, and for `OWN_VOICE_LAG_SECONDS`
        before: sentence by sentence."""
        now = self.sent - self.ahead()  # how far into what was sent it has come
        since = now - seconds - OWN_VOICE_LAG_SECONDS
        return " ".join(text for start, end, text in self.spans if end >= since and start <= now)

    def heard(self, left: float, done: bool, turn: int | None) -> bool:
        """The bindle says it has `left` seconds still to play, and with `done` that what it
        is saying has ended and played out. False if that is not about what it is saying
        now: what is left of something cut off, or said before."""
        if self.played_out or turn != self.turn:
            return False
        self.started = True
        now = time.monotonic()
        if done:
            # Held, it had played everything out when the pause came, and let it pass.
            self.held, self.left, self.quiet_at = False, 0.0, now
            self.played_out, self.quiet_since = True, now
        elif self.held:
            self.left = left
        else:
            self.quiet_at = now + left
        return True

    def cut(self) -> None:
        """It fell quiet at once: at the wake word, a `stop`, or listening on."""
        now = time.monotonic()
        self.held, self.left, self.quiet_at = False, 0.0, now
        self.played_out, self.quiet_since = True, now

    def hold(self) -> None:
        self.held, self.left = True, self.ahead()

    def let_go(self) -> None:
        """It plays out what it held."""
        if self.held:
            self.held, self.quiet_at, self.left = False, time.monotonic() + self.left, 0.0

    def wait(self) -> float:
        """How long until something may be said unasked, as far as the speaker goes."""
        if self.told and self.played_out:
            # Listening on, its `wake` comes as it falls quiet, unless it was lost.
            return self.quiet_since + (SPEAKER_SPARE_SECONDS if self.listens_on else 0.0) \
                - time.monotonic()
        # Reckoned; or told, but that it has played out has not come: a bindle that lost the
        # word on the way, or went away unseen, is not to hold back what is due for ever.
        spare = LISTEN_ON_SECONDS if self.listens_on or self.told else SPEAKER_SPARE_SECONDS
        return self.quiet_at + spare - time.monotonic()

    def speaking(self) -> bool:
        """Whether it is still playing (or holding) what it was sent: for the dashboard."""
        now = time.monotonic()
        if self.held:
            return True
        if self.told:
            return not self.played_out and now < self.quiet_at + LISTEN_ON_SECONDS
        return self.quiet_at > now


class Session:
    def __init__(self, engine: Engine, send: Callable[[str | bytes], Awaitable[None]],
                 name: str = "bindle", camera: bool = False, room: str = "",
                 wake_word: str = "", played: bool = False) -> None:
        self.engine = engine
        self.send = send
        self.name = name
        self.room = room  # the room the bindle is in, if it has said
        self.wake_word = wake_word  # the model it wakes with, if it has said: for the dashboard
        self.camera = camera  # the bindle has one, and sends a picture when asked
        # When it connected (time.time(), as the dashboard counts): how long it has been up,
        # as Hobo sees it. A board that restarted, or lost its Wi-Fi, starts again from 0.
        self.connected = time.time()
        self._looking: asyncio.Future[bytes] | None = None  # waits for that picture
        self._lookers = 0  # the looks that wait for it
        self.assistant = engine.assistant_for(name)
        # What is asked for with no room named is meant for there. Said by the bindle at
        # each connection: one that is moved, or set up again, says another.
        self.assistant.room = room
        self.phase = Phase.IDLE
        self.speaker = Speaker(told=played)  # `played`: the bindle says how far it has come
        self._turn: Turn | None = None  # the turn running, or the last one
        self._endpointer: Endpointer | None = None  # while LISTENING
        # Of the command being heard, and how it came to be.
        self._answering = False  # listening for the answer to a question just asked
        self._asked = False  # the last reply ended in a question
        self._in_a_row = 0  # commands taken without the wake word since it was last said
        self._interrupting = False  # the command being heard cut the previous one short
        self._turn_no: int | None = None  # the bindle's number for the command being heard
        self._after_stop = False  # the reply was cut off, and what comes next follows that
        # A command heard whole over a held reply. The bindle is told to stop and
        # listen, and is answered with this at its `wake`, without having to hear it.
        self._carry: str | None = None
        # While a command is being answered, and while the answer plays, the bindle's
        # audio is listened to for "stop".
        self._overhearing = False
        self._overhear: Endpointer | None = None
        self._overheard: set[asyncio.Task] = set()
        self._checked = 0  # how much of what is being said over the reply has been looked at
        self._warm: asyncio.Task | None = None
        # For what is said unasked (`announce`): one thing at a time, and set anew each time
        # something it waits for changes (`_changes`).
        self._unasked = asyncio.Lock()
        self._change = asyncio.Event()
        # What was said unasked that the last wake word cut off, if the bindle was playing
        # it: not one still being made, nor one it ignored as it listened.
        self._woke_over: Turn | None = None
        self._heard_at = 0.0  # when the bindle last sent audio
        self._hold_watch: asyncio.TimerHandle | None = None  # `_watch_hold`
        # What a board's lights show besides what it is doing (`_light`): the reply being
        # said says that something was not done, and until when a turn that broke off is
        # shown to have (monotonic).
        self._failed = False
        self._broke_until = 0.0
        self._closed = False

    @property
    def closed(self) -> bool:
        """Whether the bindle has gone, or come back under a newer connection (`close`):
        what is still to be said, its next connection says."""
        return self._closed

    def _enter(self, phase: Phase) -> None:
        self.phase = phase
        self._changes()

    def _changes(self) -> None:
        """Wake what waits for the bindle to be free or its speaker quiet, to look again."""
        self._change.set()
        self._change = asyncio.Event()

    def _start(self, turn: Turn, work: Callable[[Turn], Awaitable[object]]) -> Turn:
        """Run `turn`, doing `work` for it, as the one that runs now."""
        turn.task = asyncio.ensure_future(work(turn))
        self._turn = turn
        self._enter(Phase.ANSWERING)
        turn.task.add_done_callback(lambda _: self._over(turn))
        return turn

    def _over(self, turn: Turn) -> None:
        """`turn` is over: unless the bindle has begun another command since, Hobo is idle."""
        if self._turn is turn and self.phase is Phase.ANSWERING:
            self._enter(Phase.IDLE)
        self._changes()

    def status(self) -> dict:
        """What the bindle is doing now, as far as Hobo can tell: for the dashboard."""
        turn = self._turn
        if self.phase is Phase.LISTENING:
            doing = "listening"
        elif self.speaker.held:  # a hold the bindle is not keeping is let go of (`_watch_hold`)
            doing = "held"
        elif self.phase is Phase.ANSWERING:
            doing = "speaking" if turn and turn.saying else "thinking"
        elif self.speaker.speaking():
            doing = "speaking"  # the reply has been sent, and is still being played
        else:
            doing = "idle"
        return {"name": self.name, "doing": doing, "light": self._light(doing),
                "camera": self.camera, "room": self.room, "wake_word": self.wake_word,
                "connected": self.connected,
                "saying": turn.saying if turn and doing in ("speaking", "held") else "",
                "talk": self.assistant.status()}

    def _light(self, doing: str) -> str:
        """What a board's ring of lights shows of what the bindle is `doing`, as `light_up`
        in firmware/main/bindle.c works it out, by its names (`lights.c`): the dashboard
        shows it for every bindle, the Mac's too, which has no lights. Not what only the
        bindle knows: a turn it gave up on waiting for Hobo, or Hobo's certificate refused,
        which leaves it away (`Dashboard`)."""
        if doing == "listening":
            return "answer" if self._answering else "listening"
        if doing == "thinking":
            return "waiting"
        if doing in ("speaking", "held"):
            return "trouble" if self._failed else doing
        now = time.monotonic()
        # Played out: said for a while after, as the board does from when it falls idle.
        troubled = self._failed and now < self.speaker.quiet_at + TROUBLE_SECONDS
        return "trouble" if troubled or now < self._broke_until else "idle"

    async def on_wake(self, follow_up: bool = False, interrupted: bool = False,
                      turn: int | None = None) -> None:
        """The bindle starts sending a command: after the wake word, or, as a
        `follow_up`, after playing a reply whose `speak_end` said to listen on.
        `interrupted` is the wake word said over the previous command's work or reply,
        which the bindle has stopped playing. `turn` is the bindle's number for
        this command, put on everything sent for it."""
        self._turn_no = turn
        self._overhearing, self._overhear = False, None
        self._failed = False  # said, and shown as it was
        carry, self._carry = self._carry, None
        # However the bindle came to listen, its speaker is quiet now, and any hold given up:
        # it has played the reply out, or was cut off.
        speaker = self.speaker
        started = speaker.started or not speaker.told  # it had begun to play what it was sent
        self._unwatch()
        speaker.cut()
        speaker.listens_on = False
        # Listening on after a reply that asked nothing is for a new command, where a
        # lone "okay" is as empty as it is after the wake word.
        self._answering = follow_up and self._asked
        self._asked = False
        self._in_a_row = self._in_a_row + 1 if follow_up else 0
        # A reply can be over here and still be playing there: speech is made faster
        # than it is said. So the bindle's word counts too.
        # What is said right after a "stop" that cut the reply off is the rest of that:
        # more "stop"s, or a command after them.
        self._interrupting = interrupted or (follow_up and self._after_stop)
        self._after_stop = False
        self._woke_over = None
        cut = self._turn
        if cut and cut.running:
            # The wake word was said over the previous command, or the bindle has
            # given up on it. Stop answering that one. No `idle` is sent for it: the
            # bindle is already listening to the new command.
            if not cut.unasked:
                self._interrupting = True
            elif interrupted and not follow_up and cut.begun and started:
                # Said over what was said unasked, which the bindle was playing. Not over
                # one still being made, which it had not begun to play; nor as it
                # listened on, when it took none of it in. Taken for heard then, a "stop",
                # or a "no" to the reply's question, ended a timer nobody had heard.
                self._interrupting, cut.woken_over, self._woke_over = True, True, cut
            cut.task.cancel()
        if follow_up and carry:
            # Said over the reply, which was held for it, so all of it was heard then.
            # Not listened for again: the person has finished saying it.
            self._endpointer, self._overhearing = None, True
            self._start(Turn(turn), lambda t: self._respond(t, text=carry))
            return
        self._endpointer = self.engine.new_endpointer()
        self._enter(Phase.LISTENING)
        if follow_up and not self._answering:
            # Nobody has said they have more to say, as the wake word does, and
            # nothing was asked: listened for less long, so the sounds of the room
            # have less time to be taken for a command.
            self._endpointer.no_speech_ms = self.engine.cfg.conversation.keep_listening_s * 1000
        # An idle LLM answers its first request slowly. Wake it now, while the
        # person is still speaking, so it is at full speed when the command arrives.
        # One still under way does that job already; a second would queue behind it.
        if self._warm is None or self._warm.done():
            self._warm = asyncio.create_task(self._warm_up())

    async def _warm_up(self) -> None:
        try:
            await self.assistant.warm_up()
        except Exception as e:  # noqa: BLE001 - only an optimisation
            log.debug("warm-up failed: %s", e)

    def on_played(self, left: float, done: bool = False, turn: int | None = None) -> None:
        """The bindle says how far its speaker has come in what it was sent (see protocol):
        `left` seconds still to play, and with `done`, all of it played out."""
        if self.speaker.heard(left, done, turn):
            if done:
                self._unwatch()  # a hold it let pass is over
            self._changes()

    async def on_audio(self, pcm: bytes) -> None:
        self._heard_at = time.monotonic()
        ep = self._endpointer
        if ep is None:
            if self._overhearing:
                await self._listen_for_stop(pcm)
            return
        result = ep.feed(pcm)
        if result is None:
            return
        self._endpointer = None
        if result == "timeout":
            log.info("[%s] %s but no speech", self.name,
                     "a question" if self._answering
                     else "listening on" if self._in_a_row else "wake word")
            await self._tell(Msg.IDLE, self._turn_no)
            if self.phase is Phase.LISTENING:
                self._enter(Phase.IDLE)
        else:
            self._overhearing = True
            self._start(Turn(self._turn_no), lambda t: self._respond(t, audio=bytes(ep.audio)))

    async def _listen_for_stop(self, pcm: bytes) -> None:
        """Audio that comes while a command is being answered or the answer plays."""
        if self._overhear is None:
            self._overhear, self._checked = self.engine.new_endpointer(), 0
            if self.speaker.held:
                self._hear_out()
        ep = self._overhear
        result = ep.feed(pcm)
        if result is None:
            # Someone is talking. Not waited for to finish: a person who is not obeyed
            # at "stop" goes on saying it, and would never be.
            step = MIC_RATE * 2 * OVERHEAR_EVERY_MS // 1000
            if getattr(ep, "started", False) and not self._overheard:
                self._checked = self._checked or len(ep.audio)
                if len(ep.audio) >= self._checked + step:
                    self._checked = len(ep.audio)
                    self._check_overheard(bytes(ep.audio), unfinished=True)
            return
        self._overhear = None  # a new one for what comes next
        if result == "end":
            self._check_overheard(bytes(ep.audio), unfinished=False)

    def _check_overheard(self, audio: bytes, unfinished: bool) -> None:
        # What the speaker was saying while this was heard: by the time it has been made
        # out, more has been played.
        playing = self.speaker.playing(len(audio) / 2 / MIC_RATE)
        task = asyncio.create_task(self._on_overheard(audio, self._turn_no, unfinished,
                                                      playing))
        self._overheard.add(task)
        task.add_done_callback(self._overheard.discard)

    async def _on_overheard(self, audio: bytes, no: int | None, unfinished: bool,
                            playing: str = "") -> None:
        try:
            await self._make_out(audio, no, unfinished, playing)
        except Exception:
            # A look that broke must not leave the reply held: nothing else lets go of it,
            # as the bindle sends audio for as long as it keeps it (`_watch_hold`). It
            # plays on, as when what was said could not be heard at all. Not before they
            # have finished: the look at the end of it still says what it was.
            log.exception("[%s] could not make out what was said over the reply", self.name)
            if not unfinished and no == self._turn_no:
                try:
                    await self._play_on()
                except Exception:  # noqa: BLE001 - the connection is probably gone
                    log.debug("could not tell the bindle to play on")

    async def _make_out(self, audio: bytes, no: int | None, unfinished: bool,
                        playing: str = "") -> None:
        e = self.engine
        try:
            text = await exclusive(e.stt_lock, e.stt.transcribe, audio)
        except Exception as err:  # noqa: BLE001 - the reply goes on
            log.warning("[%s] could not listen for stop: %s", self.name, err)
            text = ""
        if not self._overhearing or no != self._turn_no:
            return  # the turn ended, or was interrupted, while this was transcribed
        rest = cuts_in(text, unfinished)
        # Its own voice, where the bindle did not get all of it out of the
        # microphone: a reply that says "stop" must not stop itself. Word by word:
        # a "No." over a reply that says "now" or "not" is the person's. And by what it was
        # saying then (`playing`), not all of the reply: that is sent up to 20 s ahead, and
        # a "No." over it was taken for its own whenever a "no" was still to come.
        heard = bare(text)
        own = bool(heard) and f" {heard} " in f" {bare(playing)} "
        if rest is None or own:
            log.debug("[%s] overheard %r", self.name, text)
            if not unfinished:
                await self._play_on()  # they have finished, and it was not for the assistant
            elif not own and e.cfg.conversation.pause_on_speech and may_cut_in(text):
                await self._hold()
            return
        if unfinished and e.cfg.conversation.pause_on_speech and (
                rest == "" and may_take_an_object(text) or rest == text):
            # A "stop" so far may go on "the music", and a "stop the" is still being said
            # (`cuts_in` gives back the whole of a command that begins with "stop"). Held,
            # the reply is as quiet as if it were stopped, and what they want is told when
            # they finish. Stopped here, a "stop the music" was a bare "stop", and the
            # music played on; or half of it, with the rest said before the bindle
            # listened again.
            await self._hold()
            return
        log.info("[%s] %r over the reply -> quiet%s", self.name, text,
                 ", and listening" if rest else "")
        turn = self._turn
        if turn:
            turn.stopped = True  # before anything else: nothing more of it may be sent
            if turn.running:
                turn.task.cancel()
        self._overhearing, self._overhear = False, None
        # With more than a "stop" there is a new command, or a correction. Over the
        # reply only part of a sentence gets through, and half a command is worse than
        # none, so the rest is listened for, now that it is quiet.
        # A "stop" and nothing else ends the listening too, also with `keep_listening`
        # and while the person is still talking: in a room full of sound there was
        # always something to hear next, which was answered, and stopped, and so on.
        # The wake word is the way back in.
        listen = bool(rest)
        self._after_stop = listen
        if self.speaker.held and rest and not unfinished:
            self._carry = rest  # heard whole, the reply having been held: not asked for again
        self._unwatch()
        self.speaker.cut()  # the bindle drops what it had left to play
        self.speaker.listens_on = listen
        self._changes()
        await self._tell(Msg.STOP, no, listen=listen)

    async def _hold(self) -> None:
        """Someone has begun to say what may be for the assistant ("no, ..."): have the
        bindle keep the rest of the reply for now. What they go on to say then reaches
        Hobo without the assistant's voice on top of it, which the echo cancelling takes
        out only in part, and at their cost.

        Not at the first sound of a voice: music and talk in the room are that all the
        time, and held a reply at every other word."""
        speaker = self.speaker
        if speaker.held:
            return
        if speaker.told and speaker.played_out and not (self._turn and self._turn.running):
            return  # it said it had played everything out: there is nothing to hold
        speaker.hold()
        self._hear_out()
        self._watch_hold()
        log.debug("[%s] holding the reply", self.name)
        await self._tell(Msg.PAUSE, self._turn_no)

    def _watch_hold(self) -> None:
        """Look at the hold again once the bindle could have sent no audio for long
        enough not to be keeping it (`HOLD_LOST_SECONDS`), and let go of it then: whatever
        Hobo is doing, as a hold is the bindle's state, not a turn's. Looked at only by
        what was to be said unasked, a hold that was lost kept the bindle "speaking" for
        ever, Hobo never idle, and what was said unasked into the hold never ended. A
        bindle that says how far it has come says too when it had played everything out,
        and let the pause pass (`on_played`)."""
        self._unwatch()
        wait = max(0.01, self._heard_at + HOLD_LOST_SECONDS - time.monotonic())
        self._hold_watch = asyncio.get_running_loop().call_later(wait, self._look_at_hold)

    def _look_at_hold(self) -> None:
        self._hold_watch = None
        if not self.speaker.held:
            return
        if self._hold_lost():
            log.debug("[%s] the bindle is not keeping the hold", self.name)
            self._let_go()
        else:
            self._watch_hold()

    def _unwatch(self) -> None:
        if self._hold_watch is not None:
            self._hold_watch.cancel()
            self._hold_watch = None

    def _hear_out(self) -> None:
        """Give the person the reply is held for longer to go on after a pause, before
        what they have said is taken for all of it."""
        if self._overhear is not None:
            self._overhear.end_silence_ms = max(HELD_END_SILENCE_MS,
                                                self.engine.cfg.vad.end_silence_ms)

    async def _play_on(self) -> None:
        """What was said over the reply was not for the assistant: the bindle plays on."""
        if not self.speaker.held:
            return
        self._let_go()
        await self._tell(Msg.RESUME, self._turn_no)

    def _let_go(self) -> None:
        """Give up a hold, if there is one: the bindle plays out what it kept. Anything
        that ends the turn ends the hold there too, without a `resume` (see protocol)."""
        if self.speaker.held:
            self._unwatch()
            self.speaker.let_go()
            self._changes()

    def _hold_lost(self) -> bool:
        """True for a hold the bindle is not keeping (see `HOLD_LOST_SECONDS`)."""
        return self.speaker.held and time.monotonic() - self._heard_at >= HOLD_LOST_SECONDS

    async def _idle(self, no: int | None) -> None:
        """End the turn with nothing more to say, and the hold with it."""
        self._overhearing = False
        self._let_go()
        await self._tell(Msg.IDLE, no)

    def _may_listen_on(self) -> bool:
        """Whether the next command may follow without the wake word (`keep_listening`).
        Only so many in a row, or a TV or the music just started could keep it
        answering for ever."""
        talk = self.engine.cfg.conversation
        limit = talk.keep_listening_limit
        return talk.keep_listening and not (limit and self._in_a_row >= limit)

    async def _tell(self, kind: Msg, turn: int | None, **fields) -> None:
        """Send a message about the command the bindle numbered `turn`."""
        if turn is not None:
            fields["turn"] = turn
        await self.send(encode(kind, **fields))

    async def look(self) -> bytes:
        """A picture from the bindle's camera, taken now. Raises LookError without one."""
        if not self.camera:
            raise LookError("this bindle has no camera")
        if self._looking is None or self._looking.done():
            self._looking = asyncio.get_running_loop().create_future()
            await self._tell(Msg.LOOK, self._turn_no)
        waiting = self._looking  # two looks at once share the one picture
        self._lookers += 1
        try:
            return await asyncio.wait_for(asyncio.shield(waiting), LOOK_SECONDS)
        except TimeoutError:
            raise LookError("the camera did not answer") from None
        finally:
            # Given up on by all who waited, or the turn was cut off: the next look asks
            # anew, and does not wait for a picture that may never come. Not while
            # another still waits: let go as the first gave up, the picture came to
            # nobody, and the second look failed too.
            self._lookers -= 1
            if self._lookers == 0 and self._looking is waiting:
                self._looking = None

    def on_image(self, picture: bytes | None, failed: str = "") -> None:
        """The bindle has sent a picture, or said why it cannot."""
        waiting = self._looking
        if waiting is None or waiting.done():
            log.info("[%s] a picture nobody asked for (not handled yet)", self.name)
            return
        if picture is None:
            waiting.set_exception(LookError(failed or "the camera gave no picture"))
            waiting.exception()  # marked as seen, should whoever asked have given up
        else:
            waiting.set_result(picture)

    async def _play(self, pcm: bytes, rate: int) -> None:
        """Send the bindle speech to play, and note until when its speaker is busy."""
        self.speaker.sending(len(pcm) / 2 / rate)
        await self.send(pcm)

    async def close(self) -> None:
        """The bindle has gone, or a newer connection of its name has taken this one's
        place (`server.handle`). The turn that runs is stopped as a "stop" stops it: what
        its tools did is kept in the conversation, each call with its result
        (`Assistant.ask`). Left to run, the old connection's turn kept the conversation
        to itself: the new one's first command waited for it, and then found an exchange
        in it that nobody had heard."""
        self._closed = True
        self._let_go()
        self._changes()
        if self._looking is not None and not self._looking.done():
            # Not waited for until `LOOK_SECONDS` are up: no picture is coming.
            self._looking.set_exception(LookError("the bindle went away"))
            self._looking.exception()  # seen, should nobody be waiting for it
        turn = self._turn.task if self._turn else None
        for task in (turn, self._warm, *self._overheard):
            if task and not task.done():
                task.cancel()

    async def announce(self, text: str, wanted: Callable[[], bool] = lambda: True,
                       sound: str = "chime", failed: bool = False) -> bool:
        """Say something nobody asked for, such as that a timer has run out: after the
        `sound`, which is "chime", "ring" (a timer's: `[timers] ring_times` times, or as an
        alarm's if that is 0) or "alarm" (the ring, until it is stopped). `failed`: it says
        that something to be done was not, as a reply does after a call that failed.

        It waits until no command is being heard or answered, the bindle's speaker is
        quiet and it is not about to listen on, so it can take a while; `wanted` is asked
        then whether it still is to be said, and again as it is said: one that no longer
        is falls quiet at once (`_say_unasked`). It can be cut off as a reply can. After
        "stop" it has been heard, and after the wake word and "stop" too, if the bindle
        was playing it (`interrupted`). After the wake word and a command it may not
        have been, when that was said as it began, so it is said again once the command
        is over: better twice than a timer that nobody heard. Then after the chime: the
        ring was heard, or the wake word would not have been said over it, and ringing
        all over again for a command is too much. One the bindle had not begun to play, or
        did not play as it listened on, is said again as it was, ring and all, whatever
        was said meanwhile; and so is one that a bindle that says how far it has come did
        not say it had played (`played`), as on a connection gone dead unseen, up to
        `SAID_AGAIN_AT_MOST` times. False if the bindle goes away before it has been said."""
        cut: Turn | None = None  # what the wake word cut off, as the bindle played it
        again = 0  # times said again, for not having been said to have been played
        async with self._unasked:
            while True:
                await self._until_free()
                if self._closed:
                    return False
                if cut is not None and cut.stopped:
                    return True  # "hey hobo, stop"
                if not wanted():
                    return True
                before = sound if cut is None else "chime"
                saying = self._start(
                    Turn(None, unasked=True),
                    lambda t, before=before: self._say_unasked(t, text, before, failed,
                                                               wanted))
                task = saying.task
                try:
                    await asyncio.wait([task])
                finally:
                    task.cancel()  # if this was cancelled itself: Hobo is shutting down
                # What went wrong is taken first, also of a bindle that has gone since:
                # left in the task, Python said at exit that it was never retrieved.
                if not task.cancelled() and (err := task.exception()):
                    log.warning("[%s] could not say %r: %s", self.name, text, err)
                    return False
                if self._closed:
                    return False
                if not task.cancelled():
                    if task.result() or again >= SAID_AGAIN_AT_MOST:
                        return True
                    again += 1
                    log.warning("[%s] did not say it had played %r: saying it again",
                                self.name, text)
                    continue
                if saying.stopped:
                    return True
                # Cut off by the wake word: as the bindle played it, or before it did.
                cut = saying if saying.woken_over else cut

    async def _until_free(self) -> None:
        while not self._closed:
            change = self._change  # taken first: what changes from here on wakes this
            # A command and its answer end with a change of phase, and so does a hold,
            # also one the bindle is not keeping (`_watch_hold`); the speaker falls quiet,
            # or says it has (`on_played`).
            wait = None
            if self.phase is Phase.IDLE and not self.speaker.held:
                wait = self.speaker.wait()
                if wait <= 0:
                    return
            with suppress(TimeoutError):
                await asyncio.wait_for(change.wait(), wait)

    async def _played_out(self, wanted: Callable[[], bool] = lambda: True) -> bool:
        """Wait until the bindle has played what it was sent: until it says so, if it says
        how far it has come, or as reckoned. False if one that says so has not, well after
        it would have: what was said may not have been heard. False too once `wanted`
        says it is no longer to be said, which is looked at every `STILL_WANTED_EVERY_S`."""
        speaker = self.speaker
        while not self._closed and wanted():
            change = self._change
            if speaker.told and speaker.played_out:
                return True
            wait = math.inf  # while it holds what it was sent, for someone who talks over it
            if not speaker.held:
                wait = speaker.quiet_at - time.monotonic()
                if speaker.told:
                    wait += LISTEN_ON_SECONDS
                if wait <= 0:
                    return not speaker.told
            with suppress(TimeoutError):
                await asyncio.wait_for(change.wait(), min(wait, STILL_WANTED_EVERY_S))
        return False

    async def _say_unasked(self, turn: Turn, text: str, sound: str = "chime",
                           failed: bool = False,
                           wanted: Callable[[], bool] = lambda: True) -> bool:
        """Speak `text` as a reply is spoken, but with no `turn` on the messages: it
        answers no command. Runs as the turn, so that the wake word and "stop" cut it
        off as they do a reply, until the bindle has played all of it. False if a bindle
        that says how far it has come did not say it had (`_played_out`).

        Once `wanted` says it is no longer to be said, the bindle is told to stop, as at
        "stop", and it is over: an alarm cancelled as it rang (by `cancel_timer`, from
        another bindle, or in any way the timers drop it) rang on for `alarm_minutes`."""
        e = self.engine
        turn.saying = text
        pcm = await exclusive(e.tts_lock, e.tts.synthesize, text)
        if not wanted():
            return True  # given up on while it was made: nothing of it has gone
        rate = e.tts.sample_rate
        before = self._sound(sound, rate)
        self._overhearing, self._overhear = True, None  # listen for "stop" over it
        log.info("[%s] unasked: %r", self.name, text)
        self._failed = False
        self.speaker.begin(None)
        self.speaker.will_say(text, len(pcm) / 2 / rate, after=len(before) / 2 / rate)
        await self._tell(Msg.SPEAK_START, None, rate=rate)
        turn.begun = True
        await self._send(before + pcm, rate, AHEAD_SECONDS, wanted)
        if wanted():
            self._failed = failed
            await self._tell(Msg.SPEAK_END, None, listen=False, **_those_set(failed=failed))
            # Sent in a moment, but it takes its length to play, and longer if it is held
            # for someone who talks over it.
            played = await self._played_out(wanted)
            if played or wanted():
                return played
        if self._closed:
            return False
        log.info("[%s] no longer to be said: %r", self.name, text)
        await self._hush()
        return True

    async def _hush(self) -> None:
        """Have the bindle fall quiet at once, as "stop" said over it does (`_make_out`):
        what it is saying unasked is no longer to be said."""
        self._overhearing, self._overhear = False, None
        self._unwatch()
        self.speaker.cut()  # the bindle drops what it had left to play
        self._changes()
        await self._tell(Msg.STOP, self._turn_no, listen=False)

    def _sound(self, sound: str, rate: int) -> bytes:
        """What goes before what is said unasked (see `announce`)."""
        t = self.engine.cfg.timers
        if sound not in ("ring", "alarm") or t.ring is False:
            return chime(rate, t.chime)
        if sound == "ring" and t.ring_times > 0:
            return ring(rate, t.ring, t.ring_times)
        # An alarm rings until it is stopped, and so does a timer unless it is given a
        # number of rings: ten are over before someone in another room comes. But not
        # for ever: nobody may be there.
        once = ring(rate, t.ring, 1)
        return once * max(1, math.ceil(t.alarm_minutes * 60 * rate * 2 / max(1, len(once))))

    async def _send(self, pcm: bytes, rate: int, ahead: float,
                    wanted: Callable[[], bool] = lambda: True) -> float:
        """Send speech in pieces of `SPEAK_CHUNK_MS`, each when the bindle has no more
        than `ahead` seconds still to play, until `wanted` says no more is. Returns how
        long that waited for the bindle's speaker."""
        waited = 0.0
        step = rate * 2 * SPEAK_CHUNK_MS // 1000
        for i in range(0, len(pcm), step):
            waited += await self._keep_ahead(ahead, wanted)
            if not wanted():
                break
            await self._play(pcm[i:i + step], rate)
        return waited

    async def _keep_ahead(self, seconds: float,
                          wanted: Callable[[], bool] = lambda: True) -> float:
        """Wait while the bindle has more than `seconds` of speech still to play, and
        `wanted` says more is, and say how long that was. Also while it holds what it was
        sent, which does not play down."""
        start = time.monotonic()
        # Looked at again and again: what the bindle has still to play goes down by the
        # clock, with nothing to wait on that would say so.
        while (ahead := self.speaker.ahead()) > seconds and wanted():  # noqa: ASYNC110
            await asyncio.sleep(min(ahead - seconds, STILL_WANTED_EVERY_S))
        return time.monotonic() - start

    async def _respond(self, turn: Turn, audio: bytes = b"", text: str | None = None) -> None:
        """Answer a command: the `audio` of it, or the `text` if it is known already."""
        no = turn.no
        try:
            await self._respond_inner(turn, audio, text)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("[%s] turn failed", self.name)
            self._overhearing = False
            self._broke_until = time.monotonic() + TROUBLE_SECONDS
            held = self.speaker.held
            self._let_go()  # also when the bindle cannot be told
            try:
                await self._tell(Msg.ERROR, no, message=BROKE_OFF)
                if held:
                    # Let go of there with `resume`: it plays what it held, and then that
                    # the turn broke off. The `idle` that let go of it before ended the
                    # turn without a word (see protocol).
                    await self._tell(Msg.RESUME, no)
                await self._say_broke_off(turn)
            except Exception:  # noqa: BLE001 - the connection is probably gone
                log.debug("could not report the failure")

    def _spoke(self, speaking: asyncio.Task) -> None:
        """The speaking of a reply that nobody waited for has ended (`_respond_inner`)."""
        if not speaking.cancelled() and (err := speaking.exception()):
            log.warning("[%s] the reply broke off: %s", self.name, err)

    async def _say_broke_off(self, turn: Turn) -> None:
        """Say that the turn broke off, in Hobo's own voice, as the end of its reply: after
        what had been said of it, if any had. A bindle only logs the `error`, so with the
        model server down every command was met with silence; the voice is Hobo's own,
        and still works then. Ended with `idle`, as before, if even that cannot be said."""
        e, no = self.engine, turn.no
        try:
            pcm = await exclusive(e.tts_lock, e.tts.synthesize, BROKE_OFF)
        except Exception as err:  # noqa: BLE001 - the turn still has to end
            log.warning("[%s] could not say that the turn broke off: %s", self.name, err)
            await self._idle(no)
            return
        rate = e.tts.sample_rate
        if not turn.begun:
            self.speaker.begin(no)
            await self._tell(Msg.SPEAK_START, no, rate=rate)
            turn.begun = True
        turn.saying = BROKE_OFF
        self.speaker.will_say(BROKE_OFF, len(pcm) / 2 / rate)
        await self._send(pcm, rate, REPLY_AHEAD_SECONDS)
        self._failed = True  # amber on a board, from its speak_end: as for a call that failed
        await self._tell(Msg.SPEAK_END, no, listen=False, failed=True)

    async def _respond_inner(self, turn: Turn, audio: bytes, text: str | None) -> None:
        e = self.engine
        no = turn.no
        start = time.perf_counter()

        def since() -> float:
            return (time.perf_counter() - start) * 1000

        await self._tell(Msg.LISTENING_END, no)

        if text is None:
            text = await exclusive(e.stt_lock, e.stt.transcribe, audio)
        stt_ms = since()
        await self._tell(Msg.TRANSCRIPT, no, text=text)
        if not is_command(text, self._answering):
            # Silence, a cough or a false wake word: stay quiet instead of asking "what?".
            await self._idle(no)
            return
        # Said over the reply, or right after a "stop" that cut it off: "stop, stop" is
        # no command, and of "stop, what's Africa?" only the question is.
        rest = cuts_in(text) if self._interrupting else None
        if rest == "" or is_stop(text):
            # Being quiet is the whole answer. The model is not asked: it would pause
            # the music, or say "okay".
            log.info("[%s] %r -> quiet", self.name, text)
            if self._woke_over:
                # "Hey hobo, stop" over a timer that rang: heard, and not to be said again.
                self._woke_over.stopped = True
            # It ends the listening too, as a "stop" over the reply does: see there.
            await self._idle(no)
            return
        if self._answering and declines(rest or text):
            # "No" to what the reply asked ends it there. The model is not asked: to
            # "Would you like help with something else?" it gave the same reply, question
            # and all, for every "no", and so was never done being answered.
            log.info("[%s] %r -> declined", self.name, text)
            self.assistant.declined(text)
            await self._idle(no)
            return
        text = rest or text

        # Speech is synthesized sentence by sentence while the LLM is still writing.
        sentences: asyncio.Queue[str | None] = asyncio.Queue()
        first_audio_ms: float | None = None
        paced_ms = 0.0  # spent waiting for the bindle's speaker, not on the reply
        rate = e.tts.sample_rate

        async def speak() -> None:
            nonlocal first_audio_ms, paced_ms
            while (sentence := await sentences.get()) is not None:
                try:
                    pcm = await exclusive(e.tts_lock, e.tts.synthesize, sentence)
                except Exception as err:  # noqa: BLE001 - one sentence lost, not the reply
                    # Kokoro refuses a few fragments, such as a lone dash.
                    log.warning("[%s] skipped a sentence that could not be spoken: %r (%s)",
                                self.name, sentence, err)
                    continue
                if turn.stopped:
                    return  # cut off by a "stop" while this sentence was being made
                if first_audio_ms is None:
                    first_audio_ms = since()
                    self._failed = False
                    self.speaker.begin(no)
                    await self._tell(Msg.SPEAK_START, no, rate=rate)
                    turn.begun = True
                self.speaker.will_say(sentence, len(pcm) / 2 / rate)
                paced_ms += 1000 * await self._send(pcm, rate, REPLY_AHEAD_SECONDS,
                                                    lambda: not turn.stopped)
                if turn.stopped:
                    return

        speaker = asyncio.create_task(speak())
        splitter = Sentences()

        def on_text(delta: str) -> None:
            turn.saying += delta
            for sentence in splitter.feed(delta):
                sentences.put_nowait(sentence)

        waited = False  # the speaking is waited for: what breaks it then breaks the turn
        try:
            answered = await self.assistant.ask(text, on_text=on_text, asker=self.name)
            for sentence in splitter.flush():
                sentences.put_nowait(sentence)
            sentences.put_nowait(None)
            waited = True
            await speaker
        finally:
            # If the turn failed or was cancelled (interrupted, or the bindle went
            # away), stop talking instead of synthesizing the rest for nobody.
            speaker.cancel()
            if not waited:
                # Nobody waits for it now: what broke it, if anything did, is logged as it
                # ends. Left in the task, it was lost, and Python said at exit that it was
                # never retrieved.
                speaker.add_done_callback(self._spoke)
        if first_audio_ms is None:
            await self._idle(no)
        else:
            # A reply that ends in a question is answered without a new wake word, and
            # with `keep_listening` so is every reply: the next command can follow at once.
            # A question is listened to even past the limit on those.
            # By the reply itself, not by the insult rude mode ends it with.
            self._asked = e.cfg.conversation.follow_up and bool(
                ASKS.search(answered.kept or answered.reply))
            # A board shows which it listens for, and that something was not done, as the
            # dashboard does: by any call that failed.
            self._failed = any(not c.ok for c in answered.calls)
            self.speaker.listens_on = self._asked or self._may_listen_on()
            await self._tell(Msg.SPEAK_END, no, listen=self.speaker.listens_on,
                             **_those_set(asked=self._asked, failed=self._failed))

        def f(ms: float | None) -> str:
            return "-" if ms is None else f"{ms:.0f}ms"

        # Times count from the end of speech detection, which itself comes
        # end_silence_ms after the person stopped talking. The whole of it leaves out the
        # time spent waiting for the bindle to say a long reply: it took no making.
        total_ms = since() - paced_ms
        kept = kept_turn(self.name, text, answered, stt_ms=stt_ms,
                         first_audio_ms=first_audio_ms, total_ms=total_ms)
        log.info(
            "[%s] %r -> %s | %r | stt=%s tool=%s done=%s first_audio=%s total=%s "
            "(+%dms endpoint wait)",
            self.name, text, [c.name for c in answered.calls], answered.reply, f(stt_ms),
            f(kept["tool_ms"]), f(kept["done_ms"]), f(first_audio_ms), f(total_ms),
            e.cfg.vad.end_silence_ms,
        )
        e.turns.append(kept)
