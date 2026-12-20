"""The chime, as a bindle starts listening and before a reminder, and the ring of a timer."""

import wave

import numpy as np
from protocol.sounds import chime, ring


def _wav(path, samples, rate=24000, channels=1):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.astype("<i2").tobytes())
    return str(path)


def test_the_chime_is_two_notes_none_or_a_sound_of_ones_own(tmp_path, caplog):
    usual = chime(24000)
    assert len(usual) == 2 * 11280 and chime(24000, True) == usual  # under half a second
    assert chime(24000, False) == b""

    own = _wav(tmp_path / "own.wav", np.full(2400, 1000))
    assert chime(24000, own) == np.full(2400, 1000, "<i2").tobytes()
    # At another rate and in stereo it is made to fit the voice's.
    stereo = _wav(tmp_path / "stereo.wav", np.tile([1000, 3000], 800), rate=8000, channels=2)
    assert chime(24000, stereo) == np.full(2400, 2000, "<i2").tobytes()
    # No more than five seconds of it.
    long = _wav(tmp_path / "long.wav", np.zeros(24000 * 8))
    assert len(chime(24000, long)) == 2 * 24000 * 5

    # One that cannot be played does not leave a timer without a sound.
    (tmp_path / "broken.wav").write_text("not a sound")
    for path in (str(tmp_path / "missing.wav"), str(tmp_path / "broken.wav")):
        assert chime(24000, path) == usual
    assert caplog.text.count("cannot play") == 2
    chime(24000, str(tmp_path / "missing.wav"))
    assert caplog.text.count("cannot play") == 2  # said once, not at every timer


def test_the_ring_is_beeps_rung_ten_times_and_unlike_the_chime(tmp_path):
    usual = ring(24000)
    once = ring(24000, times=1)
    assert usual == once * 10 and ring(24000, True, 10) == usual
    assert len(once) == 2 * round(24000 * 0.77)  # two beeps and a rest
    assert once[:len(chime(24000))] != chime(24000)
    assert ring(24000, False) == b"" and ring(24000, times=0) == b""

    # A sound of one's own is one ring, rung as many times.
    own = _wav(tmp_path / "own.wav", np.full(2400, 1000))
    assert ring(24000, own, 3) == np.full(2400, 1000, "<i2").tobytes() * 3
    # One that cannot be played: the beeps, not the chime.
    assert ring(24000, str(tmp_path / "missing.wav"), 2) == once * 2


def test_neither_clicks_at_its_ends():
    # A sound that starts or stops at full strength clicks on the speaker.
    for pcm in (chime(24000), ring(24000, times=1)):
        samples = np.frombuffer(pcm, "<i2").astype(int)
        assert abs(samples[0]) < 500 and abs(samples[-1]) < 500
        beeps = np.flatnonzero(samples)
        assert abs(samples[beeps[-1]]) < 2000  # the last sound fades out


def test_the_chime_does_not_click_where_a_note_ends():
    # Each note rings down for 0.16 s and is cut there: still sounding, it clicked.
    notes = np.frombuffer(chime(24000), "<i2").astype(int)
    note, peak = int(24000 * 0.16), np.abs(notes).max()
    for end in (note, 2 * note):
        assert np.abs(notes[end - 24:end]).max() < 0.03 * peak  # its last millisecond
