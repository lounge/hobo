"""Stand-ins for the microphone, the speaker, the wake word model and the brain, to drive
the satellite without audio hardware or a network."""

import asyncio
import time
from contextlib import asynccontextmanager, suppress

from protocol import Msg, decode, encode
from satellite.client import Satellite, State
from satellite.config import SatelliteConfig

WAKE, SPEECH, QUIET = b"wake", b"speech", b"quiet"
GONE = object()  # among what a brain says: the connection drops there


class FakeAudio:
    """A microphone that hears its frames and then quiet, and a speaker that takes time to
    play. Microphone audio sent to the brain while the speaker plays, or the wake word
    listened for over a reply the satellite is no longer in, is the satellite hearing its
    own reply, and is counted in `echoes`."""

    def __init__(self, frames=(), chunk_seconds=0.03, frame_seconds=0.002, quiet=QUIET,
                 cancels_echo=False):
        self.cancels_echo = cancels_echo
        self._frames = list(frames)
        self.chunk_seconds, self.frame_seconds, self.quiet = chunk_seconds, frame_seconds, quiet
        self.played, self.drains, self.echoes, self.stops = [], 0, 0, 0
        self.quiet_at = 0.0  # when the speaker falls silent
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
        self.quiet_at = max(self.quiet_at, time.monotonic()) + self.chunk_seconds

    async def drain(self):
        self.drains += 1
        while (left := self.quiet_at - time.monotonic()) > 0:  # stop() can cut it short
            await asyncio.sleep(min(left, 0.002))

    def stop(self):
        self.stops += 1
        self.quiet_at = 0.0

    def close(self):
        self.quiet_at = 0.0


class FakeWake:
    def __init__(self, audio=None, word=WAKE):
        self.audio, self.word, self.resets = audio, word, 0
        self.satellite = None  # set by the Rig

    def detect(self, frame):
        # During the reply the wake word is listened for on purpose: it interrupts.
        speaking = self.satellite and self.satellite.state is State.SPEAKING
        if getattr(self.audio, "playing", False) and not speaking:
            self.audio.echoes += 1
        return frame == self.word

    def reset(self):
        self.resets += 1


def is_audio(item):
    return isinstance(item, bytes)


def is_wake(item):
    return isinstance(item, tuple) and item[0] is Msg.WAKE


class Link:
    """One connection as the satellite sees it, with a test playing the brain."""

    def __init__(self, audio):
        self.audio = audio
        self.received = []  # what the satellite sent: (kind, data), or audio as bytes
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
            raise ConnectionError("the brain went away")
        self.events.append(("delivered", message))
        return message

    def say(self, *messages):
        """The brain sends these."""
        for message in messages:
            self._down.put_nowait(message)

    async def until(self, wanted):
        """The next thing the satellite sends that is `wanted`."""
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
    """What a brain sends for a command; with `turn=`, marked as for that turn."""
    return (encode(Msg.LISTENING_END, **turn), encode(Msg.TRANSCRIPT, text=heard, **turn),
            encode(Msg.SPEAK_START, rate=24000, **turn), text.encode(),
            encode(Msg.SPEAK_END, listen=listen, **turn))


class Recording(Satellite):
    """Remembers each state it passes through."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.states = [self.state]

    def _set(self, state):
        if state is not self.state:
            self.states.append(state)
        super()._set(state)


class Rig:
    """A satellite wired to fakes. Each of `brains` serves one connection, in turn: a
    coroutine function given the Link, or None for a brain that is not there."""

    def __init__(self, frames=(), brains=(), connect=None, word=WAKE, **audio):
        self.audio = FakeAudio(frames, **audio)
        self.wake = FakeWake(self.audio, word)
        self.links, self.attempts, self._brains = [], 0, []
        brains = list(brains)

        @asynccontextmanager
        async def connect_to_brain():
            self.attempts += 1
            brain = brains.pop(0) if brains else None
            if brain is None:
                raise ConnectionRefusedError
            link = Link(self.audio)
            self.links.append(link)
            task = asyncio.create_task(brain(link))
            self._brains.append(task)
            try:
                yield link
            finally:
                task.cancel()

        self.connect = connect or connect_to_brain
        self.satellite = Recording(SatelliteConfig(token="t"), self.audio, self.wake,
                                   connect=self.connect)
        self.wake.satellite = self.satellite
        self.task = None

    def start(self):
        self.task = asyncio.create_task(self.satellite.run())

    async def turn(self, timeout=2.0):
        """Wait for a turn to end, and then for the speaker to fall quiet, long enough to
        catch a satellite that listens over its own reply."""
        if self.task is None:
            self.start()
        try:
            await asyncio.wait_for(self.satellite.turn_done.wait(), timeout)
        except TimeoutError:
            self._raise_brain_failure()
            raise
        self.satellite.turn_done.clear()
        await asyncio.sleep(max(0.0, self.audio.quiet_at - time.monotonic()) + 0.02)
        self._raise_brain_failure()

    async def stop(self):
        self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task
        self._raise_brain_failure()

    def _raise_brain_failure(self):
        """A scripted brain that failed an assertion shows here, not as a timeout."""
        for task in self._brains:
            if task.done() and not task.cancelled() and task.exception():
                raise task.exception()
