"""Voice messages, Ogg Opus, made from Hobo's voice and heard back as Whisper takes them."""

import numpy as np
import pytest
from hobo import opus


def _tone(rate: int, seconds: float = 1.0) -> np.ndarray:
    return (np.sin(np.arange(int(rate * seconds)) * 2 * np.pi * 220 / rate) * 8000).astype(
        np.int16)


def _loudness(pcm: np.ndarray) -> float:
    return float(np.sqrt(np.mean(pcm.astype(np.float64) ** 2)))


@pytest.mark.parametrize("rate", [24000, 22050])  # Kokoro's, and one Opus does not take
def test_a_voice_message_is_made_and_heard_back(rate):
    tone = _tone(rate)
    made = opus.encode(tone.tobytes(), rate)
    assert made[:4] == b"OggS"
    back = np.frombuffer(opus.decode(made), np.int16)
    assert abs(back.size - 16000) < 400  # a second, at the 16 kHz Whisper hears
    assert 0.7 < _loudness(back) / _loudness(tone) < 1.3  # the voice, not silence


@pytest.mark.parametrize("sound", [b"", b"no sound in it", b"\xff\xd8\xff\xe0 a picture"])
def test_what_is_no_sound_is_refused(sound):
    with pytest.raises(ValueError):
        opus.decode(sound)
