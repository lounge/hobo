"""Stand-ins for the microphone, the speaker, the wake word model and Hobo, to drive
the bindle without audio hardware or a network."""

import asyncio
import time
from contextlib import asynccontextmanager, suppress

from bindle.client import Bindle, State
from bindle.config import BindleConfig
from protocol import Msg, decode, encode

WAKE, SPEECH, QUIET = b"wake", b"speech", b"quiet"
GONE = object()  # among what a hobo says: the connection drops there


class FakeAudio:
    """A microphone that hears its frames and then quiet, and a speaker that takes time to
    play. Microphone audio sent to Hobo while the speaker plays, or the wake word
    listened for over a reply the bindle is no longer in, is the bindle hearing its
    own reply, and is counted in `echoes`."""

    def __init__(self, frames=(), chunk_seconds=0.03, frame_seconds=0.002, quiet=QUIET,
                 cancels_echo=False):
        self.cancels_echo = cancels_echo
        self._frames = list(frames)
        self.chunk_seconds, self.frame_seconds, self.quiet = chunk_seconds, frame_seconds, quiet
        self.played, self.drains, self.echoes, self.stops = [], 0, 0, 0
        self.pauses, self.resumes = 0, 0
        self.held = None  # while paused: the seconds left to play
        self.quiet_at = 0.0  # when the speaker falls silent
        self.queued = 0.0  # seconds of audio put in so far, for drain()
        self.opened_at = None  # when the microphone was opened

    @property
    def playing(self):
        return time.monotonic() < self.quiet_at

    def say(self, *frames):
        """The microphone hears these next."""
        self._frames.extend(frames)

    async def frames(self):
        self.opened_at = time.monotonic()
        while True:
            yield self._frames.pop(0) if self._frames else self.quiet
            await asyncio.sleep(self.frame_seconds)

    def play(self, pcm, rate):
        self.played.append((pcm, rate))
        self.queued += self.chunk_seconds
        if self.held is not None:
            self.held += self.chunk_seconds
        else:
            self.quiet_at = max(self.quiet_at, time.monotonic()) + self.chunk_seconds

    def _left(self):
        """Seconds of what was put in that are still to be played."""
        return self.held if self.held is not None else max(0.0, self.quiet_at - time.monotonic())

    async def drain(self):
        """As the real speaker's: it waits for what was put in before it, not for what
        comes after, and a pause holds it up only while some of that is still to be
        played. Waiting for later audio, and for a pause that came once all had played,
        it took longer than the real one, which hid bugs that wait on it."""
        self.drains += 1
        until = self.queued
        # stop() cuts it short, and a pause makes it longer.
        while self.queued - self._left() < until - 1e-9:
            await asyncio.sleep(0.002)

    def stop(self):
        self.stops += 1
        self.quiet_at, self.held = 0.0, None

    def pause(self):
        if self.held is None:
            self.pauses += 1
            self.held, self.quiet_at = max(0.0, self.quiet_at - time.monotonic()), 0.0

    def resume(self):
        if self.held is not None:
            self.resumes += 1
            self.quiet_at, self.held = time.monotonic() + self.held, None

    def close(self):
        self.quiet_at = 0.0


class FakeWake:
    def __init__(self, audio=None, word=WAKE):
        self.audio, self.word, self.resets = audio, word, 0
        self.bindle = None  # set by the Rig

    def detect(self, frame):
        # During the reply the wake word is listened for on purpose: it interrupts.
        speaking = self.bindle and self.bindle.state is State.SPEAKING
        if getattr(self.audio, "playing", False) and not speaking:
            self.audio.echoes += 1
        return frame == self.word

    def reset(self):
        self.resets += 1


async def until(true, seconds=5.0):
    """Wait for something the bindle does in its own time. Not for ever: a bindle that
    never does it fails the test, where waiting on would hang every test after it."""
    async with asyncio.timeout(seconds):
        while not true():
            await asyncio.sleep(0.001)


def is_audio(item):
    return isinstance(item, bytes)


def is_wake(item):
    return isinstance(item, tuple) and item[0] is Msg.WAKE


class Link:
    """One connection as the bindle sees it, with a test playing Hobo."""

    def __init__(self, audio):
        self.audio = audio
        self.received = []  # what the bindle sent: (kind, data), or audio as bytes
        self.events = []  # ("sent", item) and ("delivered", message), in order
        self._up, self._down = asyncio.Queue(), asyncio.Queue()

    async def send(self, message):
        if isinstance(message, bytes) and self.audio.playing and not self.audio.cancels_echo:
            self.audio.echoes += 1
        item = message if isinstance(message, bytes) else decode(message)
        self.received.append(item)
        self.events.append(("sent", item))
        self._up.put_nowait(item)

    async def recv(self):
        message = await self._down.get()
        if message is GONE:
            raise ConnectionError("Hobo went away")
        self.events.append(("delivered", message))
        return message

    def say(self, *messages):
        """Hobo sends these."""
        for message in messages:
            self._down.put_nowait(message)

    async def until(self, wanted):
        """The next thing the bindle sends that is `wanted`."""
        while not wanted(item := await self._up.get()):
            pass
        return item

    def wakes(self):
        return [item[1] for item in self.received if is_wake(item)]


async def greet(link):
    kind, _ = await link.until(lambda item: True)
    assert kind is Msg.HELLO
    link.say(encode(Msg.READY))


async def command(link):
    """Waits for a wake and the start of the command after it; returns the wake's fields."""
    _, data = await link.until(is_wake)
    await link.until(is_audio)
    return data


def reply(text="Done.", listen=False, heard="lights off", **turn):
    """What a hobo sends for a command; with `turn=`, marked as for that turn."""
    return (encode(Msg.LISTENING_END, **turn), encode(Msg.TRANSCRIPT, text=heard, **turn),
            encode(Msg.SPEAK_START, rate=24000, **turn), text.encode(),
            encode(Msg.SPEAK_END, listen=listen, **turn))


class Recording(Bindle):
    """Remembers each state it passes through."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.states = [self.state]

    def _set(self, state):
        if state is not self.state:
            self.states.append(state)
        super()._set(state)


class Rig:
    """A bindle wired to fakes. Each of `hobos` serves one connection, in turn: a
    coroutine function given the Link, or None for a hobo that is not there."""

    def __init__(self, frames=(), hobos=(), connect=None, word=WAKE, chime=False, **audio):
        self.audio = FakeAudio(frames, **audio)
        self.wake = FakeWake(self.audio, word)
        self.links, self.attempts, self._hobos = [], 0, []
        hobos = list(hobos)

        @asynccontextmanager
        async def connect_to_hobo():
            self.attempts += 1
            hobo = hobos.pop(0) if hobos else None
            if hobo is None:
                raise ConnectionRefusedError
            link = Link(self.audio)
            self.links.append(link)
            task = asyncio.create_task(hobo(link))
            self._hobos.append(task)
            try:
                yield link
            finally:
                task.cancel()

        self.connect = connect or connect_to_hobo
        # Without the chime unless asked for: what the speaker plays is then the reply alone.
        self.bindle = Recording(BindleConfig(id="mac", token="t", chime=chime), self.audio,
                                self.wake, connect=self.connect)
        self.wake.bindle = self.bindle
        self.task = None

    def start(self):
        self.task = asyncio.create_task(self.bindle.run())

    async def turn(self, timeout=2.0):
        """Wait for a turn to end, and then for the speaker to fall quiet, long enough to
        catch a bindle that listens over its own reply."""
        if self.task is None:
            self.start()
        try:
            await asyncio.wait_for(self.bindle.turn_done.wait(), timeout)
        except TimeoutError:
            self._raise_hobo_failure()
            raise
        self.bindle.turn_done.clear()
        await asyncio.sleep(max(0.0, self.audio.quiet_at - time.monotonic()) + 0.02)
        self._raise_hobo_failure()

    async def stop(self):
        self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task
        self._raise_hobo_failure()

    def _raise_hobo_failure(self):
        """A scripted hobo that failed an assertion shows here, not as a timeout."""
        for task in self._hobos:
            if task.done() and not task.cancelled() and task.exception():
                raise task.exception()
