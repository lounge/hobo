"""Messages between a satellite and the brain, over one WebSocket.

Text frames carry JSON control messages (below). Binary frames carry audio, except
the one right after an `image` message, which is that picture:
satellite to brain is 16 kHz 16-bit mono PCM while the brain is listening;
brain to satellite is 16-bit mono PCM at the rate given in `speak_start`.

A satellite sends no `Origin` header when it connects: the brain refuses one that
does, since that is how a web page in a browser would reach it.

A turn:  satellite `wake` + audio  ->  brain `listening_end`, `transcript`,
then `speak_start` + audio + `speak_end`, or `idle` if there is nothing to say.

A `speak_end` with `listen` set means the reply asked the person something, or
that the brain keeps listening for the next command. The
satellite then plays the reply out and sends `wake` with `follow_up` set and
audio again, as if the wake word had been said.
"""

from __future__ import annotations

import json
from enum import StrEnum

MIC_RATE = 16000
MIC_FRAME_SAMPLES = 1280  # 80 ms, the step the wake word model works in


class Msg(StrEnum):
    # satellite -> brain
    HELLO = "hello"  # id, token
    WAKE = "wake"  # follow_up; wake word heard, or a question to answer: audio follows
    EVENT = "event"  # name, data: anything else a satellite notices (e.g. a person at the door)
    IMAGE = "image"  # announces one binary frame holding a JPEG (reserved for the camera)
    # brain -> satellite
    READY = "ready"
    LISTENING_END = "listening_end"  # stop sending audio
    TRANSCRIPT = "transcript"  # text
    SPEAK_START = "speak_start"  # rate
    SPEAK_END = "speak_end"  # listen
    IDLE = "idle"  # turn over with nothing (more) to play
    ERROR = "error"  # message


def encode(kind: Msg, **fields) -> str:
    return json.dumps({"type": kind.value, **fields})


def decode(text: str) -> tuple[Msg, dict]:
    """Parse a control message. Raises ValueError if it is not one."""
    try:
        data = json.loads(text)
        return Msg(data.pop("type")), data
    except (json.JSONDecodeError, KeyError, AttributeError, TypeError) as e:
        raise ValueError(f"not a protocol message: {text[:80]!r}") from e
