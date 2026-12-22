"""Telegram's voice messages, Ogg Opus, to and from the PCM Hobo hears and speaks.

By PyAV, which faster-whisper brings, with FFmpeg's libraries in it: no program need be
installed beside Hobo. Not by faster-whisper's own `decode_audio`, which passes PyAV an
argument (`metadata_errors`) that PyAV 19 no longer takes.
"""

from __future__ import annotations

import io

HEARD_RATE = 16000  # what Whisper is given (`stt.py`)
# A voice message's bits a second, as Telegram's own are: speech, not music.
VOICE_BITS = 32000


def decode(sound: bytes, rate: int = HEARD_RATE) -> bytes:
    """16-bit mono PCM at `rate` of a voice message, or any other audio file FFmpeg
    reads. Raises ValueError for what is no audio. Blocking: call it from a thread."""
    import av

    try:
        with av.open(io.BytesIO(sound)) as box:
            resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
            frames = [out for frame in box.decode(audio=0) for out in resampler.resample(frame)]
            frames += resampler.resample(None)  # what it still holds
    except (av.FFmpegError, IndexError) as e:  # IndexError: no sound in it at all
        raise ValueError(f"no audio in it: {e}") from None
    return b"".join(frame.to_ndarray().tobytes() for frame in frames)


def encode(pcm: bytes, rate: int) -> bytes:
    """A voice message, Ogg Opus, of 16-bit mono PCM at `rate`. Blocking: call it from a
    thread."""
    import av
    import numpy as np

    out = io.BytesIO()
    with av.open(out, "w", format="ogg") as box:
        # At 48 kHz, as Telegram's own are, whatever the voice's rate (Kokoro's is 24):
        # PyAV resamples what it is given to the stream's, and Opus takes no 22.05 kHz.
        stream = box.add_stream("libopus", rate=48000, layout="mono")
        stream.codec_context.bit_rate = VOICE_BITS
        frame = av.AudioFrame.from_ndarray(np.frombuffer(pcm, np.int16)[None, :],
                                           format="s16", layout="mono")
        frame.rate = rate
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            box.mux(packet)
    return out.getvalue()
