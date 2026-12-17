"""A whole turn through Session, with stand-ins for the models."""

import asyncio
import json
import logging
import threading
import time
from types import SimpleNamespace as NS

import pytest
from hobo.config import Config
from hobo.llm import Turn
from hobo.pipeline import Engine, Session, cuts_in, is_command, is_stop
from hobo.tts import Sentences


class FakeAssistant:
    def __init__(self, reply):
        self.reply, self.asked, self.warmed = reply, [], 0

    async def warm_up(self):
        self.warmed += 1

    async def ask(self, text, on_text=None):
        self.asked.append(text)
        for word in self.reply.split(" "):
            on_text(word + " ")
        return Turn(reply=self.reply)


def _session(heard, reply, results):
    """`results` is what the endpointer returns for each audio frame fed."""
    sent = []

    async def send(message):
        sent.append(message if isinstance(message, bytes) else json.loads(message))

    results = iter(results)
    endpointer = NS(audio=b"pcm", feed=lambda pcm: next(results))
    assistant = FakeAssistant(reply)
    engine = Engine(
        cfg=Config(),
        stt=NS(transcribe=lambda pcm: heard),
        tts=NS(sample_rate=24000, synthesize=lambda text: text.encode()),
        new_endpointer=lambda: endpointer,
        new_assistant=lambda: assistant,
    )
    return Session(engine, send), sent, assistant


async def test_full_turn_speaks_each_sentence():
    session, sent, assistant = _session("lights off", "Done. Anything else?", [None, "end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session.on_audio(b"b")
    await session._turn

    assert assistant.asked == ["lights off"] and assistant.warmed == 1
    assert [m["type"] for m in sent if isinstance(m, dict)] == [
        "listening_end", "transcript", "speak_start", "speak_end"]
    assert [m for m in sent if isinstance(m, bytes)] == [b"Done.", b"Anything else?"]


async def test_a_reply_that_asks_something_is_listened_to_for_its_answer():
    session, sent, assistant = _session("Okay.", "Which room?", ["end", "end", "end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == []  # after the wake word a lone "okay" is noise
    assert sent[-1] == {"type": "idle"}

    assistant.reply = "Which room?"
    session.engine.stt.transcribe = lambda pcm: "the lights"
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert sent[-1] == {"type": "speak_end", "listen": True}

    assistant.reply = "Done."
    session.engine.stt.transcribe = lambda pcm: "Okay."
    await session.on_wake(follow_up=True)
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == ["the lights", "Okay."]  # as an answer it counts
    assert sent[-1] == {"type": "speak_end", "listen": False}


async def test_a_question_is_recognised_by_how_the_reply_ends():
    for reply, asks in [("Which room?", True), ('Did you mean "musik"? ', True),
                        ("Which one? \U0001f60a", True), ("Done.", False),
                        ("Why not? It is off now.", False)]:
        session, sent, _ = _session("the lights", reply, ["end"])
        await session.on_wake()
        await session.on_audio(b"a")
        await session._turn
        assert sent[-1] == {"type": "speak_end", "listen": asks}, reply


async def test_keep_listening_takes_the_next_command_without_the_wake_word():
    session, sent, assistant = _session("lights off", "Done.", ["end", "end", "end", "timeout"])
    session.engine.cfg.conversation.keep_listening = True
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert sent[-1] == {"type": "speak_end", "listen": True}

    session.engine.stt.transcribe = lambda pcm: "and the kitchen"
    await session.on_wake(follow_up=True)
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == ["lights off", "and the kitchen"]

    # Nothing was asked, so "okay" is no answer: it ends the exchange.
    session.engine.stt.transcribe = lambda pcm: "Okay."
    await session.on_wake(follow_up=True)
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == ["lights off", "and the kitchen"] and sent[-1] == {"type": "idle"}

    # And so does saying nothing.
    await session.on_wake(follow_up=True)
    await session.on_audio(b"a")
    assert sent[-1] == {"type": "idle"}


async def test_follow_up_listening_can_be_switched_off():
    session, sent, _ = _session("the lights", "Which room?", ["end"])
    session.engine.cfg.conversation.follow_up = False
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert sent[-1] == {"type": "speak_end", "listen": False}


async def test_nothing_heard_goes_idle_without_asking():
    session, sent, assistant = _session("", "unused", ["end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == []
    assert [m["type"] for m in sent] == ["listening_end", "transcript", "idle"]


async def test_wake_word_without_speech_goes_idle():
    session, sent, _ = _session("", "", ["timeout"])
    await session.on_wake()
    await session.on_audio(b"a")
    assert sent == [{"type": "idle"}] and session._turn is None


async def test_audio_outside_a_turn_is_ignored():
    session, sent, _ = _session("x", "y", [])
    await session.on_audio(b"a")
    await asyncio.sleep(0)
    assert sent == []


async def test_filler_is_ignored():
    session, sent, assistant = _session("Uh.", "unused", ["end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == [] and sent[-1] == {"type": "idle"}


def test_sentences_split_streamed_text():
    s = Sentences()
    out = []
    for piece in ["It is 21", ".5 degrees. The lig", "hts are off! Ok"]:
        out += s.feed(piece)
    assert out == ["It is 21.5 degrees.", "The lights are off!"]
    assert s.flush() == ["Ok"] and s.flush() == []


async def test_a_bindle_leaving_mid_reply_ends_the_turn_quietly(caplog):
    session, _, assistant = _session("lights off", "One. Two. Three.", [None, "end"])
    gone = False

    def slow(text):  # so that sentences are still waiting when the bindle leaves
        time.sleep(0.2)
        return text.encode()

    session.engine.tts.synthesize = slow

    async def ask(text, on_text=None):
        on_text("One. Two. Three. ")
        await asyncio.sleep(3600)  # the model is still writing

    async def send(message):
        if gone:
            raise ConnectionError("connection closed")

    assistant.ask, session.send = ask, send
    await session.on_wake()
    await session.on_audio(b"a")
    await session.on_audio(b"b")
    await asyncio.sleep(0.05)
    gone = True
    await session.close()
    await asyncio.gather(session._turn, return_exceptions=True)
    assert session._turn.cancelled() and "turn failed" not in caplog.text


async def test_a_new_wake_word_abandons_the_answer_still_in_progress():
    # A bindle only reports a wake word when idle, so it gave up on that answer.
    session, _, assistant = _session("lights off", "Done.", [None, "end"])

    async def never(text, on_text=None):
        await asyncio.sleep(3600)

    assistant.ask = never
    await session.on_wake()
    await session.on_audio(b"a")
    await session.on_audio(b"b")
    await asyncio.sleep(0.01)
    stuck = session._turn
    await session.on_wake()
    await asyncio.gather(stuck, return_exceptions=True)
    assert stuck.cancelled() and session._endpointer is not None
    await session.close()


async def test_an_abandoned_reply_is_not_ended_with_idle():
    # The bindle is already listening to the new command when Hobo hears of it,
    # and would take an `idle` as the end of that one.
    session, sent, assistant = _session("lights off", "One. Two.", ["end"])

    async def halfway(text, on_text=None):
        on_text("One. ")
        await asyncio.sleep(3600)

    assistant.ask = halfway
    await session.on_wake()
    await session.on_audio(b"a")
    await _until(lambda: b"One." in sent)
    stuck = session._turn
    await session.on_wake()
    await asyncio.gather(stuck, return_exceptions=True)
    assert sent[-2:] == [{"type": "speak_start", "rate": 24000}, b"One."]
    await session.close()


async def _until(check, seconds=2.0):
    async def poll():
        while not check():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), seconds)


@pytest.mark.parametrize("text, answering, command", [
    ("30", False, True), ("30%.", True, True), ("2.", True, True), ("Volume 20.", False, True),
    ("", False, False), ("...", True, False), ("Uh.", True, False), ("Thanks!", True, False),
    ("Okay.", False, False), ("Okay.", True, True),
])
def test_a_spoken_number_is_a_command_but_a_filler_is_not(text, answering, command):
    assert is_command(text, answering) is command


async def test_a_number_given_as_an_answer_is_acted_on():
    # Whisper writes a spoken "thirty percent" as "30%".
    session, sent, assistant = _session("30%.", "Done.", ["end"])
    session._asked = True  # the reply before asked "How bright?"
    await session.on_wake(follow_up=True)
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == ["30%."] and sent[-1]["type"] == "speak_end"


@pytest.mark.parametrize("stage", ["stt", "tts"])
async def test_a_model_runs_one_call_at_a_time_even_when_a_turn_is_abandoned(stage):
    # A worker thread cannot be stopped, so the lock is held until it has finished.
    release, guard = threading.Event(), threading.Lock()
    running, most = [0], [0]

    def model(_):
        with guard:
            running[0] += 1
            most[0] = max(most[0], running[0])
        release.wait(5)
        with guard:
            running[0] -= 1
        return "lights off" if stage == "stt" else b"pcm"

    a, _, _ = _session("lights off", "Done.", [])
    if stage == "stt":
        a.engine.stt.transcribe = model
    else:
        a.engine.tts.synthesize = model
    a.engine.new_endpointer = lambda: NS(audio=b"pcm", feed=lambda pcm: "end")
    b = Session(a.engine, a.send, "b")  # a second bindle

    await a.on_wake()
    await a.on_audio(b"x")
    await _until(lambda: running[0] == 1)  # a is in the model
    await b.on_wake()
    await b.on_audio(b"x")
    await asyncio.sleep(0.05)  # b waits for the model
    await a.close()  # a's bindle goes away
    await asyncio.sleep(0.05)
    assert most[0] == 1  # b has not started beside a's call that is still running
    release.set()
    await asyncio.wait_for(b._turn, 5)
    assert a._turn.cancelled() and most[0] == 1


async def test_a_sentence_that_cannot_be_spoken_is_skipped():
    session, sent, _ = _session("lights off", "One. Two. Three.", ["end"])

    def synthesize(text):
        if text == "Two.":  # as Kokoro does for a few fragments, such as a lone dash
            raise ValueError("Nothing to synthesize")
        return text.encode()

    session.engine.tts.synthesize = synthesize
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert [m for m in sent if isinstance(m, bytes)] == [b"One.", b"Three."]
    assert sent[-1] == {"type": "speak_end", "listen": False}


async def test_a_turn_that_fails_says_so_and_goes_idle(caplog):
    # Without the `idle` the bindle would wait for a reply that never comes.
    session, sent, assistant = _session("lights off", "unused", ["end"])

    async def broken(text, on_text=None):
        raise RuntimeError("model server went away")

    assistant.ask = broken
    with caplog.at_level(logging.ERROR):
        await session.on_wake()
        await session.on_audio(b"a")
        await session._turn
    assert [m["type"] for m in sent] == ["listening_end", "transcript", "error", "idle"]
    assert "turn failed" in caplog.text


async def test_keep_listening_stops_after_so_many_commands_in_a_row():
    session, sent, assistant = _session("lights off", "Done.", [])
    session.engine.new_endpointer = lambda: NS(audio=b"pcm", feed=lambda pcm: "end")
    talk = session.engine.cfg.conversation
    talk.keep_listening, talk.keep_listening_limit = True, 2

    async def command(follow_up):
        await session.on_wake(follow_up=follow_up)
        await session.on_audio(b"a")
        await session._turn
        return sent[-1]["listen"]

    # The wake word, then two commands without it; after that it is needed again.
    assert [await command(False), await command(True), await command(True)] == [
        True, True, False]
    # A question is still listened to,
    assistant.reply = "Which room?"
    assert await command(True) is True
    # and the wake word starts the count again.
    assistant.reply = "Done."
    assert [await command(False), await command(True)] == [True, True]

    talk.keep_listening_limit = 0  # no limit
    assert all([await command(True) for _ in range(5)])


async def test_one_warm_up_at_a_time_and_none_left_after_close():
    session, _, assistant = _session("x", "y", [])
    started = []

    async def slow():  # a model server that is still loading
        started.append(1)
        await asyncio.sleep(3600)

    assistant.warm_up = slow
    for _ in range(3):
        await session.on_wake(follow_up=True)
        await asyncio.sleep(0)
    warm = session._warm
    await session.close()
    await asyncio.gather(warm, return_exceptions=True)
    assert started == [1] and warm.cancelled()


def test_what_asks_for_silence():
    for text in ("Shut up.", "Be quiet!", "Never mind.", "Okay, stop talking.", "Just shut up please"):
        assert is_stop(text) and is_stop(text, interrupting=True), text
    # Over the assistant's own voice these mean the same; at any other time "stop" is
    # for the music.
    for text in ("Stop.", "Stop it!", "Cancel.", "No, stop.", "Okay stop please", "Wait."):
        assert is_stop(text, interrupting=True) and not is_stop(text), text
    for text in ("Stop the music.", "I meant Gothenburg instead.", "Be quiet in the kitchen",
                 "No, the kitchen.", "What is Stockholm?"):
        assert not is_stop(text, interrupting=True), text


async def test_stop_said_over_a_reply_is_obeyed_and_not_answered():
    session, sent, assistant = _session("Stop.", "unused", ["end"])
    await session.on_wake(interrupted=True, turn=7)
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == []
    assert sent == [{"type": "listening_end", "turn": 7},
                    {"type": "transcript", "text": "Stop.", "turn": 7},
                    {"type": "idle", "turn": 7}]


async def test_stop_at_any_other_time_is_a_command_and_shut_up_never_is():
    session, sent, assistant = _session("Stop.", "Paused.", ["end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == ["Stop."]

    session, sent, assistant = _session("Shut up.", "unused", ["end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == [] and sent[-1] == {"type": "idle"}


async def test_the_wake_word_over_a_command_still_being_answered_ends_that_one():
    session, sent, assistant = _session("what is stockholm", "unused", ["end", "end"])
    thinking, asked = asyncio.Event(), []

    async def ask(text, on_text=None):
        asked.append(text)
        on_text("Stockholm is the capital. ")
        thinking.set()
        await asyncio.sleep(3600)

    assistant.ask = ask
    await session.on_wake(turn=1)
    await session.on_audio(b"a")
    first = session._turn
    await asyncio.wait_for(thinking.wait(), 2)
    # The bindle need not say that it interrupted: Hobo was still at it.
    await session.on_wake(turn=2)
    await asyncio.gather(first, return_exceptions=True)
    assert first.cancelled()
    session.engine.stt.transcribe = lambda pcm: "stop"
    await session.on_audio(b"b")
    await session._turn
    assert asked == ["what is stockholm"]
    kinds = [(m["type"], m["turn"]) for m in sent if isinstance(m, dict)]
    assert kinds[-3:] == [("listening_end", 2), ("transcript", 2), ("idle", 2)]
    # Nothing was sent for the first command once the second had begun.
    assert [turn for _, turn in kinds] == sorted(turn for _, turn in kinds)


def test_what_cuts_in_on_a_reply_without_the_wake_word():
    for text in ("Stop.", "Shut up!", "Okay, stop.", "Stop, stop.", "No.", "Be quiet"):
        assert cuts_in(text) == "", text
    assert cuts_in("No, I meant Gothenburg.") == "I meant Gothenburg."
    assert cuts_in("Stop, what is the weather?") == "what is the weather?"
    assert cuts_in("Okay, never mind, turn on the lights") == "turn on the lights"
    # Talk in the room is not for the assistant.
    for text in ("I think it lies on islands.", "Stockholm", "Nobody stop me", "Notable."):
        assert cuts_in(text) is None, text


def _long_reply(heard_over_it):
    """A session part-way through a long reply, with `heard_over_it` to be transcribed
    from what the bindle sends meanwhile."""
    session, sent, assistant = _session("what is stockholm", "unused", ["end", None, "end"])
    saying, asked = asyncio.Event(), []

    async def ask(text, on_text=None):
        asked.append(text)
        on_text("Stockholm is the capital of Sweden. It lies on ")
        saying.set()
        await asyncio.sleep(3600)

    assistant.ask = ask

    async def start():
        await session.on_wake(turn=1)
        await session.on_audio(b"a")
        await asyncio.wait_for(saying.wait(), 2)
        while b"Stockholm is the capital of Sweden." not in sent:
            await asyncio.sleep(0.001)
        session.engine.stt.transcribe = lambda pcm: heard_over_it
        await session.on_audio(b"b")
        await session.on_audio(b"c")  # here the endpointer says something was said
        await asyncio.gather(*session._overheard)

    return session, sent, asked, start


@pytest.mark.parametrize("heard, keep, listen", [
    ("Stop.", False, False), ("No, I meant Goth", False, True), ("Stop.", True, True)])
async def test_stop_said_over_a_reply_without_the_wake_word_silences_it(heard, keep, listen):
    session, sent, asked, start = _long_reply(heard)
    session.engine.cfg.conversation.keep_listening = keep
    await start()
    await asyncio.gather(session._turn, return_exceptions=True)
    assert session._turn.cancelled() and asked == ["what is stockholm"]
    # After more than a "stop" it listens: over the reply only part of that was heard.
    # And with `keep_listening`, after a lone "stop" too: the next command can follow.
    assert sent[-1] == {"type": "stop", "listen": listen, "turn": 1}
    await session.on_audio(b"d")  # and nothing more is overheard
    assert session._overhear is None


@pytest.mark.parametrize("heard", ["I wonder how big it is.", "Stockholm is the capital",
                                   "The capital of Sweden."])
async def test_talk_in_the_room_and_its_own_voice_do_not_stop_a_reply(heard):
    session, sent, _, start = _long_reply(heard)
    await start()
    assert not session._turn.done() and "stop" not in [
        m["type"] for m in sent if isinstance(m, dict)]
    await session.close()


async def test_a_reply_that_says_stop_does_not_stop_itself():
    session, _, _, start = _long_reply("Stop.")
    original = session.assistant.ask

    async def ask(text, on_text=None):
        on_text("To end it, say: stop. ")
        return await original(text, on_text)

    session.assistant.ask = ask
    await start()
    assert not session._turn.done()
    await session.close()


async def test_stop_after_the_wake_word_over_a_reply_is_listened_on_after_with_keep_listening():
    session, sent, assistant = _session("Stop.", "unused", ["end", "end"])
    session.engine.cfg.conversation.keep_listening = True
    await session.on_wake(interrupted=True, turn=2)
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == [] and sent[-1] == {"type": "stop", "listen": True, "turn": 2}
    # More of the same right after is still no command, and "stop" is not for the music.
    await session.on_wake(follow_up=True, turn=3)
    await session.on_audio(b"b")
    await session._turn
    assert assistant.asked == [] and sent[-1] == {"type": "stop", "listen": True, "turn": 3}


async def test_a_command_right_after_a_stop_is_answered_without_the_stops():
    session, _, assistant = _session("Stop, stop, stop. What's Africa?", "A continent.",
                                     ["end"])
    session._after_stop = True  # the reply was just cut off by a "stop"
    await session.on_wake(follow_up=True, turn=4)
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == ["What's Africa?"]


async def test_never_mind_ends_the_listening_when_nothing_is_being_stopped():
    session, sent, assistant = _session("Never mind.", "unused", ["end"])
    session.engine.cfg.conversation.keep_listening = True
    await session.on_wake(follow_up=True, turn=3)
    await session.on_audio(b"b")
    await session._turn
    assert assistant.asked == [] and sent[-1] == {"type": "idle", "turn": 3}


async def test_stop_is_obeyed_while_the_person_is_still_saying_it():
    # Someone not obeyed at "stop" says it again and again, and never pauses.
    session, sent, assistant = _session("what is stockholm", "unused", ["end"])
    saying = asyncio.Event()

    async def ask(text, on_text=None):
        on_text("Stockholm is the capital of Sweden. It lies on ")
        saying.set()
        await asyncio.sleep(3600)

    assistant.ask = ask
    await session.on_wake(turn=1)
    await session.on_audio(b"a")
    await asyncio.wait_for(saying.wait(), 2)
    talking = NS(audio=bytearray(), started=True)
    talking.feed = lambda pcm: talking.audio.extend(pcm)  # never says it has ended
    session.engine.new_endpointer = lambda: talking
    heard = iter(["No", "Stop", "Stop, stop"])
    session.engine.stt.transcribe = lambda pcm: next(heard)
    for _ in range(40):  # two seconds of talk, in 50 ms pieces
        await session.on_audio(bytes(1600))
        await asyncio.sleep(0)
        await asyncio.gather(*session._overheard)
        if session._turn.cancelled():
            break
    # "No" so far could be the start of anything; at "stop" the reply is cut, and what
    # the person goes on to say is listened to.
    assert sent[-1] == {"type": "stop", "listen": True, "turn": 1}
    assert next(heard) == "Stop, stop"  # acted on at the first "stop" heard


class FakeVoice:
    """A Sonos room that takes the replies. `finish` returns when `heard` is set, as
    the real one does when the room has heard the reply out."""

    name = "Kitchen"

    def __init__(self, refuses=False):
        self.refuses, self.heard = refuses, asyncio.Event()
        self.written, self.events = [], []

    async def begin(self, rate):
        if self.refuses:
            raise RuntimeError("the speaker refused the clip")
        self.events.append(("begin", rate))
        return self

    def write(self, pcm):
        self.written.append(pcm)

    async def finish(self):
        self.events.append("finish")
        await self.heard.wait()

    def cut(self):
        self.events.append("cut")


async def test_a_bindle_with_a_sonos_room_has_its_replies_spoken_there():
    session, sent, _ = _session("lights off", "Done. Anything else?", ["end"])
    voice = session.voice = FakeVoice()
    await session.on_wake(turn=1)
    await session.on_audio(b"a")
    await _until(lambda: "finish" in voice.events)

    # The bindle gets no audio, and is not told the reply is over while the room
    # still hears it: it would listen to the end of it.
    assert voice.written == [b"Done.", b"Anything else?"]
    assert sent[-1] == {"type": "speak_start", "rate": 24000, "remote": True, "turn": 1}
    voice.heard.set()
    await session._turn
    assert sent[-1] == {"type": "speak_end", "listen": True, "turn": 1}
    assert not [m for m in sent if isinstance(m, bytes)] and "cut" not in voice.events


async def test_a_reply_the_sonos_room_will_not_take_is_spoken_by_the_bindle(caplog):
    session, sent, _ = _session("lights off", "Done.", ["end"])
    session.voice = FakeVoice(refuses=True)
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert sent[-3:] == [{"type": "speak_start", "rate": 24000}, b"Done.",
                         {"type": "speak_end", "listen": False}]
    assert "Kitchen cannot speak the reply" in caplog.text


@pytest.mark.parametrize("while_", ["writing", "playing"])
async def test_the_wake_word_silences_a_reply_in_the_sonos_room(while_):
    session, sent, assistant = _session("tell me a story", "Once. Upon a time.", ["end"])
    voice = session.voice = FakeVoice()

    async def halfway(text, on_text=None):
        on_text("Once. ")
        await asyncio.sleep(3600)

    if while_ == "writing":
        assistant.ask = halfway
    await session.on_wake()
    await session.on_audio(b"a")
    await _until(lambda: voice.written if while_ == "writing" else "finish" in voice.events)
    answering = session._turn
    await session.on_wake(interrupted=True)
    await asyncio.gather(answering, return_exceptions=True)
    assert answering.cancelled() and voice.events[-1] == "cut"
    assert not [m for m in sent if m.get("type") in ("speak_end", "idle")]
    await session.close()


@pytest.fixture
def unasked(monkeypatch):
    """No chime to wait through, and next to no wait for the speaker to fall quiet."""
    monkeypatch.setattr("hobo.pipeline.chime", lambda rate, sound: b"ding " if sound else b"")
    monkeypatch.setattr("hobo.pipeline.SPEAKER_SPARE_SECONDS", 0.01)


def _kinds(sent):
    """What was sent, in order, with a run of audio as one."""
    kinds = [m["type"] if isinstance(m, dict) else "audio" for m in sent]
    return [k for i, k in enumerate(kinds) if k != "audio" or kinds[i - 1:i] != ["audio"]]


async def test_what_is_said_unasked_goes_out_as_a_reply_to_no_command(unasked):
    session, sent, assistant = _session("unused", "unused", [])
    assert await session.announce("Your pasta timer is done.")
    # No `turn` on any of it, and the bindle is not to listen on afterwards.
    assert sent == [{"type": "speak_start", "rate": 24000}, b"ding Your pasta timer is done.",
                    {"type": "speak_end", "listen": False}]
    assert assistant.asked == []  # said as it is: the model has no part in it


async def test_what_is_said_unasked_waits_for_the_command_and_its_reply_to_be_over(unasked):
    session, sent, _ = _session("lights off", "Done.", [None, "end"])
    # A reply that takes the bindle a fifth of a second to play.
    session.engine.tts.synthesize = lambda text: bytes(9600)
    await session.on_wake(turn=1)
    saying = asyncio.create_task(session.announce("Time is up."))
    await asyncio.sleep(0.03)
    await session.on_audio(b"a")  # still being heard
    await asyncio.sleep(0.03)
    assert sent == []
    await session.on_audio(b"b")
    await session._turn
    ended = time.monotonic()
    assert _kinds(sent)[-1] == "speak_end" and not saying.done()
    assert await saying
    assert _kinds(sent) == ["listening_end", "transcript", "speak_start", "audio", "speak_end",
                            "speak_start", "audio", "speak_end"]
    # Not into the reply the bindle was still playing: Hobo sent it in an instant.
    assert time.monotonic() - ended >= 0.2
    marked = ["turn" in m for m in sent if isinstance(m, dict)]
    assert marked == [True, True, True, True, False, False]


async def test_what_is_said_unasked_waits_out_a_wake_word_nothing_followed(unasked):
    session, sent, _ = _session("unused", "unused", ["timeout"])
    await session.on_wake(turn=1)
    saying = asyncio.create_task(session.announce("Time is up."))
    await asyncio.sleep(0.03)
    assert sent == []
    await session.on_audio(b"a")
    assert await saying
    assert _kinds(sent) == ["idle", "speak_start", "audio", "speak_end"]


async def test_stop_said_over_what_is_said_unasked_silences_it(unasked):
    session, sent, _ = _session("Stop.", "unused", ["end"])
    session.engine.tts.synthesize = lambda text: bytes(48000)  # a second of it
    saying = asyncio.create_task(session.announce("Your pasta timer is done."))
    await _until(lambda: _kinds(sent)[-1:] == ["speak_end"])
    await session.on_audio(b"a")  # heard by the bindle while it plays
    assert await asyncio.wait_for(saying, 0.5)  # heard, and not said again
    assert sent[-1] == {"type": "stop", "listen": False}
    await asyncio.sleep(0.05)
    assert _kinds(sent).count("speak_start") == 1


async def test_what_the_wake_word_cut_off_is_said_again_after_the_command(unasked):
    session, sent, assistant = _session("lights off", "Done.", ["end"])
    spoken = iter([bytes(48000), b"Done.", bytes(480)])  # a second, the reply, and again
    session.engine.tts.synthesize = lambda text: next(spoken)
    saying = asyncio.create_task(session.announce("Time is up."))
    await _until(lambda: _kinds(sent)[-1:] == ["speak_end"])
    await session.on_wake(interrupted=True, turn=1)  # as it began: perhaps not heard
    await session.on_audio(b"a")
    await session._turn
    assert assistant.asked == ["lights off"] and not saying.done()
    assert await saying
    assert _kinds(sent)[-3:] == ["speak_start", "audio", "speak_end"]
    assert _kinds(sent).count("speak_start") == 3


async def test_what_is_no_longer_wanted_is_not_said(unasked):
    session, sent, _ = _session("unused", "unused", ["timeout"])
    wanted = [True]
    await session.on_wake()
    saying = asyncio.create_task(session.announce("Time is up.", lambda: wanted[0]))
    await asyncio.sleep(0.01)
    wanted[0] = False  # the timer is cancelled while its bindle is busy
    await session.on_audio(b"a")
    assert await saying  # settled: not to be tried again
    assert _kinds(sent) == ["idle"]


async def test_what_could_not_be_said_before_the_bindle_left_is_reported_unsaid(unasked):
    session, sent, _ = _session("unused", "unused", [])
    await session.on_wake()
    waiting = asyncio.create_task(session.announce("Time is up."))
    await asyncio.sleep(0.01)
    await session.close()
    assert await waiting is False and sent == []

    session, sent, _ = _session("unused", "unused", [])
    session.engine.tts.synthesize = lambda text: bytes(48000)
    playing = asyncio.create_task(session.announce("Time is up."))
    await _until(lambda: _kinds(sent)[-1:] == ["speak_end"])
    await session.close()
    assert await playing is False


async def test_what_is_said_unasked_is_spoken_in_the_bindles_sonos_room(unasked):
    session, sent, _ = _session("unused", "unused", [])
    voice = session.voice = FakeVoice()
    saying = asyncio.create_task(session.announce("Time is up."))
    await _until(lambda: "finish" in voice.events)
    assert voice.written == [b"ding Time is up."]
    assert sent == [{"type": "speak_start", "rate": 24000, "remote": True}]
    voice.heard.set()
    assert await saying
    assert sent[-1] == {"type": "speak_end", "listen": False} and "cut" not in voice.events


async def test_the_tools_are_told_which_bindle_is_asking():
    from hobo.tools.base import asker

    session, _, assistant = _session("set a timer", "Done.", ["end"])
    session.name, seen = "kitchen", []

    async def ask(text, on_text=None):
        seen.append(asker.get())
        on_text("Done.")
        return Turn(reply="Done.")

    assistant.ask = ask
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn
    assert seen == ["kitchen"]


async def test_the_chime_can_be_switched_off(unasked):
    session, sent, _ = _session("unused", "unused", [])
    session.engine.cfg.timers.chime = False
    assert await session.announce("Time is up.")
    assert [m for m in sent if isinstance(m, bytes)] == [b"Time is up."]
