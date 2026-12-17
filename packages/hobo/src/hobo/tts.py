"""Text to speech with Kokoro (ONNX). Produces 16-bit mono PCM."""

from __future__ import annotations

import re

import numpy as np

from .config import TTSConfig
from .models import fetch

# A sentence ends at . ! ? followed by space; ignore decimals like "21.5".
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


class Sentences:
    """Cuts streamed text into sentences, so speech can start before the reply is complete."""

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, text: str) -> list[str]:
        self._buf += text
        parts = _SENTENCE_END.split(self._buf)
        self._buf = parts.pop()
        return [p.strip() for p in parts if p.strip()]

    def flush(self) -> list[str]:
        rest, self._buf = self._buf.strip(), ""
        return [rest] if rest else []


class KokoroTTS:
    def __init__(self, cfg: TTSConfig) -> None:
        from kokoro_onnx import Kokoro

        self.cfg = cfg
        self._kokoro = Kokoro(str(fetch("kokoro-v1.0.onnx")), str(fetch("voices-v1.0.bin")))
        self.sample_rate = 24000
        self.synthesize("Ready.")  # warm up, so the first real reply is not slow

    def synthesize(self, text: str) -> bytes:
        """Blocking; call it from a worker thread."""
        samples, rate = self._kokoro.create(text, voice=self.cfg.voice, speed=self.cfg.speed,
                                            lang="en-us")
        self.sample_rate = rate
        return (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
