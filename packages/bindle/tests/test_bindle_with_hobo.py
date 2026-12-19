"""The bindle against Hobo's own server and session code, over a connection held in
memory, with stand-ins for the speech models and the LLM."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

import aiohttp
import pytest
from bindle.client import State
from bindle_rig import Rig, until
from hobo import clips
from hobo.config import Config
from hobo.llm import Turn
from hobo.pipeline import Engine
from hobo.server import handle
from hobo.timers import Timers
from hobo.tools.base import asker
from hobo.vad import Endpointer
from protocol import MIC_FRAME_SAMPLES, Msg, decode
from websockets.exceptions import ConnectionClosedOK

SILENCE = bytes(MIC_FRAME_SAMPLES * 2)
SPEECH = b"\x00\x10" * MIC_FRAME_SAMPLES
WAKE = b"\x00\x20" * MIC_FRAME_SAMPLES
VOICE = b"\x01\x00" * 2400  # what the stand-in for the voice says for any sentence
CLOSED = object()


class End:
    """One end of a connection held in memory; `got` is what arrived at it. Given the
    bindle's audio, microphone audio sent while the speaker plays counts as an echo."""

    def __init__(self, audio=None):
        self.inbox, self.other, self.got, self.audio = asyncio.Queue(), None, [], audio

    async def send(self, message):
        if self.audio and isinstance(message, bytes) and self.audio.playing:
            self.audio.echoes += 1
        self.other.inbox.put_nowait(message)

    async def recv(self):
        message = await self.inbox.get()
        if message is CLOSED:
            self.inbox.put_nowait(CLOSED)
            raise ConnectionClosedOK(None, None)
        self.got.append(message)
        return message

    async def close(self, code=1000, reason=""):
        for end in (self, self.other):
            end.inbox.put_nowait(CLOSED)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return await self.recv()
        except ConnectionClosedOK:
            raise StopAsyncIteration from None


class Assistant:
    def __init__(self):
        self.asked = []

    async def warm_up(self):
        pass

    async def ask(self, text, on_text=None):
        self.asked.append(text)
        on_text("Done.")
        return Turn(reply="Done.")


def _kinds(messages):
    return ["audio" if isinstance(m, bytes) else decode(m) for m in messages]


def _rig(heard, keep_listening=False, voice=None, timers=None, pause=False, **audio):
    """A bindle and a hobo joined in memory. Hobo hears `heard`, one text for
    each command in turn. `voice` is the Sonos rooms it can speak in."""
    cfg = Config()
    cfg.conversation.keep_listening = keep_listening
    cfg.conversation.pause_on_speech = pause
    assistant = Assistant()
    heard = iter(heard)
    engine = Engine(
        cfg=cfg,
        stt=NS(transcribe=lambda pcm: next(heard)),
        tts=NS(sample_rate=24000, synthesize=lambda text: VOICE),
        # Hobo's own end-of-speech logic, told what is speech by the frames' content.
        new_endpointer=lambda: Endpointer(cfg.vad, lambda chunk: float(any(chunk)),
                                          len(SILENCE)),
        new_assistant=lambda: assistant,
        voice=voice,
        timers=timers,
    )
    ends = []

    @asynccontextmanager
    async def connect():
        bindle_end, hobo_end = End(rig.audio), End()
        bindle_end.other, hobo_end.other = hobo_end, bindle_end
        ends.append((bindle_end, hobo_end))
        server = asyncio.create_task(handle(hobo_end, engine))
        try:
            yield bindle_end
        finally:
            server.cancel()

    rig = Rig([WAKE] + [SPEECH] * 3, connect=connect, word=WAKE, quiet=SILENCE, **audio)
    rig.engine = engine
    return rig, assistant, ends


async def test_a_command_and_the_quiet_after_it_with_keep_listening(monkeypatch):
    monkeypatch.setattr("bindle.client.SETTLE_SECONDS", 0.01)
    rig, assistant, ends = _rig(["lights off"], keep_listening=True)
    await rig.turn(timeout=5)
    [(to_bindle, to_hobo)] = ends

    assert assistant.asked == ["lights off"]
    assert _kinds(to_bindle.got) == [
        (Msg.READY, {}), (Msg.LISTENING_END, {"turn": 1}),
        (Msg.TRANSCRIPT, {"text": "lights off", "turn": 1}),
        (Msg.SPEAK_START, {"rate": 24000, "turn": 1}), "audio",
        (Msg.SPEAK_END, {"listen": True, "turn": 1}),
        (Msg.IDLE, {"turn": 2}),  # nothing more was said
    ]
    wakes = [data for kind, data in (m for m in _kinds(to_hobo.got) if m != "audio")
             if kind is Msg.WAKE]
    assert wakes == [{"turn": 1}, {"turn": 2, "follow_up": True}]
    assert rig.audio.played == [(VOICE, 24000)] and rig.audio.echoes == 0
    assert rig.bindle.state is State.IDLE and rig.bindle.trouble is None
    await rig.stop()


async def test_stop_said_with_the_wake_word_over_a_reply_silences_it(monkeypatch):
    monkeypatch.setattr("bindle.client.SETTLE_SECONDS", 0.01)
    # A reply that takes five seconds to play, and would be listened on after.
    rig, assistant, ends = _rig(["what is stockholm", "Stop."], keep_listening=True,
                                chunk_seconds=5.0)
    rig.start()
    await until(lambda: rig.bindle.state is State.SPEAKING)
    rig.audio.say(WAKE, *[SPEECH] * 3)
    await rig.turn(timeout=3)  # well before the reply would have ended by itself
    [(to_bindle, to_hobo)] = ends

    assert assistant.asked == ["what is stockholm"]  # "stop" is obeyed, not answered
    wakes = [data for kind, data in (m for m in _kinds(to_hobo.got) if m != "audio")
             if kind is Msg.WAKE]
    # After the stop it does not listen on, as it would after a reply with
    # keep_listening: nothing more is heard or said until the wake word.
    assert wakes == [{"turn": 1}, {"turn": 2, "interrupted": True}]
    assert _kinds(to_bindle.got)[-1] == (Msg.IDLE, {"turn": 2})
    assert rig.audio.stops == 1 and rig.bindle.state is State.IDLE  # at the wake word
    await rig.stop()


async def test_a_plain_stop_over_a_reply_silences_it():
    # No wake word: the bindle takes its own voice out of what it hears, sends that
    # on while the reply plays, and Hobo hears the "stop" in it.
    rig, assistant, ends = _rig(["what is stockholm", "Stop."], chunk_seconds=5.0,
                                cancels_echo=True)
    rig.start()
    await until(lambda: rig.bindle.state is State.SPEAKING)
    rig.audio.say(*[SPEECH] * 10)
    await rig.turn(timeout=3)  # well before the reply would have ended by itself
    [(to_bindle, _)] = ends

    assert assistant.asked == ["what is stockholm"]
    # Cut off while the person is still speaking, and what they go on to say is not
    # listened to.
    assert _kinds(to_bindle.got)[-1] == (Msg.STOP, {"listen": False, "turn": 1})
    assert rig.audio.stops == 1 and rig.bindle.state is State.IDLE
    assert rig.bindle.trouble is None
    await rig.stop()


async def test_after_a_stop_the_next_command_needs_the_wake_word_with_keep_listening():
    # In a room full of sound there is always a next "command" otherwise, which is
    # answered and stopped in its turn.
    rig, assistant, _ = _rig(["what is stockholm", "Stop.", "lights off"],
                             keep_listening=True, chunk_seconds=5.0, cancels_echo=True)
    rig.start()
    await until(lambda: rig.bindle.state is State.SPEAKING)
    rig.audio.say(*[SPEECH] * 3)
    await until(lambda: rig.audio.stops and rig.bindle.state is State.IDLE)
    assert rig.bindle.states.count(State.LISTENING) == 1  # for the first command
    rig.audio.chunk_seconds = 0.01
    rig.audio.say(*[SPEECH] * 3)  # the room: not heard
    await asyncio.sleep(0.1)
    assert assistant.asked == ["what is stockholm"]
    rig.audio.say(WAKE, *[SPEECH] * 3)
    await until(lambda: len(assistant.asked) >= 2)
    assert assistant.asked == ["what is stockholm", "lights off"]
    await rig.stop()


class Speaker:
    """Takes a clip as a Sonos speaker does: by fetching it."""

    def __init__(self):
        self.fetched = []

    async def get_player_id(self):
        return "RINCON_1"

    async def play_clip(self, uri):
        self.fetched.append(asyncio.create_task(self._fetch(uri)))
        return [{"success": True}, {"id": "clip-1"}]

    async def _fetch(self, uri):
        async with aiohttp.ClientSession() as http, http.get(uri) as response:
            return await response.read()

    async def close(self):
        pass


def _kitchen(monkeypatch):
    """A Sonos room for Hobo to speak in, and the speaker in it. All of it real but the
    speaker: the server it fetches the reply from is Hobo's own."""
    monkeypatch.setattr(clips, "PLAYED_SPARE_SECONDS", 0.0)
    speaker = Speaker()
    voice = clips.SonosVoice([NS(player_name="Kitchen", uid="1", ip_address="127.0.0.1")],
                             0, server=clips.ClipServer("127.0.0.1", 0),
                             connect=lambda found: speaker)
    return voice, speaker


async def test_a_reply_spoken_in_the_bindles_sonos_room(monkeypatch):
    monkeypatch.setattr("bindle.client.SETTLE_SECONDS", 0.01)
    voice, speaker = _kitchen(monkeypatch)
    rig, assistant, ends = _rig(["lights off"], keep_listening=True, voice=voice)
    rig.bindle.cfg.room, rig.bindle.cfg.speak_in_room = "kitchen", True
    try:
        await rig.turn(timeout=5)
        [(to_bindle, to_hobo)] = ends

        assert assistant.asked == ["lights off"]
        assert _kinds(to_hobo.got)[0] == (Msg.HELLO, {"id": "mac", "token": "t",
                                                      "wake_word": "hey_hobo.onnx",
                                                      "room": "kitchen",
                                                      "speak_in_room": True})
        assert _kinds(to_bindle.got) == [
            (Msg.READY, {}), (Msg.LISTENING_END, {"turn": 1}),
            (Msg.TRANSCRIPT, {"text": "lights off", "turn": 1}),
            (Msg.SPEAK_START, {"rate": 24000, "remote": True, "turn": 1}),  # and no audio
            (Msg.SPEAK_END, {"listen": True, "turn": 1}),
            (Msg.IDLE, {"turn": 2}),
        ]
        assert (await speaker.fetched[0])[44:] == VOICE  # the room got it, after a WAV header
        assert rig.audio.played == [] and rig.bindle.trouble is None
        await rig.stop()
    finally:
        await voice.close()


CHIME = b"\x02\x00" * 1200
RING = b"\x03\x00" * 120  # rung ten times, as long as the chime


def _runs(messages):
    """As `_kinds`, with audio that came in several pieces as one."""
    kinds = _kinds(messages)
    return [k for i, k in enumerate(kinds) if k != "audio" or kinds[i - 1:i] != ["audio"]]


def _played(rig):
    return b"".join(pcm for pcm, _ in rig.audio.played)


async def _state(rig, state):
    await until(lambda: rig.bindle.state is state)


async def test_a_timer_that_runs_out_is_said_by_the_bindle_it_was_set_from(monkeypatch):
    monkeypatch.setattr("hobo.pipeline.SPEAKER_SPARE_SECONDS", 0.05)
    monkeypatch.setattr("hobo.pipeline.chime", lambda rate, sound: CHIME)
    monkeypatch.setattr("hobo.pipeline.ring", lambda rate, sound, times: RING * times)
    timers = Timers()
    rig, assistant, ends = _rig([], timers=timers)
    rig.audio._frames.clear()  # nobody says a word
    ticking = asyncio.create_task(timers.run())
    rig.start()
    await _state(rig, State.IDLE)

    asker.set("mac")  # as the tool is told when the command comes from this bindle
    await timers.set_timer(seconds=0.05, name="egg")
    await _state(rig, State.SPEAKING)
    await _state(rig, State.IDLE)
    await asyncio.sleep(0.1)
    [(to_bindle, to_hobo)] = ends

    # Nobody asked, so nothing is marked as for a turn, and the bindle played it.
    assert _runs(to_bindle.got) == [
        (Msg.READY, {}), (Msg.SPEAK_START, {"rate": 24000}), "audio",
        (Msg.SPEAK_END, {"listen": False})]
    assert _played(rig) == RING * 10 + VOICE and rig.audio.echoes == 0  # an egg timer rings
    assert rig.bindle.states == [State.OFFLINE, State.IDLE, State.SPEAKING, State.IDLE]
    assert timers.timers == [] and assistant.asked == []
    # And it did not listen on afterwards.
    assert [m for m in _kinds(to_hobo.got) if m != "audio"] == [
        (Msg.HELLO, {"id": "mac", "token": "t", "wake_word": "hey_hobo.onnx"})]
    ticking.cancel()
    await rig.stop()


async def test_a_timer_that_runs_out_during_a_command_is_said_when_the_talk_is_over(monkeypatch):
    monkeypatch.setattr("bindle.client.SETTLE_SECONDS", 0.01)
    monkeypatch.setattr("hobo.pipeline.SPEAKER_SPARE_SECONDS", 0.05)
    monkeypatch.setattr("hobo.pipeline.chime", lambda rate, sound: CHIME)
    rig, assistant, ends = _rig(["lights off"], keep_listening=True)
    rig.start()
    await _state(rig, State.SPEAKING)  # the reply to "lights off"
    [session] = rig.engine.sessions.values()
    saying = asyncio.create_task(session.announce("Your egg timer is done."))
    await rig.turn(timeout=5)  # the reply, and the listening on after it, which hears nothing
    assert await asyncio.wait_for(saying, 5)
    await _state(rig, State.IDLE)
    await asyncio.sleep(0.1)
    [(to_bindle, _)] = ends

    # After all of that, not into the reply nor into the listening.
    assert _runs(to_bindle.got)[-6:] == [
        "audio", (Msg.SPEAK_END, {"listen": True, "turn": 1}), (Msg.IDLE, {"turn": 2}),
        (Msg.SPEAK_START, {"rate": 24000}), "audio", (Msg.SPEAK_END, {"listen": False})]
    assert _played(rig) == VOICE + CHIME + VOICE
    assert rig.audio.echoes == 0 and rig.bindle.state is State.IDLE
    assert assistant.asked == ["lights off"]
    await rig.stop()


async def test_the_wake_word_over_a_timer_being_said_gives_a_command_and_it_is_said_again(
        monkeypatch):
    monkeypatch.setattr("hobo.pipeline.SPEAKER_SPARE_SECONDS", 0.05)
    # A chime that takes the bindle's speaker a second to play.
    monkeypatch.setattr("hobo.pipeline.chime", lambda rate, sound: bytes(48000))
    rig, assistant, ends = _rig(["lights off"], chunk_seconds=0.1)
    rig.audio._frames.clear()
    rig.start()
    await _state(rig, State.IDLE)
    [session] = rig.engine.sessions.values()
    saying = asyncio.create_task(session.announce("Your egg timer is done."))
    await _state(rig, State.SPEAKING)
    rig.audio.say(WAKE, *[SPEECH] * 3)
    await _state(rig, State.LISTENING)
    assert rig.audio.stops == 1 and not saying.done()  # silenced for the command
    rig.audio.chunk_seconds = 0.001
    assert await asyncio.wait_for(saying, 5)
    await _state(rig, State.IDLE)

    assert assistant.asked == ["lights off"]
    starts = [m for m in _kinds(ends[0][0].got) if m != "audio" and m[0] is Msg.SPEAK_START]
    assert starts == [(Msg.SPEAK_START, {"rate": 24000}),  # the timer, cut off
                      (Msg.SPEAK_START, {"rate": 24000, "turn": 1}),  # the reply
                      (Msg.SPEAK_START, {"rate": 24000})]  # the timer again
    assert rig.audio.echoes == 0
    await rig.stop()


def _hears(rig, first, then):
    """Hobo hears `first` as the command and `then` in whatever is said after it, however
    often it looks at that while it is being said."""
    texts = iter([first])
    rig.engine.stt.transcribe = lambda pcm: next(texts, then)


async def test_a_reply_is_held_while_the_room_talks_and_then_played_to_its_end():
    rig, assistant, ends = _rig([], pause=True, chunk_seconds=0.4, cancels_echo=True)
    _hears(rig, "what is stockholm", "Not now, darling.")
    rig.start()
    await _state(rig, State.SPEAKING)
    rig.audio.say(*[SPEECH] * 10)  # most of a second of talk, not for the assistant
    await until(lambda: rig.audio.pauses)
    held_at = len(rig.bindle.states)
    await until(lambda: rig.audio.resumes)
    assert rig.bindle.states[held_at:] == [] and rig.bindle.state is State.SPEAKING
    await rig.turn(timeout=5)
    [(to_bindle, _)] = ends

    kinds = [m[0] for m in _kinds(to_bindle.got) if m != "audio"]
    assert kinds == [Msg.READY, Msg.LISTENING_END, Msg.TRANSCRIPT, Msg.SPEAK_START,
                     Msg.SPEAK_END, Msg.PAUSE, Msg.RESUME]
    assert (rig.audio.pauses, rig.audio.resumes, rig.audio.stops) == (1, 1, 0)
    assert assistant.asked == ["what is stockholm"]
    assert rig.bindle.state is State.IDLE and rig.bindle.trouble is None
    await rig.stop()


async def test_a_command_said_over_a_reply_is_answered_without_being_said_again():
    rig, assistant, ends = _rig([], pause=True, chunk_seconds=5.0, cancels_echo=True)
    _hears(rig, "what is stockholm", "No, turn on the kitchen lights.")
    rig.start()
    await _state(rig, State.SPEAKING)
    rig.audio.say(*[SPEECH] * 10)  # said once, over the reply, and then quiet
    await until(lambda: rig.audio.pauses)
    rig.audio.chunk_seconds = 0.01  # the next reply is a short one
    await rig.turn(timeout=5)
    [(to_bindle, to_hobo)] = ends

    assert assistant.asked == ["what is stockholm", "turn on the kitchen lights."]
    wakes = [data for kind, data in (m for m in _kinds(to_hobo.got) if m != "audio")
             if kind is Msg.WAKE]
    assert wakes == [{"turn": 1}, {"turn": 2, "follow_up": True}]
    told = [m for m in _kinds(to_bindle.got) if m != "audio"]
    assert told[5:8] == [(Msg.PAUSE, {"turn": 1}), (Msg.STOP, {"listen": True, "turn": 1}),
                         (Msg.LISTENING_END, {"turn": 2})]  # at once: nothing to hear
    assert (Msg.TRANSCRIPT, {"text": "turn on the kitchen lights.", "turn": 2}) in told
    assert rig.audio.stops == 1
    assert rig.bindle.state is State.IDLE and rig.bindle.trouble is None
    await rig.stop()


async def test_a_pause_in_what_is_said_over_a_held_reply_does_not_end_it():
    # "No wait", a pause of half a second, and then the rest. The pause is longer than
    # the quiet that ends a command, and the words before it were once answered alone.
    rig, assistant, _ = _rig([], pause=True, chunk_seconds=5.0, cancels_echo=True)
    before_the_pause = 25 * len(SPEECH)
    texts = iter(["what is stockholm"])
    rig.engine.stt.transcribe = lambda pcm: next(texts, None) or (
        "No wait." if len(pcm) <= before_the_pause + 8 * len(SPEECH)
        else "No wait, turn on the kitchen lights.")
    rig.start()
    await _state(rig, State.SPEAKING)
    rig.audio.say(*[SPEECH] * 25, *[SILENCE] * 7, *[SPEECH] * 25)
    await until(lambda: rig.audio.pauses)
    rig.audio.chunk_seconds = 0.01  # the next reply is a short one
    await rig.turn(timeout=5)

    assert assistant.asked == ["what is stockholm", "turn on the kitchen lights."]
    assert rig.audio.stops == 1
    assert rig.bindle.state is State.IDLE and rig.bindle.trouble is None
    await rig.stop()


def _slow(assistant, seconds=0.4):
    """Have the assistant take its time, so that there is work to talk over."""
    async def ask(text, on_text=None):
        assistant.asked.append(text)
        await asyncio.sleep(seconds)
        on_text("Done.")
        return Turn(reply="Done.")

    assistant.ask = ask


@pytest.mark.parametrize("cancels_echo", [True, False])
async def test_a_reply_held_before_it_came_is_not_left_held(cancels_echo):
    # Whether or not the bindle can take its own voice out of what it hears: a reply
    # that is held makes no sound, so Hobo is sent the rest of what the person says,
    # and can say what is to become of the reply.
    rig, assistant, ends = _rig([], pause=True, chunk_seconds=0.05, cancels_echo=cancels_echo)
    _hears(rig, "what is stockholm", "No, wait.")
    _slow(assistant)
    rig.start()
    await _state(rig, State.WAITING)
    rig.audio.say(*[SPEECH] * 400)  # still being said when the reply comes
    await until(lambda: rig.audio.pauses)
    await rig.turn(timeout=5)
    [(to_bindle, _)] = ends

    kinds = [m[0] for m in _kinds(to_bindle.got) if m != "audio"]
    assert kinds == [Msg.READY, Msg.LISTENING_END, Msg.TRANSCRIPT, Msg.PAUSE, Msg.SPEAK_START,
                     Msg.SPEAK_END, Msg.STOP]
    assert rig.audio.echoes == 0
    assert rig.bindle.state is State.IDLE and rig.bindle.trouble is None
    await rig.stop()


async def test_a_reply_a_sonos_room_speaks_is_not_held(monkeypatch):
    # The room speaks on whatever the bindle is told, and the bindle sends no audio
    # over it: a hold begun while Hobo was working would never end.
    voice, speaker = _kitchen(monkeypatch)
    rig, assistant, ends = _rig([], pause=True, voice=voice)
    rig.bindle.cfg.room, rig.bindle.cfg.speak_in_room = "kitchen", True
    _hears(rig, "what is stockholm", "No, wait.")
    _slow(assistant)
    try:
        rig.start()
        await _state(rig, State.WAITING)
        rig.audio.say(*[SPEECH] * 400)  # still being said when the reply comes
        await until(lambda: rig.audio.pauses)
        await rig.turn(timeout=5)
        [(to_bindle, _)] = ends

        told = [m for m in _kinds(to_bindle.got) if m != "audio"]
        assert told[3:] == [
            (Msg.PAUSE, {"turn": 1}), (Msg.RESUME, {"turn": 1}),
            (Msg.SPEAK_START, {"rate": 24000, "remote": True, "turn": 1}),
            (Msg.SPEAK_END, {"listen": False, "turn": 1}),
        ]
        assert (await speaker.fetched[0])[44:] == VOICE
        assert rig.bindle.state is State.IDLE and rig.bindle.trouble is None
        await rig.stop()
    finally:
        await voice.close()


async def test_hobo_looks_through_the_bindles_camera_to_answer():
    from hobo.config import VisionConfig
    from hobo.vision import Vision

    described = []

    async def describe(picture, question):
        described.append((picture, question))
        return "A red mug."

    rig, assistant, ends = _rig(["what am I holding"])
    vision = rig.engine.vision = Vision(VisionConfig("eyes"), None, describe=describe)
    vision.see = rig.engine._see
    rig.bindle.camera = NS(snap=lambda: b"\xff\xd8 a picture")

    async def ask(text, on_text=None):  # as the model does, when it calls the tool
        seen = await vision.look("What is the user holding?")
        on_text(seen)
        return Turn(reply=seen)

    assistant.ask = ask
    await rig.turn(timeout=5)
    [(to_bindle, to_hobo)] = ends

    assert described == [(b"\xff\xd8 a picture", "What is the user holding?")]
    assert (Msg.LOOK, {"turn": 1}) in _kinds(to_bindle.got)
    assert _kinds(to_hobo.got)[0] == (Msg.HELLO, {"id": "mac", "token": "t",
                                                  "wake_word": "hey_hobo.onnx", "camera": True})
    assert rig.bindle.trouble is None and rig.audio.played
    await rig.stop()
