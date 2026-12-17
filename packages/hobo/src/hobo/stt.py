"""Speech to text with faster-whisper. Takes 16 kHz 16-bit mono PCM."""

from __future__ import annotations

import numpy as np

from .config import STTConfig


class WhisperSTT:
    def __init__(self, cfg: STTConfig) -> None:
        from faster_whisper import WhisperModel

        self.cfg = cfg
        self._model = WhisperModel(cfg.model, device=cfg.device, compute_type=cfg.compute_type)
        self.transcribe(b"\x00\x00" * 16000)  # warm up

    def transcribe(self, pcm: bytes) -> str:
        """Blocking; call it from a worker thread."""
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _ = self._model.transcribe(
            audio,
            language=self.cfg.language,
            beam_size=1,
            condition_on_previous_text=False,
            without_timestamps=True,
        )
        return " ".join(s.text.strip() for s in segments).strip()
