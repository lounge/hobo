"""The chime: before a timer is said, and as a bindle starts listening."""

import wave

import numpy as np
from protocol.sounds import chime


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
    assert caplog.text.count("as the chime") == 2
    chime(24000, str(tmp_path / "missing.wav"))
    assert caplog.text.count("as the chime") == 2  # said once, not at every timer
