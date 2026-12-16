"""Messages between a satellite and the brain, over one WebSocket.

Text frames carry JSON control messages (below). Binary frames carry audio:
satellite to brain is 16 kHz 16-bit mono PCM while the brain is listening;
brain to satellite is 16-bit mono PCM at the rate given in `speak_start`.

A turn:  satellite `wake` + audio  ->  brain `listening_end`, `transcript`,
then `speak_start` + audio + `speak_end`, or `idle` if there is nothing to say.
"""

from __future__ import annotations

import json
from enum import StrEnum

MIC_RATE = 16000
MIC_FRAME_SAMPLES = 1280  # 80 ms, the step the wake word model works in


class Msg(StrEnum):
    # satellite -> brain
    HELLO = "hello"  # id, token
    WAKE = "wake"  # wake word heard; audio follows
    EVENT = "event"  # name, data: anything else a satellite notices (e.g. a person at the door)
    IMAGE = "image"  # announces one binary frame holding a JPEG (reserved for the camera)
    # brain -> satellite
    READY = "ready"
    LISTENING_END = "listening_end"  # stop sending audio
    TRANSCRIPT = "transcript"  # text
    SPEAK_START = "speak_start"  # rate
    SPEAK_END = "speak_end"
    IDLE = "idle"  # turn over with nothing (more) to play
    ERROR = "error"  # message


def encode(type: Msg, **fields) -> str:
    return json.dumps({"type": type.value, **fields})


def decode(text: str) -> tuple[Msg, dict]:
    """Parse a control message. Raises ValueError if it is not one."""
    try:
        data = json.loads(text)
        return Msg(data.pop("type")), data
    except (json.JSONDecodeError, KeyError, AttributeError, TypeError) as e:
        raise ValueError(f"not a protocol message: {text[:80]!r}") from e
