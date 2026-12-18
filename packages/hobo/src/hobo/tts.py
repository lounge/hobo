"""Text to speech with Kokoro (ONNX). Produces 16-bit mono PCM."""

from __future__ import annotations

import functools
import logging
import re
import wave

import numpy as np

from .config import TTSConfig
from .models import fetch

log = logging.getLogger(__name__)

CHIME_SECONDS = 5.0  # of a sound of one's own, at most: it comes before every timer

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


def chime(rate: int, sound: bool | str = True) -> bytes:
    """The sound that goes before what Hobo says without having been asked, as 16-bit
    mono PCM: a voice out of nowhere is missed by someone across the room, and startles
    someone beside it. `sound` is `chime` under `[timers]` in the config: false for
    none, the path of a WAV file for that, and otherwise two rising notes."""
    if sound is False:
        return b""
    if isinstance(sound, str) and sound:
        return _own_chime(sound, rate)
    notes = []
    for pitch in (880.0, 1318.5):
        t = np.arange(int(rate * 0.16)) / rate
        # Each note fades in fast and rings out, so that neither end of it clicks.
        fade = np.minimum(t / 0.01, 1.0) * np.exp(-t / 0.07)
        notes.append(0.3 * np.sin(2 * np.pi * pitch * t) * fade)
    notes.append(np.zeros(int(rate * 0.15)))  # a breath before the words
    return (np.concatenate(notes) * 32767).astype(np.int16).tobytes()


@functools.cache  # read once, and if it cannot be, said so once
def _own_chime(path: str, rate: int) -> bytes:
    try:
        with wave.open(path, "rb") as w:
            if w.getsampwidth() != 2:
                raise ValueError("it is not 16-bit")
            channels, own_rate = w.getnchannels(), w.getframerate()
            samples = np.frombuffer(w.readframes(int(own_rate * CHIME_SECONDS)), dtype=np.int16)
    except (OSError, EOFError, ValueError, wave.Error) as e:
        # A timer still has to be noticed: the notes that come with Hobo, then.
        log.warning("cannot play %s as the chime (%s); using the usual one", path, e)
        return chime(rate)
    samples = samples.reshape(-1, channels).mean(axis=1)  # both ears as one
    if own_rate != rate and len(samples):
        at = np.linspace(0, len(samples) - 1, max(1, round(len(samples) * rate / own_rate)))
        samples = np.interp(at, np.arange(len(samples)), samples)
    return samples.astype(np.int16).tobytes()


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
                                            lang="en-us")
        self.sample_rate = rate
        return (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
