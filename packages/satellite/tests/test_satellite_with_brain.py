"""The satellite against the brain's own server and session code, over a connection held in
memory, with stand-ins for the speech models and the LLM."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

from brain.config import Config
from brain.llm import Turn
from brain.pipeline import Engine
from brain.server import handle
from brain.vad import Endpointer
from protocol import MIC_FRAME_SAMPLES, Msg, decode
from satellite.client import State
from satellite_rig import Rig
from websockets.exceptions import ConnectionClosedOK

SILENCE = bytes(MIC_FRAME_SAMPLES * 2)
SPEECH = b"\x00\x10" * MIC_FRAME_SAMPLES
WAKE = b"\x00\x20" * MIC_FRAME_SAMPLES
VOICE = b"\x01\x00" * 2400  # what the stand-in for the voice says for any sentence
CLOSED = object()


class End:
    """One end of a connection held in memory; `got` is what arrived at it. Given the
    satellite's audio, microphone audio sent while the speaker plays counts as an echo."""

    def __init__(self, audio=None):
        self.inbox, self.other, self.got, self.audio = asyncio.Queue(), None, [], audio

    async def send(self, message):
        if self.audio and isinstance(message, bytes) and self.audio.playing:
            self.audio.echoes += 1
        self.other.inbox.put_nowait(message)

    async def recv(self):
        message = await self.inbox.get()
        if message is CLOSED:
            self.inbox.put_nowait(CLOSED)
            raise ConnectionClosedOK(None, None)
        self.got.append(message)
        return message

    async def close(self, code=1000, reason=""):
        for end in (self, self.other):
            end.inbox.put_nowait(CLOSED)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return await self.recv()
        except ConnectionClosedOK:
            raise StopAsyncIteration from None


class Assistant:
    def __init__(self):
        self.asked = []

    async def warm_up(self):
        pass

    async def ask(self, text, on_text=None):
        self.asked.append(text)
        on_text("Done.")
        return Turn(reply="Done.")


def _kinds(messages):
    return ["audio" if isinstance(m, bytes) else decode(m) for m in messages]


async def test_a_command_and_the_quiet_after_it_with_keep_listening(monkeypatch):
    monkeypatch.setattr("satellite.client.SETTLE_SECONDS", 0.01)
    cfg = Config()
    cfg.conversation.keep_listening = True
    assistant = Assistant()
    engine = Engine(
        cfg=cfg,
        stt=NS(transcribe=lambda pcm: "lights off"),
        tts=NS(sample_rate=24000, synthesize=lambda text: VOICE),
        # The brain's own end-of-speech logic, told what is speech by the frames' content.
        new_endpointer=lambda: Endpointer(cfg.vad, lambda chunk: float(any(chunk)),
                                          len(SILENCE)),
        new_assistant=lambda: assistant,
    )
    ends = []

    @asynccontextmanager
    async def connect():
        satellite_end, brain_end = End(rig.audio), End()
        satellite_end.other, brain_end.other = brain_end, satellite_end
        ends.append((satellite_end, brain_end))
        server = asyncio.create_task(handle(brain_end, engine))
        try:
            yield satellite_end
        finally:
            server.cancel()

    rig = Rig([WAKE] + [SPEECH] * 3, connect=connect, word=WAKE, quiet=SILENCE)
    await rig.turn(timeout=5)
    [(to_satellite, to_brain)] = ends

    assert assistant.asked == ["lights off"]
    assert _kinds(to_satellite.got) == [
        (Msg.READY, {}), (Msg.LISTENING_END, {}), (Msg.TRANSCRIPT, {"text": "lights off"}),
        (Msg.SPEAK_START, {"rate": 24000}), "audio", (Msg.SPEAK_END, {"listen": True}),
        (Msg.IDLE, {}),  # nothing more was said
    ]
    wakes = [data for kind, data in (m for m in _kinds(to_brain.got) if m != "audio")
             if kind is Msg.WAKE]
    assert wakes == [{}, {"follow_up": True}]
    assert rig.audio.played == [(VOICE, 24000)] and rig.audio.echoes == 0
    assert rig.satellite.state is State.IDLE and rig.satellite.trouble is None
    await rig.stop()
