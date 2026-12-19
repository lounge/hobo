"""Text to speech with Kokoro (ONNX). Produces 16-bit mono PCM."""

from __future__ import annotations

import re

import numpy as np

from .config import TTSConfig
from .models import fetch

# A sentence ends at . ! ? followed by space; ignore decimals like "21.5".
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
# A sigh as a model may write one: "*sigh*", "*sighs heavily*", "(groan)".
_SIGH = re.compile(r"[*(\[]\s*(?:\w+\s+)?(?:sigh|groan)s?(?:\s+\w+)?\s*[*)\]]", re.IGNORECASE)
# The asterisks around a word, as in "*Ugh.*": the voice reads each out as "asterisk".
_STARS = re.compile(r"\*+(?=\w)|(?<=[\w.,!?])\*+")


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


def spoken(text: str) -> str:
    """A sentence as the voice is given it: without a sigh the model has written, for
    which the voice says "asterisk sigh asterisk", and without the asterisks around
    other words. The sigh is left out and not made a sound: one made of noise was
    tried, and was no sigh."""
    return " ".join(_STARS.sub("", _SIGH.sub(" ", text)).split())


def accent(voice: str) -> str:
    """How the words are sounded out for a Kokoro voice, whose name starts with its own:
    "b" British (bf_emma), "a" American (af_heart). A British voice given American
    sounds says "tomayto", "skedule" and "haf past seven". Replies are in English, so
    a voice of another language is given American English."""
    return "en-gb" if voice.startswith("b") else "en-us"


class KokoroTTS:
    def __init__(self, cfg: TTSConfig) -> None:
        from kokoro_onnx import Kokoro

        self.cfg = cfg
        self._kokoro = Kokoro(str(fetch("kokoro-v1.0.onnx")), str(fetch("voices-v1.0.bin")))
        self.sample_rate = 24000
        self.synthesize("Ready.")  # warm up, so the first real reply is not slow

    def synthesize(self, text: str) -> bytes:
        """Blocking; call it from a worker thread."""
        words = spoken(text)
        if not re.search(r"\w", words) and words != text.strip():
            return b""  # a sigh and nothing else
        samples, rate = self._kokoro.create(words, voice=self.cfg.voice, speed=self.cfg.speed,
                                            lang=accent(self.cfg.voice))
        self.sample_rate = rate
        return (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
