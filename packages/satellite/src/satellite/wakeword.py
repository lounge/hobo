"""Wake word detection with openWakeWord (ONNX), running on the satellite."""

from __future__ import annotations

import os

import numpy as np


class WakeWord:
    def __init__(self, name: str = "hey_jarvis", threshold: float = 0.5) -> None:
        import openwakeword
        from openwakeword.model import Model
        from openwakeword.utils import download_models

        self.threshold = threshold
        paths = [p for p in openwakeword.get_pretrained_model_paths("onnx")
                 if os.path.basename(p).startswith(name)]
        if not paths:
            raise ValueError(f"unknown wake word '{name}'")
        if not all(os.path.exists(p) for p in paths):
            download_models([name])
        self._model = Model(wakeword_models=paths, inference_framework="onnx")

    def detect(self, frame: bytes) -> bool:
        """`frame` is 80 ms of 16 kHz 16-bit mono audio."""
        scores = self._model.predict(np.frombuffer(frame, dtype=np.int16))
        return max(scores.values()) >= self.threshold

    def reset(self) -> None:
        """Forget recent audio, so one utterance cannot trigger twice."""
        self._model.reset()
