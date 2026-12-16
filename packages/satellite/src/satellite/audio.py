"""Microphone and speaker access, plus a file-based stand-in for testing."""

from __future__ import annotations

import asyncio
import queue
import threading
import wave
from collections.abc import AsyncIterator
from typing import Protocol

from protocol import MIC_FRAME_SAMPLES, MIC_RATE

FRAME_BYTES = MIC_FRAME_SAMPLES * 2
FRAME_SECONDS = MIC_FRAME_SAMPLES / MIC_RATE


class Audio(Protocol):
    def frames(self) -> AsyncIterator[bytes]:
        """Microphone audio as 80 ms frames of 16 kHz 16-bit mono PCM."""

    def play(self, pcm: bytes, rate: int) -> None:
        """Queue audio for the speaker; returns at once."""

    async def drain(self) -> None:
        """Wait until everything queued has been played."""

    def close(self) -> None: ...


class SoundDeviceAudio:
    def __init__(self, input_device=None, output_device=None) -> None:
        self._in, self._out = input_device, output_device
        self._playback: queue.Queue = queue.Queue()
        self._player = threading.Thread(target=self._play_loop, daemon=True)
        self._player.start()

    async def frames(self) -> AsyncIterator[bytes]:
        import sounddevice as sd

        loop = asyncio.get_running_loop()
        frames: asyncio.Queue[bytes] = asyncio.Queue(maxsize=50)

        def put(data: bytes) -> None:
            if not frames.full():  # if the consumer stalls, drop audio; never block capture
                frames.put_nowait(data)

        def callback(indata, n, time, status) -> None:
            loop.call_soon_threadsafe(put, bytes(indata))

        with sd.RawInputStream(samplerate=MIC_RATE, channels=1, dtype="int16",
                               blocksize=MIC_FRAME_SAMPLES, device=self._in, callback=callback):
            while True:
                yield await frames.get()

    def play(self, pcm: bytes, rate: int) -> None:
        self._playback.put((pcm, rate))

    async def drain(self) -> None:
        done = threading.Event()
        self._playback.put(done)
        await asyncio.to_thread(done.wait)

    def close(self) -> None:
        self._playback.put(None)

    def _play_loop(self) -> None:
        import sounddevice as sd

        stream, stream_rate = None, None
        while (item := self._playback.get()) is not None:
            if isinstance(item, threading.Event):
                if stream:  # let the device finish what it has buffered
                    stream.stop()
                    stream.close()
                    stream = None
                item.set()
                continue
            pcm, rate = item
            if stream is None or rate != stream_rate:
                if stream:
                    stream.close()
                stream = sd.RawOutputStream(samplerate=rate, channels=1, dtype="int16",
                                            device=self._out)
                stream.start()
                stream_rate = rate
            stream.write(pcm)


class WavAudio:
    """Plays a WAV file as if it were the microphone and records what would be spoken."""

    def __init__(self, wav_in: str, wav_out: str | None = None) -> None:
        with wave.open(wav_in, "rb") as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (MIC_RATE, 1, 2):
                raise ValueError("input must be 16 kHz, mono, 16-bit")
            self._input = w.readframes(w.getnframes())
        self._wav_out = wav_out
        self._spoken = bytearray()
        self._rate = 24000

    async def frames(self) -> AsyncIterator[bytes]:
        silence = b"\x00" * FRAME_BYTES
        position = 0
        while True:
            frame = self._input[position:position + FRAME_BYTES]
            position += FRAME_BYTES
            yield frame if len(frame) == FRAME_BYTES else silence
            await asyncio.sleep(FRAME_SECONDS)  # real-time pace, like a microphone

    def play(self, pcm: bytes, rate: int) -> None:
        self._spoken += pcm
        self._rate = rate

    async def drain(self) -> None:
        return

    def close(self) -> None:
        if self._wav_out:
            with wave.open(self._wav_out, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(self._rate)
                w.writeframes(bytes(self._spoken))
