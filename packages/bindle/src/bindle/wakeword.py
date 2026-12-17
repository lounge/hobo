"""Wake word detection with openWakeWord (ONNX), running on the bindle."""

from __future__ import annotations

from pathlib import Path

import numpy as np

# "Hey hobo", trained with tools/train_wake_word.py. It comes with the bindle, so a
# new one wakes without training anything.
OWN = Path(__file__).with_name("hey_hobo.onnx")


def model_path(name: str) -> Path:
    """The model file `wake_word` names: the bindle's own, or the path of another."""
    if name == OWN.stem:
        return OWN
    path = Path(name)
    if path.suffix != ".onnx" or not path.is_file():
        raise ValueError(f"no wake word model at '{name}': give \"{OWN.stem}\" or the "
                         f"path of an .onnx file")
    return path


def phrase(name: str) -> str:
    """What to say to wake a bindle whose `wake_word` is `name`."""
    return model_path(name).name.removesuffix(".onnx").replace("_", " ")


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
