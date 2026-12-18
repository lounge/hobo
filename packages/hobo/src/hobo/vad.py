"""Decides when the person has finished speaking."""

from __future__ import annotations

from collections.abc import Callable

from protocol import MIC_RATE

from .config import VADConfig

SPEECH_START_MS = 96  # this much continuous speech counts as the command starting
LEAD_IN_MS = 300  # audio kept from before the speech started


class Endpointer:
    """Feed it microphone audio; it reports when the command has ended.

    `speech_prob` scores fixed-size chunks (0..1). It is Silero VAD in
    production and a stub in tests.
    """

    def __init__(self, cfg: VADConfig, speech_prob: Callable[[bytes], float],
                 chunk_bytes: int) -> None:
        self.cfg = cfg
        # The quiet that ends what is being said. It can be made longer while someone is
        # still talking, for one who is to be heard out (`Session._hear_out`).
        self.end_silence_ms = cfg.end_silence_ms
        # How long to wait for someone to begin. Shorter when nobody has said the wake
        # word and a next command is only listened for (`Session.on_wake`).
        self.no_speech_ms = cfg.no_speech_timeout_s * 1000
        self._prob = speech_prob
        self._chunk = chunk_bytes
        self._chunk_ms = chunk_bytes / 2 / MIC_RATE * 1000
        self._pending = b""
        self.audio = bytearray()
        self._elapsed_ms = 0.0  # since the first audio: how long it has waited for speech
        self._speech_ms = 0.0
        # Since the speech began: how long the command is. Counted from the first audio,
        # one begun after a pause had less than `max_seconds`, and late ones next to none.
        self._said_ms = 0.0
        self._silence_ms = 0.0
        self._started = False

    @property
    def started(self) -> bool:
        """Someone is speaking, or was: `audio` holds what they have said so far."""
        return self._started

    def feed(self, pcm: bytes) -> str | None:
        """Returns "end" when the command is complete, "timeout" if nothing was said."""
        self._pending += pcm
        while len(self._pending) >= self._chunk:
            chunk, self._pending = self._pending[: self._chunk], self._pending[self._chunk:]
            self.audio += chunk
            self._elapsed_ms += self._chunk_ms
            speaking = self._prob(chunk) >= self.cfg.threshold
            if not self._started:
                self._speech_ms = self._speech_ms + self._chunk_ms if speaking else 0.0
                if self._speech_ms >= SPEECH_START_MS:
                    self._started, self._said_ms = True, self._speech_ms
                    keep = int((self._speech_ms + LEAD_IN_MS) / 1000 * MIC_RATE) * 2
                    del self.audio[: max(0, len(self.audio) - keep)]
                elif self._elapsed_ms >= self.no_speech_ms:
                    return "timeout"
            else:
                self._said_ms += self._chunk_ms
                self._silence_ms = 0.0 if speaking else self._silence_ms + self._chunk_ms
                if self._silence_ms >= self.end_silence_ms:
                    return "end"
                if self._said_ms >= self.cfg.max_seconds * 1000:
                    return "end"
        return None


def silero_endpointer(cfg: VADConfig) -> Endpointer:
    from pysilero_vad import SileroVoiceActivityDetector

    vad = SileroVoiceActivityDetector()
    return Endpointer(cfg, vad, vad.chunk_bytes())
