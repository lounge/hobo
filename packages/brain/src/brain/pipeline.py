"""One satellite's conversation: audio in, action, speech out."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from protocol import Msg, encode

from .config import Config
from .llm import Assistant
from .tts import Sentences
from .vad import Endpointer

log = logging.getLogger(__name__)

SPEAK_CHUNK_MS = 100


FILLERS = {"uh", "um", "hmm", "hm", "ah", "oh", "eh", "mm", "you", "the", "okay", "ok",
           "thank you", "thanks", "bye"}


# A reply whose last sentence is a question, whatever quote or emoji trails it.
ASKS = re.compile(r"\?[^\w.!?]*$")
# Not a command by itself, but a real answer to a question the assistant asked.
ANSWERS = {"okay", "ok"}


def is_command(text: str, answering: bool = False) -> bool:
    """False for an empty transcript or a lone filler sound, which Whisper also
    tends to invent from noise. `answering` is for the reply to a question."""
    words = "".join(c for c in text.lower() if c.isalpha() or c == " ").strip()
    return bool(words) and words not in (FILLERS - ANSWERS if answering else FILLERS)


class SpeechToText(Protocol):
    def transcribe(self, pcm: bytes) -> str: ...  # blocking; 16 kHz 16-bit mono


class TextToSpeech(Protocol):
    sample_rate: int

    def synthesize(self, text: str) -> bytes: ...  # blocking; 16-bit mono at sample_rate


@dataclass
class Engine:
    """The loaded models and the home, shared by all satellites."""

    cfg: Config
    stt: SpeechToText
    tts: TextToSpeech
    new_endpointer: Callable[[], Endpointer]
    new_assistant: Callable[[], Assistant]

    def __post_init__(self) -> None:
        # One request at a time per model; a second satellite simply waits its turn.
        self.stt_lock, self.tts_lock = asyncio.Lock(), asyncio.Lock()


class Session:
    def __init__(self, engine: Engine, send: Callable[[str | bytes], Awaitable[None]],
                 name: str = "satellite") -> None:
        self.engine = engine
        self.send = send
        self.name = name
        self.assistant = engine.new_assistant()
        self._endpointer: Endpointer | None = None
        self._answering = False  # listening for the answer to a question just asked
        self._asked = False  # the last reply ended in a question
        self._turn: asyncio.Task | None = None
        self._warm: asyncio.Task | None = None

    async def on_wake(self, follow_up: bool = False) -> None:
        """The satellite starts sending a command: after the wake word, or, as a
        `follow_up`, after playing a reply that asked for an answer."""
        # Listening on after a reply that asked nothing is for a new command, where a
        # lone "okay" is as empty as it is after the wake word.
        self._answering = follow_up and self._asked
        self._asked = False
        if self._turn and not self._turn.done():
            # A satellite only says the wake word was heard when it is idle, so it
            # has given up on the previous command. Stop answering that one.
            self._turn.cancel()
        self._endpointer = self.engine.new_endpointer()
        # An idle LLM answers its first request slowly. Wake it now, while the
        # person is still speaking, so it is at full speed when the command arrives.
        self._warm = asyncio.create_task(self._warm_up())

    async def _warm_up(self) -> None:
        try:
            await self.assistant.warm_up()
        except Exception as e:  # noqa: BLE001 - only an optimisation
            log.debug("warm-up failed: %s", e)

    async def on_audio(self, pcm: bytes) -> None:
        ep = self._endpointer
        if ep is None:
            return
        result = ep.feed(pcm)
        if result is None:
            return
        self._endpointer = None
        if result == "timeout":
            log.info("[%s] %s but no speech", self.name,
                     "a question" if self._answering else "wake word")
            await self.send(encode(Msg.IDLE))
        else:
            self._turn = asyncio.create_task(self._respond(bytes(ep.audio)))

    async def close(self) -> None:
        for task in (self._turn, self._warm):
            if task and not task.done():
                task.cancel()

    async def _respond(self, audio: bytes) -> None:
        try:
            await self._respond_inner(audio)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("[%s] turn failed", self.name)
            try:
                await self.send(encode(Msg.ERROR, message="Something went wrong."))
                await self.send(encode(Msg.IDLE))
            except Exception:  # noqa: BLE001 - the connection is probably gone
                log.debug("could not report the failure")

    async def _respond_inner(self, audio: bytes) -> None:
        e = self.engine
        start = time.perf_counter()
        since = lambda: (time.perf_counter() - start) * 1000
        await self.send(encode(Msg.LISTENING_END))

        async with e.stt_lock:
            text = await asyncio.to_thread(e.stt.transcribe, audio)
        stt_ms = since()
        await self.send(encode(Msg.TRANSCRIPT, text=text))
        if not is_command(text, self._answering):
            # Silence, a cough or a false wake word: stay quiet instead of asking "what?".
            await self.send(encode(Msg.IDLE))
            return

        # Speech is synthesized sentence by sentence while the LLM is still writing.
        sentences: asyncio.Queue[str | None] = asyncio.Queue()
        first_audio_ms: float | None = None

        async def speak() -> None:
            nonlocal first_audio_ms
            while (sentence := await sentences.get()) is not None:
                async with e.tts_lock:
                    pcm = await asyncio.to_thread(e.tts.synthesize, sentence)
                if first_audio_ms is None:
                    first_audio_ms = since()
                    await self.send(encode(Msg.SPEAK_START, rate=e.tts.sample_rate))
                step = e.tts.sample_rate * 2 * SPEAK_CHUNK_MS // 1000
                for i in range(0, len(pcm), step):
                    await self.send(pcm[i:i + step])

        speaker = asyncio.create_task(speak())
        splitter = Sentences()

        def on_text(delta: str) -> None:
            for sentence in splitter.feed(delta):
                sentences.put_nowait(sentence)

        try:
            turn = await self.assistant.ask(text, on_text=on_text)
            for sentence in splitter.flush():
                sentences.put_nowait(sentence)
            sentences.put_nowait(None)
            await speaker
        finally:
            # If the turn failed or was cancelled (the satellite went away), stop
            # talking instead of synthesizing the rest for nobody.
            speaker.cancel()
        if first_audio_ms is None:
            await self.send(encode(Msg.IDLE))
        else:
            # A reply that ends in a question is answered without a new wake word, and
            # with `keep_listening` so is every reply: the next command can follow at once.
            talk = e.cfg.conversation
            self._asked = talk.follow_up and bool(ASKS.search(turn.reply))
            await self.send(encode(Msg.SPEAK_END, listen=self._asked or talk.keep_listening))

        f = lambda v: "-" if v is None else f"{v:.0f}ms"
        tool_ms = None if turn.first_tool_at is None else stt_ms + turn.first_tool_at * 1000
        # Times count from the end of speech detection, which itself comes
        # end_silence_ms after the person stopped talking.
        log.info(
            "[%s] %r -> %s | %r | stt=%s tool=%s first_audio=%s total=%s (+%dms endpoint wait)",
            self.name, text, [c.name for c in turn.calls], turn.reply,
            f(stt_ms), f(tool_ms), f(first_audio_ms), f(since()), e.cfg.vad.end_silence_ms,
        )
