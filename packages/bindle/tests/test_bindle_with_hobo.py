"""The bindle against Hobo's own server and session code, over a connection held in
memory, with stand-ins for the speech models and the LLM."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

from bindle.client import State
from bindle_rig import Rig
from hobo.config import Config
from hobo.llm import Turn
from hobo.pipeline import Engine
from hobo.server import handle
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


def _rig(heard, keep_listening=False, voice=None, **audio):
    """A bindle and a hobo joined in memory. Hobo hears `heard`, one text for
    each command in turn. `voice` is the Sonos rooms it can speak in."""
    cfg = Config()
    cfg.conversation.keep_listening = keep_listening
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
    while rig.bindle.state is not State.SPEAKING:
        await asyncio.sleep(0.001)
    rig.audio.say(WAKE, *[SPEECH] * 3)
    await rig.turn(timeout=3)  # well before the reply would have ended by itself
    [(to_bindle, to_hobo)] = ends

    assert assistant.asked == ["what is stockholm"]  # "stop" is obeyed, not answered
    wakes = [data for kind, data in (m for m in _kinds(to_hobo.got) if m != "audio")
             if kind is Msg.WAKE]
    # After the stop it listens on, as after any reply with keep_listening, and nothing
    # more is said.
    assert wakes == [{"turn": 1}, {"turn": 2, "interrupted": True},
                     {"turn": 3, "follow_up": True}]
    assert _kinds(to_bindle.got)[-2:] == [
        (Msg.STOP, {"listen": True, "turn": 2}), (Msg.IDLE, {"turn": 3})]
    # Silenced at the wake word; Hobo's `stop` then finds nothing left to silence.
    assert rig.audio.stops == 2 and rig.bindle.state is State.IDLE
    await rig.stop()


async def test_a_plain_stop_over_a_reply_silences_it():
    # No wake word: the bindle takes its own voice out of what it hears, sends that
    # on while the reply plays, and Hobo hears the "stop" in it.
    rig, assistant, ends = _rig(["what is stockholm", "Stop.", "Stop."], chunk_seconds=5.0,
                                cancels_echo=True)
    rig.start()
    while rig.bindle.state is not State.SPEAKING:
        await asyncio.sleep(0.001)
    rig.audio.say(*[SPEECH] * 10)
    await rig.turn(timeout=3)  # well before the reply would have ended by itself
    [(to_bindle, _)] = ends

    assert assistant.asked == ["what is stockholm"]
    # Cut off while the person is still speaking, so the rest is listened to: more of
    # the same, which is no command.
    stops = [m for m in _kinds(to_bindle.got) if m != "audio" and m[0] is Msg.STOP]
    assert stops == [(Msg.STOP, {"listen": True, "turn": 1})]
    assert _kinds(to_bindle.got)[-1] == (Msg.IDLE, {"turn": 2})
    assert rig.audio.stops == 1 and rig.bindle.state is State.IDLE
    assert rig.bindle.trouble is None
    await rig.stop()


async def test_after_a_stop_the_next_command_needs_no_wake_word_with_keep_listening():
    rig, assistant, _ = _rig(["what is stockholm", "Stop.", "lights off"],
                                keep_listening=True, chunk_seconds=5.0, cancels_echo=True)
    rig.start()
    while rig.bindle.state is not State.SPEAKING:
        await asyncio.sleep(0.001)
    rig.audio.say(*[SPEECH] * 3)
    while rig.audio.stops == 0 or rig.bindle.state is not State.LISTENING:
        await asyncio.sleep(0.001)  # stopped, and listening without having been idle
    assert State.IDLE not in rig.bindle.states[2:]
    rig.audio.chunk_seconds = 0.01
    rig.audio.say(*[SPEECH] * 3)
    while len(assistant.asked) < 2:
        await asyncio.sleep(0.001)
    assert assistant.asked == ["what is stockholm", "lights off"]
    await rig.stop()


async def test_a_reply_spoken_in_the_bindles_sonos_room(monkeypatch):
    # All of it real but the speaker: the bindle, Hobo's session, and the server the
    # speaker fetches the reply from.
    import aiohttp
    from hobo import clips

    monkeypatch.setattr("bindle.client.SETTLE_SECONDS", 0.01)
    monkeypatch.setattr(clips, "PLAYED_SPARE_SECONDS", 0.0)
    fetched = []

    class Speaker:
        """Takes a clip as a Sonos speaker does: by fetching it."""

        async def get_player_id(self):
            return "RINCON_1"

        async def play_clip(self, uri):
            fetched.append(asyncio.create_task(self._fetch(uri)))
            return [{"success": True}, {"id": "clip-1"}]

        async def _fetch(self, uri):
            async with aiohttp.ClientSession() as http, http.get(uri) as response:
                return await response.read()

        async def close(self):
            pass

    server = clips.ClipServer("127.0.0.1", 0)
    voice = clips.SonosVoice([NS(player_name="Kitchen", uid="1", ip_address="127.0.0.1")],
                             0, server=server, connect=lambda speaker: Speaker())
    rig, assistant, ends = _rig(["lights off"], keep_listening=True, voice=voice)
    rig.bindle.cfg.sonos_room = "kitchen"
    try:
        await rig.turn(timeout=5)
        [(to_bindle, to_hobo)] = ends

        assert assistant.asked == ["lights off"]
        assert _kinds(to_hobo.got)[0] == (Msg.HELLO, {"id": "mac", "token": "t",
                                                      "sonos": "kitchen"})
        assert _kinds(to_bindle.got) == [
            (Msg.READY, {}), (Msg.LISTENING_END, {"turn": 1}),
            (Msg.TRANSCRIPT, {"text": "lights off", "turn": 1}),
            (Msg.SPEAK_START, {"rate": 24000, "remote": True, "turn": 1}),  # and no audio
            (Msg.SPEAK_END, {"listen": True, "turn": 1}),
            (Msg.IDLE, {"turn": 2}),
        ]
        assert (await fetched[0])[44:] == VOICE  # the room got it, after a WAV header
        assert rig.audio.played == [] and rig.bindle.trouble is None
        await rig.stop()
    finally:
        await voice.close()
