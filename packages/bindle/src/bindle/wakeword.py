"""Wake word detection, running on the bindle: with openWakeWord (ONNX), or with
microWakeWord (TFLite), the kind of model a microcontroller can run."""

from __future__ import annotations

from pathlib import Path

import numpy as np

# "Hey hobo", trained with tools/train_wake_word.py. It comes with the bindle, so a
# new one wakes without training anything.
OWN = Path(__file__).with_name("hey_hobo.onnx")
# The same phrase as a microWakeWord model, trained with tools/train_micro_wake_word.py
# on the same clips: what the ESP32 bindle wakes to, built into its firmware with the
# manifest beside it (firmware/main/wake_word.cc). Here to be compared with the one above,
# on this machine's microphone, and asked for by its file name.
MICRO = Path(__file__).with_name("hey_hobo.tflite")


def model_path(name: str) -> Path:
    """The model file `wake_word` names: the bindle's own, or the path of another."""
    if name == OWN.stem:
        return OWN
    path = MICRO if name == MICRO.name else Path(name)
    if path.suffix not in (".onnx", ".tflite") or not path.is_file():
        raise ValueError(f"no wake word model at '{name}': give \"{OWN.stem}\", "
                         f"\"{MICRO.name}\" or the path of an .onnx or .tflite file")
    return path


def model_name(name: str) -> str:
    """The file name of the model `wake_word` names, as Hobo is told it for its dashboard:
    not the path, which says no more of the model and something of the machine."""
    return OWN.name if name == OWN.stem else Path(name).name


def phrase(name: str) -> str:
    """What to say to wake a bindle whose `wake_word` is `name`."""
    return model_path(name).stem.replace("_", " ")


def load(name: str = OWN.stem, threshold: float = 0.5) -> WakeWord | MicroWakeWord:
    """The model `wake_word` names, with what runs its kind."""
    kind = MicroWakeWord if model_path(name).suffix == ".tflite" else WakeWord
    return kind(name, threshold)


def score(probability: float, cutoff: float) -> float:
    """A microWakeWord model's answer on the scale `wake_threshold` is on. Such a model
    comes with the probability above which it was found quiet enough (its cutoff, often
    near 1), where one of openWakeWord's is made to answer 0.5 there. The cutoff becomes
    0.5, so that one threshold means the same for both.

    tools/train_micro_wake_word.py reads this file by its path for it, to score as the
    bindle does: what is imported at the top stays what that script has, numpy alone."""
    if probability < cutoff:
        return 0.5 * probability / cutoff
    return 0.5 + 0.5 * (probability - cutoff) / max(1 - cutoff, 1e-9)


class WakeWord:
    def __init__(self, name: str = OWN.stem, threshold: float = 0.5) -> None:
        from openwakeword.model import Model
        from openwakeword.utils import download_models

        self.threshold = threshold
        path = model_path(name)
        # openWakeWord's two feature models, which every wake word needs; asked for a
        # name none of its own models has, it fetches those and nothing else.
        download_models(["none of its own"])
        self._model = Model(wakeword_models=[str(path)], inference_framework="onnx")

    def detect(self, frame: bytes) -> bool:
        """`frame` is 80 ms of 16 kHz 16-bit mono audio."""
        scores = self._model.predict(np.frombuffer(frame, dtype=np.int16))
        # Only with `timing=True` does it return a pair; said for the type checker.
        assert isinstance(scores, dict)
        return max(scores.values()) >= self.threshold

    def reset(self) -> None:
        """Forget recent audio, so one utterance cannot trigger twice."""
        self._model.reset()


class MicroWakeWord:
    """A microWakeWord model, run as a microcontroller runs it: the same front end, the
    model fed every 30 ms, and the average of its last few answers."""

    def __init__(self, name: str, threshold: float = 0.5) -> None:
        from pymicro_wakeword import MicroWakeWord as Model
        from pymicro_wakeword import MicroWakeWordFeatures

        self.threshold = threshold
        path = model_path(name)
        # The file such a model comes with: its cutoff and how many answers to average.
        manifest = path.with_suffix(".json")
        if not manifest.is_file():
            raise ValueError(f"no '{manifest.name}' beside the wake word model at '{path}': "
                             f"a microWakeWord model comes with one")
        self._model = Model.from_config(manifest)
        self._front = MicroWakeWordFeatures()

    def detect(self, frame: bytes) -> bool:
        """`frame` is 80 ms of 16 kHz 16-bit mono audio."""
        best = 0.0
        for features in self._front.process_streaming(frame):
            best = max(best, self._model.process_streaming_prob(features) or 0.0)
        return score(best, self._model.probability_cutoff) >= self.threshold

    def reset(self) -> None:
        """Forget recent audio, so one utterance cannot trigger twice. Not the front
        end's sense of how loud the room is: that takes a second to find again, and a
        board never loses it."""
        self._model.reset()
