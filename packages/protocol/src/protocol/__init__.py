"""Messages between a bindle and Hobo, over one WebSocket.

Text frames carry JSON control messages (below). Binary frames carry audio, except
the one right after an `image` message, which is that picture (the two are sent
together, with no audio between them):
bindle to Hobo is 16 kHz 16-bit mono PCM while Hobo is listening;
Hobo to bindle is 16-bit mono PCM at the rate given in `speak_start`.

A bindle sends no `Origin` header when it connects: Hobo refuses one that
does, since that is how a web page in a browser would reach it.

Hobo answers `hello` with `ready`, or with `error` and a close when it will not take
the bindle (its `token` is wrong). A bindle turned away does not connect again as it
is: it would be turned away every time.

A turn:  bindle `wake` + audio  ->  Hobo `listening_end`, `transcript`,
then `speak_start` + audio + `speak_end`, or `idle` if there is nothing to say.

A bindle whose `id` a newer connection has taken (it came back before its old connection
was found to have gone, or it is another of that name) is not served on the old one: a
`wake` there is answered with `error`, saying so, and `idle`.

A turn that breaks off on Hobo's side (the model server is down) is told with `error`,
and then said as a reply is, in Hobo's own voice ("Something went wrong."), with
`failed` set on its `speak_end`: after what had been sent of the reply, with no
`speak_start` of its own, if that had begun; after a `resume` if it was held. Only if
Hobo cannot say even that does `idle` end the turn.

Hobo sends the reply's audio sentence by sentence as it is made, but no more than 20
seconds of it ahead of the bindle's speaker, as far as it can tell from what it sent and
when: a long answer is made in seconds and takes minutes to say. A bindle must be able
to hold that much, and more if its speaker may start late.

A `speak_end` with `listen` set means the reply asked the person something, or
that Hobo keeps listening for the next command. The
bindle then plays the reply out and sends `wake` with `follow_up` set and
audio again, as if the wake word had been said. `asked` set as well says it was a
question, and what is listened for is its answer; `failed` set says that some of what
was asked was not done, as the reply tells. Neither changes what the bindle does: one
with lights shows them. Each is left out when unset.

The assistant can be interrupted while Hobo is working or the reply is playing.
After `listening_end` the bindle goes on sending audio (while the reply plays, only
if it can take the speaker's sound out of it). It is no part of the command: Hobo
listens to it for "stop" and the like, and answers that with `stop`, at which the
bindle silences the speaker; with `listen` set it then sends `wake` with `follow_up`
and audio, for the command that follows. The wake word interrupts too: the bindle stops the
speaker itself and sends `wake` with `interrupted` set, and Hobo gives up the turn
it was on and takes what follows as a new command.

A bindle that knows which room it is in names it as `room` in `hello`. What is then
asked for with no room named ("turn on the lights", "play some jazz") is meant for that
room. It changes nothing in what the two send each other.

Hobo can have the bindle hold a reply while someone talks over it (`pause_on_speech`
in Hobo's config): `pause` when what they begin to say may be for it ("no, ...", "Hobo,
..."), or is a "stop" that may go on ("stop the music" is a command of its own, not a
"stop" and more), at which the bindle stops playing
but keeps what it has and what still comes, and goes on sending the microphone's audio,
now without its own voice in it. Then either `resume`, if what was said was not for
Hobo, and the bindle plays on from where it stopped; or `stop` as above. A `pause` can
come before the reply does, while Hobo is still working: the reply is then held from
its start. Anything that ends the turn or starts another ends the hold as well: `idle`,
listening on after the reply, the wake word, a lost connection. A `pause` that comes
once the bindle has played the reply out is let pass.
While it holds a reply the bindle sends audio whether or not it can take the speaker's
sound out of it: there is none, and without the audio Hobo would not hear the person
finish. So Hobo takes a bindle that has sent no audio for two seconds as holding
nothing.

A bindle with a camera says so with `camera` in `hello`. Hobo then asks it for a
picture with `look`, when a command needs one ("what do you see?"), and the bindle
answers with `image` and, as the next binary frame, the picture as a JPEG, under a thousand
pixels on its longer side. If it cannot take one, it answers with `image` that
has `failed` set to the reason, and no frame follows. A bindle without a camera is not
asked.

Each `wake` carries a `turn` number, and Hobo puts it on everything it sends for
that command. What is left of an interrupted turn can still be on its way when the next
one starts; the bindle drops any message whose number is not the current turn's.

Hobo also speaks without having been asked: when a timer runs out, and to say what was
asked in another room to be said in this one ("tell the kitchen dinner is ready").
`speak_start`, audio and `speak_end` as for a reply, but with no `turn`, as they answer
no command, and with `listen` unset (`failed` is set when it says what the timer was to
do and could not). It does so only once no command is being heard or answered
and the bindle has had time to play the last reply out, so a bindle waiting for the
wake word plays it at once, and can be interrupted over it as over a reply. Hobo stops it
itself with `stop` once it is no longer to be said: an alarm cancelled from another room
as it rings. After a `speak_end` or `stop` with `listen` set, Hobo waits as well for the
`wake` with `follow_up` that comes once the reply is played out, a few seconds at most. A
bindle that is hearing a command when it arrives ignores it, as it does the rest of an
earlier reply: the wake word was said just as it was sent. Hobo sees that from the `wake`
and says it again when that command is over. The `pause`, `resume` and `stop` Hobo sends
over what it says unasked carry the `turn` of the bindle's last `wake`, and none before
its first: that is still the bindle's current turn, so they are not to be dropped as an
earlier turn's.

A bindle that says `played` in `hello` tells Hobo how its speaker is getting on with
what it is sent to say: `played` with `left`, the seconds it still has to play of all it
was given, every half second or so while it plays (not while it holds a reply), and once
more with `done` set when the reply, or what was said unasked, has ended and been played
out: with `listen` set, before its `wake` with `follow_up`. It carries the `turn` of the
`speak_start` it is about, and none for what was said unasked. Hobo then knows how far
ahead of the speaker it is, what the speaker was saying when someone talked over it,
and when it fell quiet, where it would guess from what it sent and when: what is said
unasked waits for that `done`, and counts as said only once it has come, and a hold is
over when the bindle had played everything out. Nothing is sent after `stop`, nor when
the wake word cuts a reply off: Hobo knows the speaker is quiet then. Hobo goes on
guessing for a bindle that does not say `played`.

A bindle that can take new firmware over the network says what it runs in `hello`:
`firmware`, the SHA-256 of its firmware's ELF in hex, and `machine`, what that was built
for. When Hobo has other firmware for that machine, it sends `update` with `path` after
`ready`, before any turn: the bindle closes the connection, fetches the firmware over HTTPS
at that path on Hobo's address (its name and port, as it connects), checking Hobo's
certificate as it does here, and starts it. The path is good for one fetch, for a few
minutes. The new firmware keeps itself once Hobo has let it in (`ready`); one that does not
get that far goes back to the one before it. Hobo offers a bindle each firmware once while it
runs, and a bindle that does not say `firmware` none.

`event` is kept for what a bindle notices by itself, such as someone at the door. No
bindle sends one yet, and Hobo only logs it.
"""

from __future__ import annotations

import json
from enum import StrEnum

MIC_RATE = 16000
MIC_FRAME_SAMPLES = 1280  # 80 ms, the step the wake word model works in


class Msg(StrEnum):
    # bindle -> Hobo
    # id, token, room, camera, played (it sends `played`); wake_word, the file name of the
    # model it wakes with, which Hobo only shows; firmware and machine, what it runs (it can
    # be updated)
    HELLO = "hello"
    # turn, follow_up, interrupted; wake word heard, or a question to answer: audio follows
    WAKE = "wake"
    EVENT = "event"  # name, data: anything else a bindle notices (e.g. a person at the door)
    # Announces one binary frame holding a JPEG: the answer to `look`. Or `failed`: no picture.
    IMAGE = "image"
    # left, the seconds of speech still to play; done, once it has ended and played out;
    # turn, of its speak_start. Only from a bindle that says `played` in its hello.
    PLAYED = "played"
    # Hobo -> bindle
    READY = "ready"
    # These carry the `turn` of the wake they belong to, up to `idle`.
    LISTENING_END = "listening_end"  # the command is complete
    TRANSCRIPT = "transcript"  # text
    # rate; without `turn` if nobody asked (a timer, or a message from another room)
    SPEAK_START = "speak_start"
    SPEAK_END = "speak_end"  # listen; asked, failed: only when set
    STOP = "stop"  # listen; be quiet at once, and then listen for a command if `listen`
    LOOK = "look"  # take a picture and send it as `image`
    PAUSE = "pause"  # hold the reply: someone is talking over it
    RESUME = "resume"  # play on: it was not for Hobo
    IDLE = "idle"  # turn over with nothing (more) to play
    UPDATE = "update"  # path: fetch new firmware there over HTTPS, and start it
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
