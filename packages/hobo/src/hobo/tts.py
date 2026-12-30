"""Text to speech with Kokoro (ONNX). Produces 16-bit mono PCM."""

from __future__ import annotations

import re

import numpy as np

from .config import TTSConfig
from .models import fetch
from .words import in_words

# A sentence ends at . ! ? followed by space; ignore decimals like "21.5".
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
# A sigh as a model may write one: "*sigh*", "*sighs heavily*", "(groan)".
_SIGH = re.compile(r"[*(\[]\s*(?:\w+\s+)?(?:sigh|groan)s?(?:\s+\w+)?\s*[*)\]]", re.IGNORECASE)
# The asterisks around a word, as in "*Ugh.*": the voice reads each out as "asterisk".
_STARS = re.compile(r"\*+(?=\w)|(?<=[\w.,!?])\*+")
# A time of day as the model writes it: "18:30", "09:00", "9:00 AM", "7 p.m.", "9am", with
# the "o'clock" it may put after it. Not "1:30:00", how long, nor "21.5", a number. The dot
# after "a.m." is left when it may end the sentence.
_CLOCK = (r"(?<![\d:.])(?:(\d{1,2}):(\d{2})(?![:\d])(?:\s*([ap])\.?\s?m\b(?:\.(?=[,;:]))?)?"
          r"|(\d{1,2})\s*([ap])\.?\s?m\b(?:\.(?=[,;:]))?)(?:\s*o'?clock\b)?")
_TIME = re.compile(_CLOCK, re.IGNORECASE)
# Two of them as a span: "12:00–13:00" is "twelve o'clock to thirteen o'clock".
_SPAN = re.compile(rf"({_CLOCK})\s*[-–—]\s*(?={_CLOCK})", re.IGNORECASE)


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


def spoken(text: str, clock: int = 24) -> str:
    """A sentence as the voice is given it: without a sigh the model has written, for
    which the voice says "asterisk sigh asterisk", and without the asterisks around
    other words. The sigh is left out and not made a sound: one made of noise was
    tried, and was no sigh. And with the times of day in words (`said_time`)."""
    text = _SPAN.sub(r"\1 to ", text)
    text = _TIME.sub(lambda m: said_time(m, clock) or m[0], text)
    return " ".join(_STARS.sub("", _SIGH.sub(" ", text)).split())


def said_time(found: re.Match, clock: int = 24) -> str:
    """A time of day `_TIME` found, in words as `[timers] clock` has it said: on the
    24-hour clock "nine o'clock", "eighteen thirty", "twenty-one oh five". The voice reads
    the figures one by one ("nine zero zero"), and the model, told to say a time as
    written, still wrote "9:00 AM", which on the 24-hour clock is said as its hours. On the
    12-hour clock, "six thirty PM". "" for no time of day ("25:00", "13 pm")."""
    hour = int(found[1] or found[4])
    minute = int(found[2] or 0)
    half = (found[3] or found[5] or "").lower()
    if minute > 59 or hour > 24 or (half and not 1 <= hour <= 12):
        return ""
    if half:
        hour = hour % 12 + (12 if half == "p" else 0)
    hour %= 24
    if hour == minute == 0:
        return "midnight"
    if clock == 12 and (half or hour >= 12 or hour == 0):
        half = "PM" if hour >= 12 else "AM"
        hour = hour % 12 or 12
    else:
        half = ""
    minutes = (" o'clock" if not half else "") if minute == 0 else (
        f" oh {in_words(minute)}" if minute < 10 else f" {in_words(minute)}")
    return f"{in_words(hour)}{minutes}{f' {half}' if half else ''}"


def accent(voice: str) -> str:
    """How the words are sounded out for a Kokoro voice, whose name starts with its own:
    "b" British (bf_emma), "a" American (af_heart). A British voice given American
    sounds says "tomayto", "skedule" and "haf past seven". Replies are in English, so
    a voice of another language is given American English."""
    return "en-gb" if voice.startswith("b") else "en-us"


class KokoroTTS:
    def __init__(self, cfg: TTSConfig, clock: int = 24) -> None:
        from kokoro_onnx import Kokoro

        self.cfg = cfg
        self.clock = clock  # `[timers] clock`, how a time of day is said (`spoken`)
        self._kokoro = Kokoro(str(fetch("kokoro-v1.0.onnx")), str(fetch("voices-v1.0.bin")))
        self.sample_rate = 24000
        self.synthesize("Ready.")  # warm up, so the first real reply is not slow

    def synthesize(self, text: str) -> bytes:
        """Blocking; call it from a worker thread."""
        words = spoken(text, self.clock)
        if not re.search(r"\w", words) and words != text.strip():
            return b""  # a sigh and nothing else
        samples, rate = self._kokoro.create(words, voice=self.cfg.voice, speed=self.cfg.speed,
                                            lang=accent(self.cfg.voice))
        self.sample_rate = rate
        return (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
