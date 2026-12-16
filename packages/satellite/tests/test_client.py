"""The satellite state machine, with a scripted brain and no audio hardware."""

import asyncio
from contextlib import asynccontextmanager

from protocol import Msg, decode, encode
from satellite.client import Satellite, State
from satellite.config import SatelliteConfig

WAKE, SPEECH, QUIET = b"wake", b"speech", b"quiet"


class FakeAudio:
    def __init__(self, script):
        self.script, self.played, self.drained = script, [], 0

    async def frames(self):
        for frame in self.script:
            yield frame
            await asyncio.sleep(0.001)
        await asyncio.Event().wait()  # microphone stays open

    def play(self, pcm, rate):
        self.played.append((pcm, rate))

    async def drain(self):
        self.drained += 1

    def close(self): ...


class FakeWake:
    resets = 0

    def detect(self, frame):
        return frame == WAKE

    def reset(self):
        self.resets += 1


class FakeBrain:
    """Answers the first audio frame after a wake with a spoken reply."""

    def __init__(self):
        self.received, self.outbox = [], asyncio.Queue()
        self.answered = False

    async def send(self, message):
        self.received.append(message)
        if isinstance(message, str) and decode(message)[0] is Msg.HELLO:
            self.outbox.put_nowait(encode(Msg.READY))
        elif isinstance(message, bytes) and not self.answered:
            self.answered = True
            for m in (encode(Msg.LISTENING_END), encode(Msg.TRANSCRIPT, text="hi"),
                      encode(Msg.SPEAK_START, rate=24000), b"reply", encode(Msg.SPEAK_END)):
                self.outbox.put_nowait(m)

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.outbox.get()


async def test_one_turn():
    brain, wake = FakeBrain(), FakeWake()
    audio = FakeAudio([QUIET] * 20 + [WAKE, SPEECH, SPEECH, QUIET])

    @asynccontextmanager
    async def connect():
        yield brain

    satellite = Satellite(SatelliteConfig(token="t"), audio, wake, connect=connect)
    task = asyncio.create_task(satellite.run())
    await asyncio.wait_for(satellite.turn_done.wait(), 2)
    task.cancel()

    kinds = [decode(m)[0] if isinstance(m, str) else m for m in brain.received]
    # Nothing is sent before the wake word; then the command audio, and no more
    # once the brain says it has heard enough.
    assert kinds[:3] == [Msg.HELLO, Msg.WAKE, SPEECH]
    assert QUIET not in kinds and WAKE not in kinds
    assert audio.played == [(b"reply", 24000)] and audio.drained == 1
    assert satellite.state is State.IDLE and wake.resets == 2  # on ready and after the turn
