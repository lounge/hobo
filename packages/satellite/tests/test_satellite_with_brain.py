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


def _rig(heard, keep_listening=False, **audio):
    """A satellite and a brain joined in memory. The brain hears `heard`, one text for
    each command in turn."""
    cfg = Config()
    cfg.conversation.keep_listening = keep_listening
    assistant = Assistant()
    heard = iter(heard)
    engine = Engine(
        cfg=cfg,
        stt=NS(transcribe=lambda pcm: next(heard)),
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

    rig = Rig([WAKE] + [SPEECH] * 3, connect=connect, word=WAKE, quiet=SILENCE, **audio)
    return rig, assistant, ends


async def test_a_command_and_the_quiet_after_it_with_keep_listening(monkeypatch):
    monkeypatch.setattr("satellite.client.SETTLE_SECONDS", 0.01)
    rig, assistant, ends = _rig(["lights off"], keep_listening=True)
    await rig.turn(timeout=5)
    [(to_satellite, to_brain)] = ends

    assert assistant.asked == ["lights off"]
    assert _kinds(to_satellite.got) == [
        (Msg.READY, {}), (Msg.LISTENING_END, {"turn": 1}),
        (Msg.TRANSCRIPT, {"text": "lights off", "turn": 1}),
        (Msg.SPEAK_START, {"rate": 24000, "turn": 1}), "audio",
        (Msg.SPEAK_END, {"listen": True, "turn": 1}),
        (Msg.IDLE, {"turn": 2}),  # nothing more was said
    ]
    wakes = [data for kind, data in (m for m in _kinds(to_brain.got) if m != "audio")
             if kind is Msg.WAKE]
    assert wakes == [{"turn": 1}, {"turn": 2, "follow_up": True}]
    assert rig.audio.played == [(VOICE, 24000)] and rig.audio.echoes == 0
    assert rig.satellite.state is State.IDLE and rig.satellite.trouble is None
    await rig.stop()


async def test_stop_said_with_the_wake_word_over_a_reply_silences_it(monkeypatch):
    monkeypatch.setattr("satellite.client.SETTLE_SECONDS", 0.01)
    # A reply that takes five seconds to play, and would be listened on after.
    rig, assistant, ends = _rig(["what is stockholm", "Stop."], keep_listening=True,
                                chunk_seconds=5.0)
    rig.start()
    while rig.satellite.state is not State.SPEAKING:
        await asyncio.sleep(0.001)
    rig.audio.say(WAKE, *[SPEECH] * 3)
    await rig.turn(timeout=3)  # well before the reply would have ended by itself
    [(to_satellite, to_brain)] = ends

    assert assistant.asked == ["what is stockholm"]  # "stop" is obeyed, not answered
    wakes = [data for kind, data in (m for m in _kinds(to_brain.got) if m != "audio")
             if kind is Msg.WAKE]
    # After the stop it listens on, as after any reply with keep_listening, and nothing
    # more is said.
    assert wakes == [{"turn": 1}, {"turn": 2, "interrupted": True},
                     {"turn": 3, "follow_up": True}]
    assert _kinds(to_satellite.got)[-2:] == [
        (Msg.STOP, {"listen": True, "turn": 2}), (Msg.IDLE, {"turn": 3})]
    # Silenced at the wake word; the brain's `stop` then finds nothing left to silence.
    assert rig.audio.stops == 2 and rig.satellite.state is State.IDLE
    await rig.stop()


async def test_a_plain_stop_over_a_reply_silences_it():
    # No wake word: the satellite takes its own voice out of what it hears, sends that
    # on while the reply plays, and the brain hears the "stop" in it.
    rig, assistant, ends = _rig(["what is stockholm", "Stop.", "Stop."], chunk_seconds=5.0,
                                cancels_echo=True)
    rig.start()
    while rig.satellite.state is not State.SPEAKING:
        await asyncio.sleep(0.001)
    rig.audio.say(*[SPEECH] * 10)
    await rig.turn(timeout=3)  # well before the reply would have ended by itself
    [(to_satellite, _)] = ends

    assert assistant.asked == ["what is stockholm"]
    # Cut off while the person is still speaking, so the rest is listened to: more of
    # the same, which is no command.
    stops = [m for m in _kinds(to_satellite.got) if m != "audio" and m[0] is Msg.STOP]
    assert stops == [(Msg.STOP, {"listen": True, "turn": 1})]
    assert _kinds(to_satellite.got)[-1] == (Msg.IDLE, {"turn": 2})
    assert rig.audio.stops == 1 and rig.satellite.state is State.IDLE
    assert rig.satellite.trouble is None
    await rig.stop()


async def test_after_a_stop_the_next_command_needs_no_wake_word_with_keep_listening():
    rig, assistant, _ = _rig(["what is stockholm", "Stop.", "lights off"],
                                keep_listening=True, chunk_seconds=5.0, cancels_echo=True)
    rig.start()
    while rig.satellite.state is not State.SPEAKING:
        await asyncio.sleep(0.001)
    rig.audio.say(*[SPEECH] * 3)
    while rig.audio.stops == 0 or rig.satellite.state is not State.LISTENING:
        await asyncio.sleep(0.001)  # stopped, and listening without having been idle
    assert State.IDLE not in rig.satellite.states[2:]
    rig.audio.chunk_seconds = 0.01
    rig.audio.say(*[SPEECH] * 3)
    while len(assistant.asked) < 2:
        await asyncio.sleep(0.001)
    assert assistant.asked == ["what is stockholm", "lights off"]
    await rig.stop()
