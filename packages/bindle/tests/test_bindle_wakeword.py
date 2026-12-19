"""Which model the bindle wakes to: its own "hey hobo", or a file named in the config."""

import numpy as np
import onnxruntime
import pytest
from bindle.config import BindleConfig
from bindle.wakeword import (
    MICRO,
    OWN,
    MicroWakeWord,
    WakeWord,
    load,
    model_name,
    model_path,
    phrase,
    score,
)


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


def test_hobo_is_told_the_models_file_name_and_not_where_it_is():
    assert model_name("hey_hobo") == "hey_hobo.onnx"
    assert model_name("hey_hobo.tflite") == "hey_hobo.tflite"
    assert model_name("/Users/someone/models/hey_you_v0.1.onnx") == "hey_you_v0.1.onnx"


@pytest.mark.parametrize("name", ["hey_jarvis", "missing.onnx", "notes.txt"])
def test_a_wake_word_that_is_no_model_is_said_so(name, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "notes.txt").touch()
    with pytest.raises(ValueError, match="no wake word model at"):
        WakeWord(name)


def test_the_same_phrase_comes_as_a_microwakeword_model_too():
    assert model_path(MICRO.name) == MICRO
    assert phrase(MICRO.name) == "hey hobo"
    wake = load(MICRO.name)
    assert isinstance(wake, MicroWakeWord)
    assert not any(wake.detect(bytes(2560)) for _ in range(25))  # two seconds of silence
    wake.reset()
    assert not wake.detect(bytes(2560))


def test_a_microwakeword_model_is_scored_as_the_other_kind_is():
    # Where it was found quiet enough is 0.5, whatever probability that took.
    assert score(0.9, cutoff=0.9) == 0.5
    assert score(0.0, cutoff=0.9) == 0.0 and score(1.0, cutoff=0.9) == 1.0
    assert score(0.45, cutoff=0.9) == 0.25
    assert score(0.95, cutoff=0.9) == pytest.approx(0.75)


def test_a_microwakeword_model_without_the_file_it_comes_with_is_said_so(tmp_path):
    other = tmp_path / "hey_you.tflite"
    other.touch()
    assert phrase(str(other)) == "hey you"
    with pytest.raises(ValueError, match="no 'hey_you.json' beside"):
        load(str(other))
