"""Echo cancellation: takes what the speaker plays out of what the microphone hears, so
that a person can be heard over the assistant's own voice. WebRTC's canceller, through
the `livekit` package."""

from __future__ import annotations

import threading

import numpy as np
from protocol import MIC_RATE

STEP_SECONDS = 0.01  # the canceller takes audio 10 ms at a time
MIC_STEP = int(MIC_RATE * STEP_SECONDS) * 2  # bytes


class EchoCanceller:
    def __init__(self) -> None:
        from livekit.rtc import AudioFrame, AudioProcessingModule

        self._frame = AudioFrame
        self._apm = AudioProcessingModule(echo_cancellation=True, high_pass_filter=True)
        self._played = b""  # played audio not yet a whole step
        # Steps of played audio the canceller has been told of and the microphone has
        # not yet caught up with. See clean().
        self._ahead = 0
        self._lock = threading.Lock()

    def played(self, pcm: bytes, rate: int) -> None:
        """Tell it what goes to the speaker, as it goes. From the player's thread."""
        if rate != MIC_RATE:
            pcm = _resample(pcm, rate, MIC_RATE)
        pcm = self._played + pcm
        whole = len(pcm) - len(pcm) % MIC_STEP
        self._played = pcm[whole:]
        for i in range(0, whole, MIC_STEP):
            self._tell(pcm[i:i + MIC_STEP])

    def _tell(self, step: bytes) -> None:
        with self._lock:
            self._ahead += 1
            self._apm.process_reverse_stream(self._frame(step, MIC_RATE, 1, MIC_STEP // 2))

    def delay(self, seconds: float) -> None:
        """How long after `played` the sound is back at the microphone, roughly. The
        canceller finds the exact figure itself, starting from this."""
        self._apm.set_stream_delay_ms(max(0, min(500, round(seconds * 1000))))

    def clean(self, frame: bytes) -> bytes:
        """Microphone audio, a whole number of steps of it, without the echo."""
        # The canceller must hear of the speaker for as long as it hears the microphone.
        # Told of nothing, it goes on as if the last thing played were still playing:
        # after a reply cut off in the middle of a word it took the room for full of
        # that word, and muted whoever spoke next. So silence is told as silence.
        steps = len(frame) // MIC_STEP
        with self._lock:
            quiet, self._ahead = max(0, steps - self._ahead), max(0, self._ahead - steps)
        for _ in range(quiet):
            self._tell(bytes(MIC_STEP))
        with self._lock:
            self._ahead = max(0, self._ahead - quiet)  # those were not the player's
        out = bytearray()
        for i in range(0, len(frame), MIC_STEP):
            step = self._frame(frame[i:i + MIC_STEP], MIC_RATE, 1, MIC_STEP // 2)
            self._apm.process_stream(step)
            out += bytes(step.data)
        return bytes(out)


def _resample(pcm: bytes, rate: int, to: int) -> bytes:
    samples = np.frombuffer(pcm, dtype=np.int16)
    if not len(samples):
        return b""
    count = max(1, round(len(samples) * to / rate))
    at = np.linspace(0, len(samples) - 1, count)
    return np.interp(at, np.arange(len(samples)), samples).astype(np.int16).tobytes()
