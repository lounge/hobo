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

The assistant can be interrupted while the brain is working or the reply is playing.
After `listening_end` the satellite goes on sending audio (while the reply plays, only
if it can take the speaker's sound out of it). It is no part of the command: the brain
listens to it for "stop" and the like, and answers that with `stop`, at which the
satellite silences the speaker; with `listen` set it then sends `wake` with `follow_up`
and audio, for the command that follows. The wake word interrupts too: the satellite stops the
speaker itself and sends `wake` with `interrupted` set, and the brain gives up the turn
it was on and takes what follows as a new command.

Each `wake` carries a `turn` number, and the brain puts it on everything it sends for
that command. What is left of an interrupted turn can still be on its way when the next
one starts; the satellite drops any message whose number is not the current turn's.
"""

from __future__ import annotations

import json
from enum import StrEnum

MIC_RATE = 16000
MIC_FRAME_SAMPLES = 1280  # 80 ms, the step the wake word model works in


class Msg(StrEnum):
    # satellite -> brain
    HELLO = "hello"  # id, token
    # turn, follow_up, interrupted; wake word heard, or a question to answer: audio follows
    WAKE = "wake"
    EVENT = "event"  # name, data: anything else a satellite notices (e.g. a person at the door)
    IMAGE = "image"  # announces one binary frame holding a JPEG (reserved for the camera)
    # brain -> satellite
    READY = "ready"
    # These carry the `turn` of the wake they belong to, up to `idle`.
    LISTENING_END = "listening_end"  # the command is complete
    TRANSCRIPT = "transcript"  # text
    SPEAK_START = "speak_start"  # rate
    SPEAK_END = "speak_end"  # listen
    STOP = "stop"  # listen; be quiet at once, and then listen for a command if `listen`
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
