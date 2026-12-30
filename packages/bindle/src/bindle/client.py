"""The bindle's loop: wait for the wake word, send the command, play the reply.

During Hobo's work and the reply the bindle goes on listening. The wake word
there interrupts, and what follows it is the next command. The rest of what is heard is
sent to Hobo, which listens to it for "stop"; while a reply plays, only if the
speaker's own sound is taken out of it (`Audio.cancels_echo`)."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import ssl
import time
from enum import Enum
from urllib.parse import urlsplit

from protocol import Msg, decode, encode
from protocol.sounds import chime

from .audio import Audio
from .config import BindleConfig
from .wakeword import model_name

log = logging.getLogger("bindle")

RECONNECT_SECONDS = 2
# Return to idle if Hobo goes quiet mid-turn. While a reply plays this counts from
# the last thing Hobo sent, so a long reply that keeps coming is not cut short.
STUCK_SECONDS = 30
SETTLE_SECONDS = 0.25  # after a reply, before listening: its last echo must not be heard
# A reply's rate when speak_start gives none, as on a board (`VOICE_RATE` in bindle.c). The
# chime's is the voice's: the speaker goes on to the reply without opening anew.
VOICE_RATE = CHIME_RATE = 24000
# The rates a reply is played at, as on a board (firmware/main/audio.c): it plays in steps
# of 40 ms, each of a sample at least, and at most what its speaker takes.
LEAST_RATE, MOST_RATE = 25, 48000
# How often Hobo is told how much of what it sent is still to play, while it plays (see
# protocol): a sentence is about two seconds, and Hobo's look at its own voice in what it
# hears goes by sentence.
REPORT_SECONDS = 0.5


def _is_set(data: dict, name: str) -> bool:
    """Whether Hobo set the flag `name`: true, as a board's cJSON reads it (`is_set` in
    bindle.c), not 1 or "yes", which the Python bindle took as set and a board did not."""
    return data.get(name) is True


def encryption(cfg: BindleConfig) -> dict:
    """What `websockets.connect` is given to reach Hobo over wss://: a context that trusts
    `cfg.ca` alone, Hobo's own authority, when it is set."""
    if urlsplit(cfg.hobo_url).scheme != "wss":
        return {}
    return {"ssl": ssl.create_default_context(cafile=cfg.ca or None)}


def unreachable(url: str) -> str | None:
    """Why Hobo can never be reached at `url`, as websockets would find at every try; None
    for an address that may answer, if not yet: Hobo may start later."""
    from websockets.exceptions import InvalidURI
    from websockets.uri import parse_uri

    try:
        parse_uri(url)
    except InvalidURI as e:
        return e.msg
    except ValueError as e:  # a port that is no number, a bracket not closed
        return str(e)
    return None


def in_the_clear_to_another_machine(url: str) -> bool:
    """Whether `url` would send the token and what is said unencrypted to another
    machine, which Hobo does not take anyway: beyond its own it listens over TLS."""
    parts = urlsplit(url)
    if parts.scheme != "ws":
        return False
    host = parts.hostname or ""
    if host == "localhost":
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True


def _what(message: str | bytes) -> str:
    """A message of Hobo's as the log names it: its audio by its length alone."""
    if isinstance(message, bytes):
        return f"audio ({len(message)} bytes)"
    return f"message {message[:200]!r}"


class TurnedAway(Exception):
    """Hobo will not take this bindle as it is set up, a wrong token being the one reason
    there is. Trying again would not change that: it tried every two seconds for ever."""


class State(Enum):
    OFFLINE = "offline"
    IDLE = "idle"  # waiting for the wake word
    LISTENING = "listening"  # streaming the command to Hobo
    WAITING = "waiting"  # Hobo is working; listening for the wake word or "stop"
    SPEAKING = "speaking"  # playing the reply; listening for the wake word or "stop"


class Bindle:
    def __init__(self, cfg: BindleConfig, audio: Audio, wake, connect=None,
                 camera=None) -> None:
        self.cfg, self.audio, self.wake = cfg, audio, wake
        self.camera = camera  # a `Camera`, or None: Hobo is then not offered one
        self._connect = connect
        self._chime = chime(CHIME_RATE, cfg.chime)  # b"" for none
        # A picture is two messages that must arrive together, and the microphone's
        # audio is sent all the while: one sender at a time.
        self._sending = asyncio.Lock()
        self._looks: set[asyncio.Task] = set()
        self.state = State.OFFLINE
        self._since = time.monotonic()
        self._ws = None
        self._rate = VOICE_RATE  # of the reply being played; Hobo says it in speak_start
        # The `turn` of that speak_start, None for what Hobo says unasked: on `played`.
        self._speech_turn: int | None = None
        self._reported_at = 0.0  # when Hobo was last told what is still to play
        self._reported = -1.0  # and what that was
        self._held = False  # Hobo has said to hold the reply: someone is talking over it
        self.ready = asyncio.Event()  # Hobo has accepted the bindle at least once
        self.turn_done = asyncio.Event()
        # Counts the wakes sent. Hobo marks what it sends with the number of the
        # wake it answers, so what is left of an interrupted turn can be told apart.
        self._turn = 0
        self._ending: asyncio.Task | None = None  # waits for the reply to have played
        self._pieces = 0  # pieces of speech put in the speaker so far: see _end_reply
        self.woke = False  # the wake word has been heard at least once
        # The turn under way is one the bindle began, by the wake word or by listening on:
        # it counts for `turn_done`, and what Hobo says unasked does not.
        self._own_turn = False
        self.trouble: str | None = None  # why the last turn went wrong, if it did
        self.last_error: str | None = None  # Hobo's last error message
        self._turned_away: str | None = None  # why Hobo would not take the bindle
        # How the turn is going, from the wake word on, for `trouble`.
        self._replied = False
        self._error: str | None = None
        self._heard = ""

    def _set(self, state: State) -> None:
        if state is not self.state:
            log.info("%s", state.value)
        self.state, self._since = state, time.monotonic()

    async def run(self) -> None:
        """Serve until cancelled. Raises TurnedAway if Hobo will not take the bindle."""
        link = asyncio.create_task(self._link())
        hearing = asyncio.create_task(self._hear())
        try:
            # The link ends only when Hobo has turned the bindle away.
            await asyncio.wait({link, hearing}, return_when=asyncio.FIRST_COMPLETED)
            for task in (link, hearing):
                if task.done():
                    task.result()
        finally:
            link.cancel()
            hearing.cancel()

    async def _hear(self) -> None:
        # Nothing heard before Hobo is there could be sent, and a recording
        # played in place of the microphone must not be used up waiting for it.
        await self.ready.wait()
        await self._microphone()

    async def _microphone(self) -> None:
        async for frame in self.audio.frames():
            if self.state is State.IDLE:
                if self.wake.detect(frame):
                    self._start_turn()
                    await self._send(encode(Msg.WAKE, turn=self._turn))
            elif self.state is State.LISTENING:
                await self._send(frame)
            elif self.cfg.interrupt and self.state in (State.WAITING, State.SPEAKING):
                if self.wake.detect(frame):
                    # The wake word over Hobo's work or its reply: another command
                    # in place of the one being answered.
                    log.info("interrupted")
                    self._hush()
                    self._start_turn()
                    await self._send(encode(Msg.WAKE, turn=self._turn, interrupted=True))
                elif self.state is State.WAITING or self._held or self.audio.cancels_echo:
                    # For Hobo to hear a "stop" in. Over a reply that needs the
                    # speaker's sound taken out, or Hobo would hear only itself. A reply
                    # that is held makes no sound to take out, and Hobo must hear the
                    # person finish to say what is to become of it.
                    await self._send(frame)
            if (self.state is State.SPEAKING and not self._held
                    and time.monotonic() - self._reported_at >= REPORT_SECONDS):
                await self._report()
            if (self.state in (State.LISTENING, State.WAITING)
                    and time.monotonic() - self._since > STUCK_SECONDS):
                log.warning("no answer from Hobo; giving up on this turn")
                self._finish_turn("Hobo did not answer")

    async def _send(self, message: str | bytes, then: bytes | None = None) -> None:
        """Send a message, and `then` right after it with nothing in between."""
        try:
            async with self._sending:
                await self._ws.send(message)
                if then is not None:
                    await self._ws.send(then)
        except Exception:  # noqa: BLE001 - the link task notices and reconnects
            log.debug("send failed")

    async def _report(self, done: bool = False) -> None:
        """Tell Hobo how much of what it sent to say the speaker still has to play (see
        protocol): what has changed since it was last told, and that it has all been
        played out (`done`)."""
        left = round(self.audio.left(), 2)
        self._reported_at = time.monotonic()
        if left == self._reported and not done:
            return
        self._reported = left
        about = {} if self._speech_turn is None else {"turn": self._speech_turn}
        await self._send(encode(Msg.PLAYED, left=left, **about, **({"done": True} if done else {})))

    async def _look(self, turn: int | None) -> None:
        """Take a picture for Hobo, which asked for one, or tell it why not."""
        mark = {} if turn is None else {"turn": turn}
        try:
            if self.camera is None:
                raise RuntimeError("this bindle has no camera")
            # In a thread: a camera takes a moment to open, and the microphone's audio
            # and Hobo's messages must go on meanwhile.
            picture = await asyncio.to_thread(self.camera.snap)
        except Exception as e:  # noqa: BLE001 - whatever the camera made of it, Hobo is told
            log.warning("could not take a picture: %s", e)
            await self._send(encode(Msg.IMAGE, failed=str(e) or type(e).__name__, **mark))
            return
        log.info("took a picture")
        await self._send(encode(Msg.IMAGE, **mark), then=picture)

    def _start_turn(self) -> None:
        self.woke = True
        self._own_turn = True
        self._turn += 1
        self._replied, self._error, self._heard = False, None, ""
        self._listening()

    def _listening(self) -> None:
        """Listen to what is said, with the chime: the person hears that the bindle is
        on and listens. The microphone's audio goes to Hobo all the same while it plays,
        or the first words of "hey hobo, lights off" said in one breath would be lost.
        Hobo is not misled by it: Silero scores the chime as next to no speech, and
        Whisper hears a command word for word with the chime under its first words, at
        full loudness and with no echo cancelling."""
        self._set(State.LISTENING)
        if self._chime:
            self.audio.play(self._chime, CHIME_RATE)

    def _stop_waiting(self) -> None:
        """Stop waiting for the reply to have played."""
        if self._ending:
            self._ending.cancel()
            self._ending = None  # at once: the next reply's end must not be taken for it

    def _hush(self) -> None:
        """Stop the speaker at once, and stop waiting for it to finish."""
        self._stop_waiting()
        self._held = False
        self.audio.stop()

    async def _listen_on(self) -> None:
        """Listen for what the person says next, as if the wake word had been said."""
        # A `pause` can still arrive in the moment before this, when the reply has played
        # out: Hobo takes the hold to be over once it is listened on, so it is.
        self._play_on()
        self._own_turn = True  # also after what was said unasked: the person answers it
        self._turn += 1
        # Announced before the state changes, so no audio can reach Hobo first.
        await self._send(encode(Msg.WAKE, turn=self._turn, follow_up=True))
        self._listening()

    async def _end_reply(self, listen: bool, trouble: str | None = None) -> None:
        """Let the reply play out, then listen for the answer or for the wake word. The
        microphone counts only once the speaker is quiet, or it would hear the reply."""
        turn = self._turn
        # Until the speaker is quiet, as on a board, not only until the reply has played:
        # what Hobo says unasked can come while it plays out, when the speaker runs behind
        # Hobo's reckoning of it, and the turn that ended then dropped the rest of that.
        while True:
            pieces = self._pieces
            await self.audio.drain()
            if self._pieces == pieces:
                break
        if turn == self._turn:
            await self._report(done=True)  # before the `wake` that listens on
        if listen and turn == self._turn:
            await asyncio.sleep(SETTLE_SECONDS)
        if turn != self._turn:
            return  # interrupted meanwhile: the next command is already being heard
        if listen:
            await self._listen_on()
        else:
            self._finish_turn(trouble)

    def _play_on(self) -> None:
        """Play what is left of a reply that was held, if one was."""
        self._held = False
        self.audio.resume()

    def _finish_turn(self, trouble: str | None = None) -> None:
        self._play_on()  # a reply held for someone talking, which never came or ended
        self.wake.reset()
        self._set(State.IDLE)
        self._turn_over(trouble)

    def _turn_over(self, trouble: str | None) -> None:
        """Note how the turn went. With a recording for a microphone, the bindle stops
        after one turn and says what went wrong. Not after what Hobo said unasked, which
        answers no command: a timer that rang as the recording began was taken for its
        turn, and the run ended before its command was heard."""
        if not self._own_turn:
            return
        self._own_turn = False
        if trouble is None and self._error:
            trouble = f"Hobo failed: {self._error}"
        if trouble is None and not self._replied:
            trouble = (f"Hobo heard {self._heard!r}, which it did not take as a command"
                       if self._heard else "Hobo heard no command")
        self.trouble = trouble
        self.turn_done.set()

    async def _link(self) -> None:
        """Keep a connection to Hobo and act on what it sends."""
        connect = self._connect
        if connect is None:
            import websockets

            # Once: a certificate authority that cannot be read is no lost link, to be
            # tried every two seconds for ever (`main` says so before it starts).
            secure = encryption(self.cfg)

            def connect():
                return websockets.connect(self.cfg.hobo_url, max_size=2**22, **secure)

        while True:
            broke = None  # a bug in acting on what Hobo sent, which ended the link
            try:
                async with connect() as ws:
                    has: dict = {"room": self.cfg.room} if self.cfg.room else {}
                    if self.camera:
                        has["camera"] = True
                    has["played"] = True  # it says how its speaker gets on (`_report`)
                    await ws.send(encode(Msg.HELLO, id=self.cfg.id, token=self.cfg.token,
                                         wake_word=model_name(self.cfg.wake_word), **has))
                    self._ws = ws
                    while True:
                        message = await self._receive(ws)
                        try:
                            await self._on_message(message)
                        except Exception:
                            # A bug, not a lost link (`_send` keeps those from here): said
                            # as one, with where it is. It was "connection to Hobo lost",
                            # with no traceback. The link is made again all the same, which
                            # puts the bindle back in a state it knows.
                            log.exception("could not act on Hobo's %s; connecting again",
                                          _what(message))
                            broke = (f"the bindle could not act on Hobo's {_what(message)}, "
                                     "by a bug: its traceback is in the log")
                            break
            except asyncio.CancelledError:
                raise
            except Exception as e:  # any failure means: try again, unless turned away
                if self._turned_away:
                    # Each bindle has a token of its own, and Hobo takes that one alone
                    # from it; Hobo's own lets in a bindle with none.
                    why = (f"Hobo at {self.cfg.hobo_url} turned the bindle away "
                           f"({self._turned_away}): `token` under [bindle] must be the one "
                           f"Hobo keeps for this bindle's id, \"{self.cfg.id}\", under "
                           "[bindles] in its secrets.toml, which `uv run hobo-bindle-token "
                           f"{self.cfg.id}` prints on Hobo's machine; or Hobo's [server] "
                           "token, if it keeps none for that id")
                    log.error("%s", why)
                    self.trouble = why
                    self.turn_done.set()  # a recording's turn is not coming either
                    raise TurnedAway(why) from e
                if isinstance(e, ssl.SSLCertVerificationError):
                    log.warning("Hobo's certificate is not one this bindle trusts (%s): it "
                                "needs Hobo's config/hobo-ca.pem, as `ca` under [bindle] or "
                                "in its config folder; retrying", e.verify_message)
                else:
                    log.warning("connection to Hobo lost (%s); retrying",
                                str(e) or type(e).__name__)
            self._ws = None
            await self._lost(broke)
            await asyncio.sleep(RECONNECT_SECONDS)

    async def _receive(self, ws) -> str | bytes:
        """Hobo's next message. A reply that stops coming is given up on, as a
        command is when Hobo goes quiet before replying."""
        while True:
            playing_out = self._ending and not self._ending.done()
            if self.state is not State.SPEAKING or playing_out:
                # A reply that has ended is not waited on for more, only played out.
                return await ws.recv()
            try:
                async with asyncio.timeout(STUCK_SECONDS):
                    return await ws.recv()  # cancelling recv() loses no message
            except TimeoutError:
                log.warning("Hobo stopped half-way through its reply; giving up on it")
                # A held reply would never play out, and this waits for it to.
                self._play_on()
                await self._end_reply(
                    listen=False, trouble="Hobo stopped half-way through its reply")

    async def _lost(self, broke: str | None = None) -> None:
        """The connection has gone, perhaps in the middle of a turn: lost, or ended by the
        bindle as it `broke`. A recording's turn broken by a bug said the connection to Hobo
        was lost."""
        mid_turn = self.state in (State.LISTENING, State.WAITING, State.SPEAKING)
        self._stop_waiting()
        self._set(State.OFFLINE)
        self._play_on()  # nobody is left to say so
        # What had arrived of a reply is still playing, and the wake word must not be
        # listened for over it once Hobo is back.
        try:
            await self.audio.drain()
        except Exception:  # reconnecting matters more than the speaker
            log.exception("could not wait for the speaker")
        if mid_turn:
            self._turn_over(broke or "the connection to Hobo was lost")

    async def _on_message(self, message: str | bytes) -> None:
        if isinstance(message, bytes):
            if self.state is State.SPEAKING and self._rate:
                self._pieces += 1
                self.audio.play(message, self._rate)
            return
        try:
            kind, data = decode(message)
        except ValueError:
            return
        if data.get("turn") not in (None, self._turn):
            # Left over from a turn that was interrupted. Its audio is not played either:
            # only a `speak_start` let through leads to speaking. A turn given up on
            # (STUCK_SECONDS) keeps its number: the bindle stops waiting for it, but a reply
            # that comes later for that turn is still played.
            log.debug("ignoring %s from an earlier turn", kind.value)
            return
        if kind is Msg.READY:
            self.wake.reset()
            self._set(State.IDLE)
            self.ready.set()
        elif kind is Msg.LISTENING_END:
            if self.state is State.LISTENING:  # not once the command has been given up on
                # The wake word that started this command is still in the model's ears,
                # and must not be taken for an interruption of it.
                self.wake.reset()
                self._set(State.WAITING)
        elif kind is Msg.TRANSCRIPT:
            self._heard = data.get("text") or ""
            log.info("heard: %s", self._heard or "(nothing)")
        elif kind is Msg.SPEAK_START:
            if self.state is State.LISTENING:
                # Hobo stops answering an earlier command when told of a new one,
                # but what it had sent by then still arrives. Playing it would stop the
                # new command from being heard.
                log.debug("ignoring the rest of an earlier reply")
                return
            rate = data.get("rate", VOICE_RATE)
            # As on a board: a reply at a rate that cannot be played is not, and the turn
            # goes on. Taken as a lost link (int("fast")) it was asked again, and at
            # nought it divided by it.
            playable = type(rate) is int and LEAST_RATE <= rate <= MOST_RATE
            self._rate = rate if playable else 0
            if not playable:
                log.warning("Hobo sent a reply at %r Hz, which cannot be played", rate)
            self._speech_turn = data.get("turn")
            self._reported_at, self._reported = time.monotonic(), -1.0
            self._set(State.SPEAKING)
        elif kind in (Msg.SPEAK_END, Msg.IDLE):
            if self.state is State.SPEAKING:
                if kind is Msg.IDLE:
                    # The turn is over, and the hold with it: a reply kept for someone
                    # who talked over it would otherwise never play out, nor end. Also
                    # one that had ended, held as it played out: the end waits for it.
                    self._play_on()
                # Also on idle: Hobo sends it when a reply breaks off half-way,
                # and listening again before that has played would hear itself.
                if self._ending and not self._ending.done():
                    # The reply has ended already and is playing out, and with it what
                    # Hobo said unasked after it, if it did.
                    return
                if kind is Msg.SPEAK_END:
                    self._replied = True
                # Not waited for here: a reply is sent faster than it is said, and a
                # `stop` from Hobo must get through while the rest of it plays.
                self._ending = asyncio.create_task(self._end_reply(
                    listen=kind is Msg.SPEAK_END and _is_set(data, "listen")))
            elif self.state is State.WAITING or (
                    kind is Msg.IDLE and self.state is State.LISTENING):
                # Idle while listening means nothing was said. The end of a reply while
                # listening is what is left of an earlier one, as above.
                self._finish_turn()
        elif kind is Msg.STOP:
            if self.state in (State.WAITING, State.SPEAKING):
                # Hobo heard "stop". With `listen`, more than that: it wants the
                # rest said again, now that it is quiet.
                log.info("stopped")
                self._hush()
                self._replied = True  # it did answer; being cut off is no trouble
                if _is_set(data, "listen"):
                    await self._listen_on()
                else:
                    self._finish_turn()
        elif kind is Msg.LOOK:
            # Not waited for here: Hobo may have more to say meanwhile, such as `stop`.
            look = asyncio.create_task(self._look(data.get("turn")))
            self._looks.add(look)
            look.add_done_callback(self._looks.discard)
        elif kind is Msg.PAUSE:
            if self.state in (State.WAITING, State.SPEAKING):
                # Someone is talking over the reply, or over Hobo's work on it. It is
                # kept, not dropped: Hobo says which it is to be when they have finished.
                log.info("holding the reply")
                self._held = True
                self.audio.pause()
        elif kind is Msg.RESUME:
            log.info("playing on")
            self._play_on()
        elif kind is Msg.ERROR:
            self._error = self.last_error = str(data.get("message"))
            if self.state is State.OFFLINE:  # before `ready`: it will not take the bindle
                self._turned_away = self.last_error
            log.error("hobo: %s", data.get("message"))
