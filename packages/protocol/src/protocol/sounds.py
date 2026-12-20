"""The sounds by which a person hears the assistant turn to them. The chime: a bindle
plays it as it starts listening, and Hobo before what it says unasked, such as a
reminder. The ring: Hobo's alone, before a timer or an alarm that has run out. Here,
where both sides find them, so that the chime is the same sound on both, and a sound of
one's own is read the same way for each. A bindle on an ESP32-S3 board is given its
chime from here too, by `hobo-board-setup`."""

from __future__ import annotations

import functools
import logging
import wave
from collections.abc import Callable

import numpy as np

log = logging.getLogger(__name__)

OWN_SECONDS = 5.0  # of a sound of one's own, at most
RING_TIMES = 10


def chime(rate: int, sound: bool | str = True) -> bytes:
    """The chime as 16-bit mono PCM at `rate`: a voice out of nowhere is missed by
    someone across the room, and startles someone beside it, and a bindle that says
    nothing as it listens leaves them wondering whether it heard. `sound` is `chime`
    under `[bindle]` or `[timers]` in the config: false for none, the path of a WAV file
    for that, and otherwise two soft rising notes."""
    return _sound(sound, rate, _notes)


def ring(rate: int, sound: bool | str = True, times: int = RING_TIMES) -> bytes:
    """The ring of a timer or an alarm that has run out, as 16-bit mono PCM at `rate`:
    `times` rings, each of them two short high beeps and a rest, as a kitchen timer
    goes. A chime and the words, said once, are missed by someone in the next room.
    `sound` is `ring` under `[timers]`: false for none, the path of a WAV file for one
    ring of that."""
    return _sound(sound, rate, _beeps) * max(0, times)


def _sound(sound: bool | str, rate: int, usual: Callable[[int], bytes]) -> bytes:
    if sound is False:
        return b""
    if isinstance(sound, str) and sound:
        own = _own(sound, rate)
        if own is not None:
            return own
    return usual(rate)


def _notes(rate: int) -> bytes:
    notes = []
    length = 0.16
    for pitch in (880.0, 1318.5):
        t = np.arange(int(rate * length)) / rate
        # Each note fades in fast and rings out, and fades to nothing in its last 10 ms,
        # so that neither end of it clicks: rung out alone it was still at a tenth there.
        fade = np.minimum(np.minimum(t, length - t) / 0.01, 1.0) * np.exp(-t / 0.07)
        notes.append(0.3 * np.sin(2 * np.pi * pitch * t) * fade)
    notes.append(np.zeros(int(rate * 0.15)))  # a breath before the words
    return _pcm(np.concatenate(notes))


def _beeps(rate: int) -> bytes:
    """One ring: two beeps, high and with an edge, to be nothing like the chime's notes."""
    length = 0.1
    t = np.arange(int(rate * length)) / rate
    # Quick to rise and to fall, so that neither end of a beep clicks.
    fade = np.minimum(1.0, np.minimum(t / 0.005, (length - t) / 0.015))
    tone = np.sin(2 * np.pi * 1760 * t) + 0.2 * np.sin(2 * np.pi * 3520 * t)
    beep = 0.35 * tone / 1.2 * fade
    gap, rest = np.zeros(int(rate * 0.07)), np.zeros(int(rate * 0.5))
    return _pcm(np.concatenate([beep, gap, beep, rest]))


def _pcm(samples: np.ndarray) -> bytes:
    return (samples * 32767).astype(np.int16).tobytes()


@functools.cache  # read once, and if it cannot be, said so once
def _own(path: str, rate: int) -> bytes | None:
    """A WAV file of one's own, made to fit `rate`; None if it cannot be played."""
    try:
        return own(path, rate)
    except ValueError as e:
        # A timer still has to be noticed, and a bindle heard to listen: the usual
        # sound, then.
        log.warning("cannot play %s (%s); using the usual sound", path, e)
        return None


def own(path: str, rate: int) -> bytes:
    """A WAV file of one's own as 16-bit mono PCM at `rate`, its first `OWN_SECONDS`.
    Raises ValueError, saying why, if it cannot be played: where there is someone to put
    it right, as there is setting up a board."""
    try:
        with wave.open(path, "rb") as w:
            if w.getsampwidth() != 2:
                raise ValueError("it is not 16-bit")
            channels, own_rate = w.getnchannels(), w.getframerate()
            samples = np.frombuffer(w.readframes(int(own_rate * OWN_SECONDS)), dtype=np.int16)
    except (OSError, EOFError, wave.Error) as e:
        raise ValueError(str(e) or type(e).__name__) from None
    samples = samples.reshape(-1, channels).mean(axis=1)  # both ears as one
    if own_rate != rate and len(samples):
        at = np.linspace(0, len(samples) - 1, max(1, round(len(samples) * rate / own_rate)))
        samples = np.interp(at, np.arange(len(samples)), samples)
    return samples.astype(np.int16).tobytes()
