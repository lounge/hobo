"""A whole turn through Session, with stand-ins for the models."""

import asyncio
import json
import logging
import threading
import time
from types import SimpleNamespace as NS

import pytest
from brain.config import Config
from brain.llm import Turn
from brain.pipeline import Engine, Session, is_command
from brain.tts import Sentences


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


async def test_a_satellite_leaving_mid_reply_ends_the_turn_quietly(caplog):
    session, _, assistant = _session("lights off", "One. Two. Three.", [None, "end"])
    gone = False

    def slow(text):  # so that sentences are still waiting when the satellite leaves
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
    # A satellite only reports a wake word when idle, so it gave up on that answer.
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
    # The satellite is already listening to the new command when the brain hears of it,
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
    b = Session(a.engine, a.send, "b")  # a second satellite

    await a.on_wake()
    await a.on_audio(b"x")
    await _until(lambda: running[0] == 1)  # a is in the model
    await b.on_wake()
    await b.on_audio(b"x")
    await asyncio.sleep(0.05)  # b waits for the model
    await a.close()  # a's satellite goes away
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
    # Without the `idle` the satellite would wait for a reply that never comes.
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
