"""The board's microphone and speaker (`main/sound.c`), built for this machine with stand-ins
for its chips and drivers (`sound_on_host.c`, `on_host/`), and run with the address sanitizer:
what it does when a read fails or a codec does not answer, which a board that works does not
show. That the drivers are set up as the chips want is for a board to tell.

Needs a C compiler for this machine: skipped without."""

import re
import shutil
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest

FIRMWARE = Path(__file__).resolve().parents[1]
MAIN, TESTS = FIRMWARE / "main", FIRMWARE / "tests"
AEC_CHUNKS = [0, 160, 256, 512]  # none, and what does and does not fill a frame exactly


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    if not (cc := shutil.which("cc")):
        pytest.skip("no C compiler for this machine")
    out = tmp_path_factory.mktemp("sound") / "sound"
    subprocess.run([cc, "-std=gnu17", "-O1", "-g", "-Wall", "-Werror", "-DHOST_TICK_MS=10",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    f"-iquote{MAIN}", f"-I{TESTS / 'on_host'}", str(TESTS / "sound_on_host.c"),
                    str(MAIN / "sound.c"), str(MAIN / "resample.c"), "-lm", "-o", str(out)],
                   check=True)
    return out


def run(built: Path, *lines: str) -> list[str]:
    """What comes of `lines`, told to the board one after another."""
    done = subprocess.run([built], input="\n".join(lines) + "\n", capture_output=True,
                          text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-3000:]
    return done.stdout.splitlines()


def frames(said: list[str]) -> list[tuple[int, int]]:
    assert not [line for line in said if "broken" in line]
    return [(int(m[1]), int(m[2])) for line in said if (m := re.match(r"frame (\d+) (\d+)", line))]


@pytest.mark.parametrize("chunk", AEC_CHUNKS)
def test_the_microphone_is_heard_without_a_gap(built, chunk):
    said = run(built, f"start {chunk}", "listen 50")
    heard = frames(said)
    assert not [line for line in said if line.startswith(("W", "E sound: the mic"))]
    for (_, last), (first, _) in pairwise(heard):
        assert first == last % 30000 + 1


@pytest.mark.parametrize("piece", [1, 2, 3, 4])
@pytest.mark.parametrize("chunk", AEC_CHUNKS)
def test_a_read_that_fails_part_way_through_a_frame_costs_that_frame_alone(built, chunk, piece):
    # What had come of the frame stayed, and the next went past the end of its buffer.
    again = [f"fail {piece}", "listen 2", "wait 6000"] * 5
    said = run(built, f"start {chunk}", "listen 2", "wait 6000", *again, "listen 3")
    assert sum("stopped sending" in line for line in said) == 5
    heard = frames(said)
    assert heard.count((0, 0)) == 5
    first, last = heard[-1]
    assert last - first == 1279


def test_what_is_heard_after_failed_reads_is_no_further_behind(built):
    # Each left what it had gathered to be heard with the next, later each time.
    say = ["start 160", "listen 1", "wait 6000"]
    whole = frames(run(built, *say, "listen 9"))[-1]
    broken = frames(run(built, *say, *["fail 4", "listen 1", "wait 6000"] * 3, "listen 6"))[-1]
    # Three frames cut short, of three reads each that were heard and dropped.
    assert broken[1] == whole[1] - 3 * 320


def test_each_gain_goes_to_the_input_it_is_for(built):
    # The loopback comes first of the four in a frame, and is the ES7210's MIC3.
    said = run(built, "start 160")
    assert {line for line in said if " dB" in line and line.startswith("es7210")} == {
        "es7210 MIC1 at 33 dB", "es7210 MIC2 at 33 dB", "es7210 MIC3 at 12 dB",
        "es7210 MIC4 at 33 dB"}


@pytest.mark.parametrize("chip", ["es7210", "es8311"])
def test_a_codec_that_fails_to_open_is_opened_again(built, chip):
    # esp_codec_dev takes one that failed as open: the speaker stayed silent for good.
    said = run(built, f"refuse {chip}", "start 160", "wait 6000", "listen 2", "play 24000 2400",
               "over")
    assert f"{chip} refused" in said and f"{chip} opened" in said
    assert "speaker works" in said[-1]
    assert frames(said)[-1] != (0, 0)


@pytest.mark.parametrize("chip, named", [("es7210", "ES7210 does not answer at 0x40"),
                                         ("es8311", "ES8311 does not answer at 0x18")])
def test_a_codec_that_does_not_answer_is_named_and_looked_for_again(built, chip, named):
    # It was "no memory for the codecs' drivers", and the board started again for ever.
    said = run(built, f"lost {chip}", "start 160", "listen 1", "play 24000 2400", "over",
               f"found {chip}", "wait 6000", "listen 2", "play 24000 2400", "over")
    assert any(named in line for line in said)
    assert next(line for line in said if line.startswith("written")).endswith("speaker silent")
    assert "speaker works" in said[-1]
    assert frames(said)[0] == (0, 0) and frames(said)[-1] != (0, 0)


@pytest.mark.parametrize("rate", [25, 100, 281, 8000, 16000, 22050, 24000, 48000])
def test_what_is_played_is_all_written_at_any_rate(built, rate):
    # At the lowest, the last of it, let out of the resampler, was more than its buffer held.
    said = run(built, "start 160", f"play {rate} {rate}", "over")
    found = re.search(r"written (\d+)", said[-1])
    assert found
    written = int(found[1])
    assert 16000 <= written <= 16000 + 2 * 16000 * 20 // rate + 60
    assert not [line for line in said if "not playing" in line]
