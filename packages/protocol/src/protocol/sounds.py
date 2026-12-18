"""The chime: the sound by which a person hears that the assistant turns to them. Hobo
plays it before what it says unasked (a timer that has run out), and a bindle as it
starts listening. Here, where both sides find it, so that the two are the same sound."""

from __future__ import annotations

import functools
import logging
import wave

import numpy as np

log = logging.getLogger(__name__)

CHIME_SECONDS = 5.0  # of a sound of one's own, at most: it comes before every timer


def chime(rate: int, sound: bool | str = True) -> bytes:
    """The chime as 16-bit mono PCM at `rate`: a voice out of nowhere is missed by
    someone across the room, and startles someone beside it, and a bindle that says
    nothing as it listens leaves them wondering whether it heard. `sound` is `chime`
    under `[timers]` or `[bindle]` in the config: false for none, the path of a WAV
    file for that, and otherwise two rising notes."""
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
        # A timer, or a bindle that listens, still has to be noticed: the usual notes, then.
        log.warning("cannot play %s as the chime (%s); using the usual one", path, e)
        return chime(rate)
    samples = samples.reshape(-1, channels).mean(axis=1)  # both ears as one
    if own_rate != rate and len(samples):
        at = np.linspace(0, len(samples) - 1, max(1, round(len(samples) * rate / own_rate)))
        samples = np.interp(at, np.arange(len(samples)), samples)
    return samples.astype(np.int16).tobytes()
