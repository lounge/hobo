"""The firmware's resampler (`main/resample.c`), built for this machine and measured: what the
board's speaker is given at Hobo's 24 kHz (the voice, the chime, the ring), made into the
16 kHz its sound runs at for echo cancelling (`main/sound.c`). Needs a C compiler for this
machine: skipped without."""

import math
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

FIRMWARE = Path(__file__).resolve().parents[1]
MAIN = FIRMWARE / "main"
HEADER = (MAIN / "resample.h").read_text()
BOARD = 16000  # what main/sound.c runs at
VOICE = 24000  # what Hobo sends


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    if not (cc := shutil.which("cc")):
        pytest.skip("no C compiler for this machine")
    out = tmp_path_factory.mktemp("resample") / "resample"
    # Its warnings fail here too, as main/ fails on them for the board.
    subprocess.run([cc, "-std=gnu17", "-O2", "-Wall", "-Wextra", "-Werror", f"-iquote{MAIN}",
                    str(FIRMWARE / "tests" / "resample_on_host.c"), str(MAIN / "resample.c"),
                    "-lm", "-o", str(out)], check=True)
    return out


def resampled(built: Path, pcm: np.ndarray, rate: int, to: int = BOARD,
              chunk: int = 960) -> np.ndarray:
    """`pcm` at `rate` made into `to`, given `chunk` at a time: 960 is the speaker's 40 ms
    step at 24 kHz (audio.c)."""
    run = subprocess.run([built, str(rate), str(to), str(chunk)],
                         input=pcm.astype("<i2").tobytes(), capture_output=True, check=True)
    return np.frombuffer(run.stdout, "<i2").astype(np.float64)


def tone(hz: float, rate: int, seconds: float = 1.0, level: float = 0.5) -> np.ndarray:
    t = np.arange(round(rate * seconds)) / rate
    return np.round(level * 32767 * np.sin(2 * np.pi * hz * t))


def strength(pcm: np.ndarray, rate: int, hz: float) -> float:
    """How strong a tone at `hz` is in `pcm`, as its amplitude: fitted to the middle, away
    from the filter's start."""
    middle = pcm[len(pcm) // 4: -len(pcm) // 4]
    t = np.arange(len(middle)) / rate
    basis = np.stack([np.sin(2 * np.pi * hz * t), np.cos(2 * np.pi * hz * t)], axis=1)
    (s, c), *_ = np.linalg.lstsq(basis, middle, rcond=None)
    return float(np.hypot(s, c))


def db(ratio: float) -> float:
    return 20 * np.log10(ratio)


def made(rate: int, samples: int) -> int:
    """How many `samples` at `rate` make at 16 kHz: all but the filter's delay, the inputs
    on each side of an output (`half`, as resample_start works it out)."""
    zeros, cuts = (int(found[1]) if (found := re.search(rf"#define RESAMPLE_{name} (\d+)",
                                                         HEADER)) else 0
                   for name in ("ZEROS", "CUTS_PERCENT"))
    half = math.ceil(zeros / (min(1, BOARD / rate) * cuts / 100))
    return math.ceil((samples - half) * BOARD / rate)


def phase(pcm: np.ndarray, hz: float, start: int) -> float:
    """The phase of a tone at `hz` in `pcm`, which begins `start` samples into what was
    made."""
    t = (start + np.arange(len(pcm))) / BOARD
    basis = np.stack([np.sin(2 * np.pi * hz * t), np.cos(2 * np.pi * hz * t)], axis=1)
    s, c = np.linalg.lstsq(basis, pcm, rcond=None)[0]
    return float(np.arctan2(c, s))


@pytest.mark.parametrize("hz", [100, 440, 1000, 3000, 5000, 6000])
def test_a_voice_keeps_its_pitch_and_its_level(built, hz):
    # Flat to 6 kHz, and half way down at 7.2 (RESAMPLE_CUTS_PERCENT).
    out = resampled(built, tone(hz, VOICE), VOICE)
    assert abs(db(strength(out, BOARD, hz) / (0.5 * 32767))) < 0.1
    # And nothing else: what is left once the tone is taken out is far below it.
    start = len(out) // 4
    middle = out[start:-start]
    t = (start + np.arange(len(middle))) / BOARD
    rest = middle - strength(out, BOARD, hz) * np.sin(2 * np.pi * hz * t
                                                     + phase(middle, hz, start))
    assert db(np.sqrt(np.mean(rest ** 2)) * np.sqrt(2) / (0.5 * 32767)) < -60


@pytest.mark.parametrize(("hz", "down"), [(8200, 50), (8500, 80), (10000, 80), (11900, 80)])
def test_what_16_khz_cannot_hold_is_not_folded_back_as_a_whistle(built, hz, down):
    # 10 kHz at 24 kHz would come back at 6 kHz: the filter takes it out first. What lies
    # just above 8 kHz comes back just below, where the filter is already cutting.
    out = resampled(built, tone(hz, VOICE), VOICE)
    folded = BOARD - hz
    assert db(strength(out, BOARD, folded) / (0.5 * 32767)) < -down


def test_pieces_make_what_the_whole_makes(built):
    voice = tone(440, VOICE) + tone(3000, VOICE, level=0.2)
    whole = resampled(built, voice, VOICE, chunk=len(voice))
    for chunk in (1, 7, 960):
        assert np.array_equal(resampled(built, voice, VOICE, chunk=chunk), whole)


def test_a_long_reply_ends_when_it_should_and_does_not_drift(built):
    # A minute, which a reply seldom is: two outputs for each three inputs, exactly, but for
    # the filter's delay at the end, which sound.c plays out with quiet after it.
    seconds = 60
    out = resampled(built, tone(1000, VOICE, seconds), VOICE)
    assert len(out) == made(VOICE, VOICE * seconds)
    # The tone is as late at the end as at the start, by the filter's delay alone.
    late = len(out) - 2 * BOARD
    lag = (phase(out[BOARD:2 * BOARD], 1000, BOARD)
           - phase(out[late:late + BOARD], 1000, late)) % (2 * np.pi)
    assert min(lag, 2 * np.pi - lag) < 0.001


def test_16_khz_is_left_as_it_is(built):
    voice = tone(440, BOARD)
    assert np.array_equal(resampled(built, voice, BOARD), voice)


@pytest.mark.parametrize("rate", [8000, 22050, 44100, 48000])
def test_other_rates_a_chime_may_come_at(built, rate):
    # 22.05 and 44.1 kHz with the filter worked out at each output, not once at the start.
    out = resampled(built, tone(1000, rate), rate)
    assert len(out) == made(rate, rate)
    assert abs(db(strength(out, BOARD, 1000) / (0.5 * 32767))) < 0.05


def test_rates_it_cannot_take_are_refused(built):
    for rate in (0, 48001):
        run = subprocess.run([built, str(rate), str(BOARD), "960"], input=b"",
                             capture_output=True, check=False)
        assert run.returncode == 1


def test_a_full_scale_tone_is_clipped_not_wrapped_round(built):
    # A clipped tone overshoots through the filter: held at the most, never wrapped round to
    # the other end, which would crack. From one sample to the next, a 3 kHz tone at 16 kHz
    # moves by at most 41000; wrapped round, by over 60000.
    loud = np.clip(tone(3000, VOICE, level=1.2), -32768, 32767)
    out = resampled(built, loud, VOICE)
    assert out.max() == 32767
    assert np.abs(np.diff(out)).max() < 50000
