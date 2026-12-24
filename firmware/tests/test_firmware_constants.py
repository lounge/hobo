"""What the firmware and the Python side each say for themselves and must say alike: how long
a bindle waits, at what rates it hears and plays, the chime's layout. Read from the C, as
`test_board.py` reads `settings.h`: each written down twice, and a change to one alone was
seen only on a board. No ESP-IDF needed."""

import inspect
import re
from pathlib import Path

import websockets
from bindle import client
from hobo import board, pipeline
from protocol import MIC_FRAME_SAMPLES, MIC_RATE

MAIN = Path(__file__).resolve().parents[1] / "main"


def _defines(name: str) -> dict[str, int]:
    """The numbers main/`name` #defines, worked out: `(30 * 1000000LL)` is 30000000."""
    found = {}
    for key, value in re.findall(r"^#define (\w+) ([^/\n]+?)\s*(?://.*)?$",
                                 (MAIN / name).read_text(), re.MULTILINE):
        number = re.sub(r"(\d+)L*\b", r"\1", value)
        if re.fullmatch(r"[\d\s*/()+-]+", number):
            found[key] = eval(number)  # digits and arithmetic alone, as matched
    return found


def test_a_board_waits_as_long_as_the_python_bindle():
    bindle = _defines("bindle.c")
    assert bindle["STUCK_US"] == client.STUCK_SECONDS * 1_000_000
    assert bindle["SETTLE_US"] == client.SETTLE_SECONDS * 1_000_000
    assert bindle["REPORT_US"] == client.REPORT_SECONDS * 1_000_000


def test_a_board_shows_a_turn_gone_wrong_for_as_long_as_the_dashboard():
    # The dashboard shows each bindle's ring of lights as a board works it out (`_light`).
    assert _defines("bindle.c")["WARN_US"] == pipeline.TROUBLE_SECONDS * 1_000_000


def test_a_board_hears_and_plays_at_the_rates_the_python_bindle_does():
    sound = _defines("sound.h")
    assert (sound["MIC_RATE"], sound["MIC_FRAME_SAMPLES"]) == (MIC_RATE, MIC_FRAME_SAMPLES)
    audio = _defines("audio.c")
    assert audio["MOST_RATE"] == client.MOST_RATE
    # A sample in each step it plays in, at least (`audio_can_play`).
    assert "rate >= 1000 / STEP_MS" in (MAIN / "audio.c").read_text()
    assert 1000 // audio["STEP_MS"] == client.LEAST_RATE
    # A reply's rate when speak_start gives none: the voice's, which the chime is at too.
    assert _defines("bindle.c")["VOICE_RATE"] == client.VOICE_RATE == client.CHIME_RATE
    assert client.CHIME_RATE == board.CHIME_RATE
    # And the board's sound (sound.c) takes every rate it is given, resampling it to the
    # microphone's, at which its echo cancelling runs.
    resample = _defines("resample.h")
    assert resample["RESAMPLE_MOST_RATE"] == audio["MOST_RATE"]
    assert resample["RESAMPLE_LEAST_RATE"] == MIC_RATE


def test_a_long_reply_fits_in_a_boards_queue():
    # Hobo sends a reply no further ahead of the speaker than this, so that it fits there.
    queued_s = _defines("audio.c")["QUEUED_BYTES"] / 2 / _defines("bindle.c")["VOICE_RATE"]
    assert queued_s > 2 * pipeline.REPLY_AHEAD_SECONDS


def test_the_chime_is_read_as_hobo_board_setup_writes_it():
    bindle = (MAIN / "bindle.c").read_text()
    assert re.search(r"char magic\[4\];\s*uint32_t rate, length;", bindle)
    assert board.CHIME_HEADER.format == "<4sII"  # the same, little-endian as the chip
    assert f'memcmp(head.magic, "{board.CHIME_MAGIC.decode()}", 4)' in bindle


def test_a_board_pings_as_the_python_bindle_and_hobo_do():
    # Neither says how often: both go by websockets', which a board is set to.
    link = _defines("link.c")
    for side in websockets.connect, websockets.serve:
        defaults = inspect.signature(side).parameters
        assert link["PING_EVERY_S"] == defaults["ping_interval"].default
        assert link["PONG_WAIT_S"] == defaults["ping_timeout"].default
