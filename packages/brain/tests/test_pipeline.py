"""A whole turn through Session, with stand-ins for the models."""

import asyncio
import json
from types import SimpleNamespace as NS

from brain.config import Config
from brain.llm import Turn
from brain.pipeline import Engine, Session
from brain.tts import Sentences


class FakeAssistant:
    def __init__(self, reply):
        self.reply, self.asked, self.warmed = reply, [], 0

    async def warm_up(self):
        self.warmed += 1

    async def ask(self, text, on_text=None):
        self.asked.append(text)
        for word in self.reply.split(" "):
            on_text(word + " ")
        return Turn(reply=self.reply)


def _session(heard, reply, results):
    """`results` is what the endpointer returns for each audio frame fed."""
    sent = []

    async def send(message):
        sent.append(message if isinstance(message, bytes) else json.loads(message))

    results = iter(results)
    endpointer = NS(audio=b"pcm", feed=lambda pcm: next(results))
    assistant = FakeAssistant(reply)
    engine = Engine(
        cfg=Config(),
        stt=NS(transcribe=lambda pcm: heard),
        tts=NS(sample_rate=24000, synthesize=lambda text: text.encode()),
        new_endpointer=lambda: endpointer,
        new_assistant=lambda: assistant,
    )
    return Session(engine, send), sent, assistant


async def test_full_turn_speaks_each_sentence():
    session, sent, assistant = _session("lights off", "Done. Anything else?", [None, "end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session.on_audio(b"b")
    await session._turn

    assert assistant.asked == ["lights off"] and assistant.warmed == 1
    assert [m["type"] for m in sent if isinstance(m, dict)] == [
        "listening_end", "transcript", "speak_start", "speak_end"]
    assert [m for m in sent if isinstance(m, bytes)] == [b"Done.", b"Anything else?"]


async def test_nothing_heard_goes_idle_without_asking():
    session, sent, assistant = _session("", "unused", ["end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == []
    assert [m["type"] for m in sent] == ["listening_end", "transcript", "idle"]


async def test_wake_word_without_speech_goes_idle():
    session, sent, _ = _session("", "", ["timeout"])
    await session.on_wake()
    await session.on_audio(b"a")
    assert sent == [{"type": "idle"}] and session._turn is None


async def test_audio_outside_a_turn_is_ignored():
    session, sent, _ = _session("x", "y", [])
    await session.on_audio(b"a")
    await asyncio.sleep(0)
    assert sent == []


async def test_filler_is_ignored():
    session, sent, assistant = _session("Uh.", "unused", ["end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == [] and sent[-1] == {"type": "idle"}


def test_sentences_split_streamed_text():
    s = Sentences()
    out = []
    for piece in ["It is 21", ".5 degrees. The lig", "hts are off! Ok"]:
        out += s.feed(piece)
    assert out == ["It is 21.5 degrees.", "The lights are off!"]
    assert s.flush() == ["Ok"] and s.flush() == []
