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
        self._resampled: Resampler | None = None  # for played audio not at MIC_RATE
        # Steps of played audio the canceller has been told of and the microphone has
        # not yet caught up with. See clean().
        self._ahead = 0
        # The player's thread and the microphone's both call the canceller: one at a
        # time, with `_ahead` kept in step with what it has been told.
        self._lock = threading.Lock()

    def played(self, pcm: bytes, rate: int) -> None:
        """Tell it what goes to the speaker, as it goes. From the player's thread."""
        if rate != MIC_RATE:
            if not self._resampled or self._resampled.rate != rate:
                self._resampled = Resampler(rate, MIC_RATE)
            pcm = self._resampled(pcm)
        pcm = self._played + pcm
        whole = len(pcm) - len(pcm) % MIC_STEP
        self._played = pcm[whole:]
        for i in range(0, whole, MIC_STEP):
            self._tell(pcm[i:i + MIC_STEP])

    def _tell(self, step: bytes) -> None:
        with self._lock:
            self._ahead += 1
            self._reverse(step)

    def _reverse(self, step: bytes) -> None:
        """Tell the canceller of one step played, holding the lock."""
        self._apm.process_reverse_stream(self._frame(step, MIC_RATE, 1, MIC_STEP // 2))

    def delay(self, seconds: float) -> None:
        """How long after `played` the sound is back at the microphone, roughly. The
        canceller finds the exact figure itself, starting from this."""
        with self._lock:
            self._apm.set_stream_delay_ms(max(0, min(500, round(seconds * 1000))))

    def clean(self, frame: bytes) -> bytes:
        """Microphone audio, a whole number of steps of it, without the echo."""
        # The canceller must hear of the speaker for as long as it hears the microphone.
        # Told of nothing, it goes on as if the last thing played were still playing:
        # after a reply cut off in the middle of a word it took the room for full of
        # that word, and muted whoever spoke next. So silence is told as silence.
        steps = len(frame) // MIC_STEP
        out = bytearray()
        with self._lock:  # no step played may come between the silence and the frame
            quiet, self._ahead = max(0, steps - self._ahead), max(0, self._ahead - steps)
            for _ in range(quiet):
                self._reverse(bytes(MIC_STEP))
            for i in range(0, len(frame), MIC_STEP):
                step = self._frame(frame[i:i + MIC_STEP], MIC_RATE, 1, MIC_STEP // 2)
                self._apm.process_stream(step)
                out += bytes(step.data)
        return bytes(out)


class Resampler:
    """Linear resampling of audio that comes in pieces, as one stream.

    The player gives the canceller what it plays 10 ms at a time. Resampled each on its
    own, every piece was stretched to begin and end on a sample of its own, and the
    seams between them came 100 times a second: a buzz in what the canceller was told
    was played, which is not in what the microphone hears. Here each piece goes on
    from where the last one ended."""

    def __init__(self, rate: int, to: int) -> None:
        self.rate = rate
        self._step = rate / to  # samples in for each sample out
        self._last = np.zeros(0, dtype=np.int16)  # the piece before's last sample
        self._at = 0.0  # where the next sample out falls, from the start of `_last`

    def __call__(self, pcm: bytes) -> bytes:
        samples = np.concatenate([self._last, np.frombuffer(pcm, dtype=np.int16)])
        end = len(samples) - 1  # nothing beyond the last sample in can be worked out yet
        if end < self._at:
            self._last, self._at = samples[-1:], self._at - max(0, end)
            return b""
        at = self._at + self._step * np.arange(int((end - self._at) / self._step) + 1)
        out = np.interp(at, np.arange(len(samples)), samples)
        self._last, self._at = samples[-1:], at[-1] + self._step - end
        return np.round(out).astype(np.int16).tobytes()
