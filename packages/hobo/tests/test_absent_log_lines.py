"""The log lines that tests say are not written, still written where they were: reworded,
a test that looks for its absence passes having tested nothing."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]

# What a test asserts is not in its log, and the file that logs it.
ABSENT = [
    ("connection to Hobo lost", "packages/bindle/src/bindle/client.py",
     "packages/bindle/tests/test_client.py"),
    ("did not finish playing", "packages/bindle/src/bindle/audio.py",
     "packages/bindle/tests/test_bindle_audio.py"),
    ("kept refusing", "packages/hobo/src/hobo/tools/sonos_queue.py",
     "packages/hobo/tests/test_sonos.py"),
    ("may be read by others", "packages/hobo/src/hobo/config.py",
     "packages/hobo/tests/test_hobo_config.py"),
    ("turn failed", "packages/hobo/src/hobo/pipeline.py", "packages/hobo/tests/test_pipeline.py"),
    ("] connected", "packages/hobo/src/hobo/server.py", "firmware/tests/test_firmware.py"),
]


@pytest.mark.parametrize("line, said_in, tested_in", ABSENT, ids=[a[0] for a in ABSENT])
def test_a_log_line_a_test_says_is_absent_is_still_said(line, said_in, tested_in):
    assert f'{line}" not in caplog.text' in (ROOT / tested_in).read_text()  # still asserted
    assert line in (ROOT / said_in).read_text()
