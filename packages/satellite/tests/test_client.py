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


async def test_a_reply_that_breaks_off_is_played_out_before_listening_again():
    audio, wake = FakeAudio([]), FakeWake()
    satellite = Satellite(SatelliteConfig(), audio, wake)
    await satellite._on_message(encode(Msg.SPEAK_START, rate=16000))
    await satellite._on_message(b"half a reply")
    await satellite._on_message(encode(Msg.ERROR, message="Something went wrong."))
    await satellite._on_message(encode(Msg.IDLE))
    assert audio.played == [(b"half a reply", 16000)] and audio.drained == 1
    assert satellite.state is State.IDLE

    await satellite._on_message(encode(Msg.IDLE))  # nothing was said this time
    assert audio.drained == 1


async def test_a_question_is_answered_without_the_wake_word(monkeypatch):
    monkeypatch.setattr("satellite.client.SETTLE_SECONDS", 0)

    class AskingBrain(FakeBrain):
        """Asks something back, then is content with the answer."""

        async def send(self, message):
            self.received.append(message)
            if isinstance(message, str) and decode(message)[0] is Msg.HELLO:
                self.outbox.put_nowait(encode(Msg.READY))
            elif isinstance(message, bytes) and message in (SPEECH, b"answer"):
                asking = message == SPEECH
                for m in (encode(Msg.LISTENING_END), encode(Msg.SPEAK_START, rate=24000),
                          b"which room?" if asking else b"done",
                          encode(Msg.SPEAK_END, listen=asking)):
                    self.outbox.put_nowait(m)

    brain, wake = AskingBrain(), FakeWake()
    audio = FakeAudio([QUIET] * 20 + [WAKE, SPEECH] + [QUIET] * 20 + [b"answer"] + [QUIET] * 20)

    @asynccontextmanager
    async def connect():
        yield brain

    satellite = Satellite(SatelliteConfig(), audio, wake, connect=connect)
    task = asyncio.create_task(satellite.run())
    await asyncio.wait_for(satellite.turn_done.wait(), 2)
    task.cancel()

    wakes = [decode(m)[1] for m in brain.received if isinstance(m, str)
             and decode(m)[0] is Msg.WAKE]
    assert wakes == [{}, {"follow_up": True}]
    assert b"answer" in brain.received and WAKE not in brain.received
    assert [pcm for pcm, _ in audio.played] == [b"which room?", b"done"]
    assert audio.drained == 2 and satellite.state is State.IDLE


class SilentBrain(FakeBrain):
    """Says it is ready and then never answers."""

    async def send(self, message):
        self.received.append(message)
        if isinstance(message, str) and decode(message)[0] is Msg.HELLO:
            self.outbox.put_nowait(encode(Msg.READY))


async def test_a_brain_that_goes_quiet_does_not_leave_the_satellite_stuck(monkeypatch):
    monkeypatch.setattr("satellite.client.STUCK_SECONDS", 0.02)
    brain = SilentBrain()
    audio = FakeAudio([QUIET] * 20 + [WAKE] + [SPEECH] * 60)

    @asynccontextmanager
    async def connect():
        yield brain

    satellite = Satellite(SatelliteConfig(), audio, FakeWake(), connect=connect)
    task = asyncio.create_task(satellite.run())
    await asyncio.wait_for(satellite.turn_done.wait(), 2)
    task.cancel()
    assert satellite.state is State.IDLE and SPEECH in brain.received


async def test_reconnects_when_the_brain_was_not_there(monkeypatch):
    monkeypatch.setattr("satellite.client.RECONNECT_SECONDS", 0.01)
    brain, attempts = FakeBrain(), []
    audio = FakeAudio([QUIET] * 40 + [WAKE, SPEECH, SPEECH])

    @asynccontextmanager
    async def connect():
        attempts.append(1)
        if len(attempts) < 3:
            raise ConnectionRefusedError
        yield brain

    satellite = Satellite(SatelliteConfig(), audio, FakeWake(), connect=connect)
    task = asyncio.create_task(satellite.run())
    await asyncio.wait_for(satellite.turn_done.wait(), 2)
    task.cancel()
    assert len(attempts) == 3 and audio.played == [(b"reply", 24000)]
