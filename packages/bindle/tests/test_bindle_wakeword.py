"""Which model the bindle wakes to: its own "hey hobo", or a file named in the config."""

import numpy as np
import onnxruntime
import pytest
from bindle.config import BindleConfig
from bindle.wakeword import OWN, WakeWord, model_path, phrase


def test_the_bindle_comes_with_its_wake_word():
    assert model_path(BindleConfig().wake_word) == OWN
    assert phrase(BindleConfig().wake_word) == "hey hobo"
    # The shape openWakeWord gives it and takes from it: 16 embeddings in, a score out.
    model = onnxruntime.InferenceSession(str(OWN))
    (score,) = model.run(None, {model.get_inputs()[0].name: np.zeros((1, 16, 96), np.float32)})
    assert score.shape == (1, 1) and 0 <= score[0, 0] < 0.5


def test_a_wake_word_can_be_the_path_of_another_model(tmp_path):
    other = tmp_path / "hey_you_v0.1.onnx"
    other.touch()
    assert model_path(str(other)) == other
    assert phrase(str(other)) == "hey you v0.1"


@pytest.mark.parametrize("name", ["hey_jarvis", "missing.onnx", "notes.txt"])
def test_a_wake_word_that_is_no_model_is_said_so(name, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "notes.txt").touch()
    with pytest.raises(ValueError, match="no wake word model at"):
        WakeWord(name)
