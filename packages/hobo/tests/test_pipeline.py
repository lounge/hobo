"""A whole turn through Session, with stand-ins for the models, and the parts a turn
is made of: sentences, what is said aloud, and what counts as "stop" or a command."""

import asyncio
import gc
import json
import logging
import math
import threading
import time
from types import SimpleNamespace as NS
from typing import cast

import pytest
from hobo.config import Config
from hobo.heard import cuts_in, declines, is_command, is_stop, may_cut_in, may_take_an_object
from hobo.llm import Answer, ToolCall
from hobo.pipeline import SPEAK_CHUNK_MS, Engine, Phase, Session, Speaker, exclusive
from hobo.tts import Sentences, accent, spoken
from hobo_rig import FakeAssistant, until
from hobo_rig import engine as an_engine


def _session(heard, reply, results, played=False):
    """`results` is what the endpointer returns for each audio frame fed; `played`: the
    bindle says how far its speaker has come."""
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
    return Session(engine, send, played=played), sent, assistant


async def test_full_turn_speaks_each_sentence():
    session, sent, assistant = _session("lights off", "Done. Anything else?", [None, "end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session.on_audio(b"b")
    await session._turn.task

    assert assistant.asked == ["lights off"] and assistant.warmed == 1
    assert [m["type"] for m in sent if isinstance(m, dict)] == [
        "listening_end", "transcript", "speak_start", "speak_end"]
    assert [m for m in sent if isinstance(m, bytes)] == [b"Done.", b"Anything else?"]


async def test_the_telegram_chat_is_heard_and_spoken_to_by_the_bindles_models():
    session, _, _ = _session("lights off", "", [])
    engine = session.engine
    assert await engine.transcribe(b"pcm") == "lights off"
    # Sentence by sentence, each in its turn on the voice, as a bindle's reply is.
    assert await engine.synthesize("Done. Anything else?") == (b"Done.Anything else?", 24000)


async def test_a_reply_that_asks_something_is_listened_to_for_its_answer():
    session, sent, assistant = _session("Okay.", "Which room?", ["end", "end", "end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn.task
    assert assistant.asked == []  # after the wake word a lone "okay" is noise
    assert sent[-1] == {"type": "idle"}

    assistant.reply = "Which room?"
    session.engine.stt.transcribe = lambda pcm: "the lights"
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn.task
    # Said to be a question: a board shows that it listens for the answer.
    assert sent[-1] == {"type": "speak_end", "listen": True, "asked": True}

    assistant.reply = "Done."
    session.engine.stt.transcribe = lambda pcm: "Okay."
    await session.on_wake(follow_up=True)
    await session.on_audio(b"a")
    await session._turn.task
    assert assistant.asked == ["the lights", "Okay."]  # as an answer it counts
    assert sent[-1] == {"type": "speak_end", "listen": False}


async def test_a_question_is_recognised_by_how_the_reply_ends():
    for reply, asks in [("Which room?", True), ('Did you mean "musik"? ', True),
                        ("Which one? \U0001f60a", True), ("Done.", False),
                        ("Why not? It is off now.", False)]:
        session, sent, _ = _session("the lights", reply, ["end"])
        await session.on_wake()
        await session.on_audio(b"a")
        await session._turn.task
        asked = {"asked": True} if asks else {}
        assert sent[-1] == {"type": "speak_end", "listen": asks, **asked}, reply


async def test_in_rude_mode_a_question_is_recognised_by_the_reply_and_not_the_insult():
    for reply, kept, asks in [
            ("Ugh. Which room, genius? You useless fuck.", "Which room?", True),
            ("Ugh. Done, genius. Happy now?", "Done.", False)]:
        session, sent, assistant = _session("the lights", reply, ["end"])
        assistant.kept = kept
        await session.on_wake()
        await session.on_audio(b"a")
        await session._turn.task
        asked = {"asked": True} if asks else {}
        assert sent[-1] == {"type": "speak_end", "listen": asks, **asked}, reply


async def test_the_next_command_is_waited_for_less_long_than_one_after_the_wake_word():
    session, _, _ = _session("unused", "unused", [])
    made = []
    session.engine.new_endpointer = lambda: made.append(NS(no_speech_ms=4000)) or made[-1]
    session.engine.cfg.conversation.keep_listening_s = 2.5
    await session.on_wake()
    await session.on_wake(follow_up=True)  # after a reply, with `keep_listening`
    session._asked = True
    await session.on_wake(follow_up=True)  # after a question: time to think
    assert [ep.no_speech_ms for ep in made] == [4000, 2500, 4000]
    await session.close()


async def test_keep_listening_takes_the_next_command_without_the_wake_word():
    session, sent, assistant = _session("lights off", "Done.",
                                        ["end", "end", "end", "end", "timeout"])
    session.engine.cfg.conversation.keep_listening = True
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn.task
    assert sent[-1] == {"type": "speak_end", "listen": True}  # listened on, not asked

    session.engine.stt.transcribe = lambda pcm: "and the kitchen"
    await session.on_wake(follow_up=True)
    await session.on_audio(b"a")
    await session._turn.task
    assert assistant.asked == ["lights off", "and the kitchen"]

    # Nothing was asked, so "okay" is no answer: it ends the exchange. So does "yes",
    # which music and talk in the room were heard as.
    for heard in ("Okay.", "Yes."):
        session.engine.stt.transcribe = lambda pcm, heard=heard: heard
        await session.on_wake(follow_up=True)
        await session.on_audio(b"a")
        await session._turn.task
        assert assistant.asked == ["lights off", "and the kitchen"]
        assert sent[-1] == {"type": "idle"}

    # And so does saying nothing.
    await session.on_wake(follow_up=True)
    await session.on_audio(b"a")
    assert sent[-1] == {"type": "idle"}


async def test_follow_up_listening_can_be_switched_off():
    session, sent, _ = _session("the lights", "Which room?", ["end"])
    session.engine.cfg.conversation.follow_up = False
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn.task
    assert sent[-1] == {"type": "speak_end", "listen": False}


async def test_a_reply_after_a_call_that_failed_tells_the_bindle_so():
    for worked, failed in [((True,), {}), ((True, False), {"failed": True})]:
        session, sent, assistant = _session("lights off", "The kitchen did not answer.",
                                            ["end"])
        assistant.calls = [ToolCall("set_lights", {}, "", ok=ok) for ok in worked]
        await session.on_wake()
        await session.on_audio(b"a")
        await session._turn.task
        assert sent[-1] == {"type": "speak_end", "listen": False, **failed}, worked


async def test_the_light_says_whether_a_command_or_an_answer_is_listened_for():
    # A bindle's light is what a board's lights show (firmware/main/bindle.c's light_up),
    # for the dashboard's ring of each bindle.
    session, _, _ = _session("the lights", "Which room?", ["end", "end"])
    session.assistant.status = dict  # the conversation's, for the dashboard: not here
    assert session.status()["light"] == "idle"
    await session.on_wake()
    assert session.status()["light"] == "listening"
    await session.on_audio(b"a")
    await session._turn.task
    await session.on_wake(follow_up=True)
    assert session.status()["light"] == "answer"


async def test_the_light_is_amber_for_a_reply_that_says_what_was_not_done(monkeypatch):
    monkeypatch.setattr("hobo.pipeline.TROUBLE_SECONDS", 0.2)
    session, _, assistant = _session("lights off", "The kitchen did not answer.", ["end"])
    session.assistant.status = dict
    assistant.calls = [ToolCall("set_lights", {}, "", ok=False)]
    working, ask = asyncio.Event(), assistant.ask

    async def slowly(text, on_text=None, **told):
        await working.wait()
        return await ask(text, on_text, **told)

    assistant.ask = slowly
    await session.on_wake()
    await session.on_audio(b"a")
    assert session.status()["light"] == "waiting"
    working.set()
    await session._turn.task
    assert session.status()["light"] == "trouble"  # and for a while after the reply
    await asyncio.sleep(0.3)
    assert session.status()["light"] == "idle"
    # The next command is heard as any is.
    await session.on_wake()
    assert session.status()["light"] == "listening"


async def test_nothing_heard_goes_idle_without_asking():
    session, sent, assistant = _session("", "unused", ["end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn.task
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
    await session._turn.task
    assert assistant.asked == [] and sent[-1] == {"type": "idle"}


def test_sentences_split_streamed_text():
    s = Sentences()
    out = []
    for piece in ["It is 21", ".5 degrees. The lig", "hts are off! Ok"]:
        out += s.feed(piece)
    assert out == ["It is 21.5 degrees.", "The lights are off!"]
    assert s.flush() == ["Ok"] and s.flush() == []


def test_the_voice_is_spared_a_written_sigh_and_the_asterisks():
    assert spoken("*sigh* The kitchen is off, genius.") == "The kitchen is off, genius."
    assert spoken("(sighs heavily) Fine.") == "Fine." and spoken("*groan*") == ""
    assert spoken("Fine. [deep sigh] It is on.") == "Fine. It is on."
    # Around other words the asterisks go, or each would be read out as "asterisk".
    assert spoken("*Ugh.* That is **really** bright.") == "Ugh. That is really bright."
    # Talk of sighs is not one, and a sum keeps its sign.
    assert spoken("No sighs here: 3 * 4 is 12.") == "No sighs here: 3 * 4 is 12."
    assert spoken("-") == "-"  # left for the voice to refuse


@pytest.mark.parametrize("written, said_24, said_12", [
    # The model, told to say a time as written, still wrote "9:00 AM"; and the voice reads
    # the figures one by one: "nine zero zero", "twenty one zero five".
    ("The alarm rings at 9:00 AM.", "The alarm rings at nine o'clock.",
     "The alarm rings at nine AM."),
    ("It is 09:00.", "It is nine o'clock.", "It is nine o'clock."),
    ("At 21:05 tonight.", "At twenty-one oh five tonight.", "At nine oh five PM tonight."),
    ("At 6:30 pm, then bed.", "At eighteen thirty, then bed.", "At six thirty PM, then bed."),
    ("Wake up at 7am.", "Wake up at seven o'clock.", "Wake up at seven AM."),
    ("At 7 p.m., then bed.", "At nineteen o'clock, then bed.", "At seven PM, then bed."),
    ("Lunch from 12:00–13:00.", "Lunch from twelve o'clock to thirteen o'clock.",
     "Lunch from twelve PM to one PM."),
    ("It is 00:30.", "It is zero thirty.", "It is twelve thirty AM."),
    ("At 00:00, or 12 am.", "At midnight, or midnight.", "At midnight, or midnight."),
    ("At 9:00 o'clock.", "At nine o'clock.", "At nine o'clock."),
    # And what is no time of day is left as it is.
    ("It ran 1:30:00.", "It ran 1:30:00.", "It ran 1:30:00."),
    ("It is 21.5 degrees, 2:1 at half time.", "It is 21.5 degrees, 2:1 at half time.",
     "It is 21.5 degrees, 2:1 at half time."),
    ("At 25:00, or 13 pm.", "At 25:00, or 13 pm.", "At 25:00, or 13 pm."),
    ("The 8 o'clock alarm.", "The 8 o'clock alarm.", "The 8 o'clock alarm."),
])
def test_a_time_of_day_is_said_in_words_as_the_clock_has_it(written, said_24, said_12):
    assert spoken(written) == said_24
    assert spoken(written, clock=12) == said_12


def test_a_british_voice_is_given_british_sounds():
    assert accent("bf_emma") == "en-gb" and accent("bm_george") == "en-gb"
    assert accent("af_heart") == "en-us" and accent("am_michael") == "en-us"
    assert accent("ff_siwis") == "en-us"  # replies are in English


async def test_a_bindle_leaving_mid_reply_ends_the_turn_quietly(caplog):
    session, _, assistant = _session("lights off", "One. Two. Three.", [None, "end"])
    gone = False

    def slow(text):  # so that sentences are still waiting when the bindle leaves
        time.sleep(0.2)
        return text.encode()

    session.engine.tts.synthesize = slow

    async def ask(text, on_text=None, **told):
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
    await asyncio.gather(session._turn.task, return_exceptions=True)
    assert session._turn.task.cancelled() and "turn failed" not in caplog.text


async def test_a_new_wake_word_abandons_the_answer_still_in_progress():
    # A bindle only reports a wake word when idle, so it gave up on that answer.
    session, _, assistant = _session("lights off", "Done.", [None, "end"])

    async def never(text, on_text=None, **told):
        await asyncio.sleep(3600)

    assistant.ask = never
    await session.on_wake()
    await session.on_audio(b"a")
    await session.on_audio(b"b")
    await asyncio.sleep(0.01)
    stuck = session._turn.task
    await session.on_wake()
    await asyncio.gather(stuck, return_exceptions=True)
    assert stuck.cancelled() and session._endpointer is not None
    await session.close()


async def test_an_abandoned_reply_is_not_ended_with_idle():
    # The bindle is already listening to the new command when Hobo hears of it,
    # and would take an `idle` as the end of that one.
    session, sent, assistant = _session("lights off", "One. Two.", ["end"])

    async def halfway(text, on_text=None, **told):
        on_text("One. ")
        await asyncio.sleep(3600)

    assistant.ask = halfway
    await session.on_wake()
    await session.on_audio(b"a")
    await until(lambda: b"One." in sent)
    stuck = session._turn.task
    await session.on_wake()
    await asyncio.gather(stuck, return_exceptions=True)
    assert sent[-2:] == [{"type": "speak_start", "rate": 24000}, b"One."]
    await session.close()


@pytest.mark.parametrize("text, answering, command", [
    ("30", False, True), ("30%.", True, True), ("2.", True, True), ("Volume 20.", False, True),
    ("", False, False), ("...", True, False), ("Uh.", True, False), ("Thanks!", True, False),
    ("Okay.", False, False), ("Okay.", True, True),
    # Music and talk heard as "Yes." are no command; to a question it is the answer.
    ("Yes.", False, False), ("Yes.", True, True), ("Yeah!", True, True), ("Yep.", False, False),
    ("Yes, the kitchen.", False, True),
])
def test_a_spoken_number_is_a_command_but_a_filler_is_not(text, answering, command):
    assert is_command(text, answering) is command


async def test_a_number_given_as_an_answer_is_acted_on():
    # Whisper writes a spoken "thirty percent" as "30%".
    session, sent, assistant = _session("30%.", "Done.", ["end"])
    session._asked = True  # the reply before asked "How bright?"
    await session.on_wake(follow_up=True)
    await session.on_audio(b"a")
    await session._turn.task
    assert assistant.asked == ["30%."] and sent[-1]["type"] == "speak_end"


def test_what_turns_a_question_down():
    for text in ("No.", "No, thank you.", "Nope.", "No, no.", "No thanks, Hobo.",
                 "Nothing else.", "No, nothing.", "No, I'm good.", "Not now.",
                 "No, not now, thanks."):
        assert declines(text), text
    for text in ("No, the kitchen.", "Nobody.", "Not the bedroom.", "Yes.", "Thank you.", "",
                 "Not.", "Now.", "Now the kitchen."):
        assert not declines(text), text


async def test_no_to_a_question_ends_it_without_the_model():
    # "Would you like help with something else?" "No." was answered with the same
    # question, time after time.
    session, sent, assistant = _session("No, thank you.", "unused", ["end", "end"])
    session._asked = True
    await session.on_wake(follow_up=True)
    await session.on_audio(b"a")
    await session._turn.task
    assert assistant.asked == [] and assistant.turned_down == ["No, thank you."]
    assert sent[-1] == {"type": "idle"}

    # After the wake word it answers nothing Hobo asked, and is the model's to read.
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn.task
    assert assistant.asked == ["No, thank you."]
    await session.close()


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
    await until(lambda: running[0] == 1)  # a is in the model
    await b.on_wake()
    await b.on_audio(b"x")
    await asyncio.sleep(0.05)  # b waits for the model
    await a.close()  # a's bindle goes away
    await asyncio.sleep(0.05)
    assert most[0] == 1  # b has not started beside a's call that is still running
    release.set()
    await asyncio.wait_for(b._turn.task, 5)
    assert a._turn.task.cancelled() and most[0] == 1


async def test_a_model_call_given_up_on_that_fails_is_logged_once(caplog):
    lock, release = asyncio.Lock(), threading.Event()

    def broken(text):
        release.wait(5)
        raise RuntimeError("the voice broke")

    caller = asyncio.create_task(exclusive(lock, broken, "Done."))
    await asyncio.sleep(0.05)  # the thread is at work
    caller.cancel()
    await asyncio.sleep(0.01)
    release.set()
    try:
        await caller
    except asyncio.CancelledError:
        pass
    del caller
    await asyncio.sleep(0)  # for what still holds the task to let go of it
    gc.collect()
    # Python said, as it let go of the thread's task, that what broke it was never
    # retrieved: lost, but for that line.
    assert "never retrieved" not in caplog.text
    assert caplog.text.count("the voice broke") == 1


@pytest.mark.parametrize("ends", ["the bindle goes", "the model fails"])
async def test_a_reply_that_could_not_be_said_is_logged_once_however_the_turn_ends(
        caplog, ends):
    # The speaking broke while the model was still writing: nothing waited for it then.
    session, _, assistant = _session("lights off", "unused", ["end"])
    broke = asyncio.Event()

    async def ask(text, on_text=None, **told):
        on_text("One. ")
        await broke.wait()
        if ends == "the model fails":
            raise RuntimeError("model server went away")
        await asyncio.Event().wait()

    async def send(message):
        if isinstance(message, str) and json.loads(message)["type"] == "speak_start":
            broke.set()
            raise ConnectionError("the bindle cannot be reached")

    assistant.ask, session.send = ask, send
    await session.on_wake()
    await session.on_audio(b"a")
    await broke.wait()
    if ends == "the bindle goes":
        await session.close()  # as the end of its connection does
    await asyncio.gather(session._turn.task, return_exceptions=True)
    await asyncio.sleep(0)  # for what is done as the speaking ends
    # Taken from the task, and so not left in it: only once.
    assert caplog.text.count("the bindle cannot be reached") == 1


async def test_a_sentence_that_cannot_be_spoken_is_skipped():
    session, sent, _ = _session("lights off", "One. Two. Three.", ["end"])

    def synthesize(text):
        if text == "Two.":  # as Kokoro does for a few fragments, such as a lone dash
            raise ValueError("Nothing to synthesize")
        return text.encode()

    session.engine.tts.synthesize = synthesize
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn.task
    assert [m for m in sent if isinstance(m, bytes)] == [b"One.", b"Three."]
    assert sent[-1] == {"type": "speak_end", "listen": False}


async def test_a_turn_that_fails_says_so_aloud(caplog):
    # A bindle only logs the `error`: with the model server down, every command was met
    # with silence. Hobo's own voice still works then.
    session, sent, assistant = _session("lights off", "unused", ["end"])

    async def broken(text, on_text=None, **told):
        raise RuntimeError("model server went away")

    assistant.ask = broken
    with caplog.at_level(logging.ERROR):
        await session.on_wake(turn=1)
        await session.on_audio(b"a")
        await session._turn.task
    assert _kinds(sent) == ["listening_end", "transcript", "error", "speak_start", "audio",
                            "speak_end"]
    assert sent[2] == {"type": "error", "message": "Something went wrong.", "turn": 1}
    assert [m for m in sent if isinstance(m, bytes)] == [b"Something went wrong."]
    # Said not to have done what was asked, which a board's lights show.
    assert sent[-1] == {"type": "speak_end", "listen": False, "failed": True, "turn": 1}
    assert "turn failed" in caplog.text
    session.assistant.status = dict  # the conversation's, for the dashboard: not here
    assert session.status()["light"] == "trouble"  # amber, as a board's lights would be


async def test_a_turn_that_fails_and_cannot_say_so_goes_idle():
    # Without the `idle` the bindle would wait for a reply that never comes.
    session, sent, assistant = _session("lights off", "unused", ["end"])

    async def broken(text, on_text=None, **told):
        raise RuntimeError("model server went away")

    def voiceless(text):
        raise RuntimeError("no voice either")

    assistant.ask, session.engine.tts.synthesize = broken, voiceless
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn.task
    assert [m["type"] for m in sent] == ["listening_end", "transcript", "error", "idle"]


async def test_a_reply_that_breaks_off_half_way_ends_by_saying_so():
    session, sent, assistant = _session("tell me about africa", "unused", ["end"])

    async def breaks(text, on_text=None, **told):
        on_text("It is big. ")
        await until(lambda: b"It is big." in sent)
        raise RuntimeError("model server went away")

    assistant.ask = breaks
    await session.on_wake(turn=1)
    await session.on_audio(b"a")
    await session._turn.task
    # After what was said of it, as its end: not a reply of its own.
    assert _kinds(sent) == ["listening_end", "transcript", "speak_start", "audio", "error",
                            "audio", "speak_end"]
    assert [m for m in sent if isinstance(m, bytes)] == [b"It is big.", b"Something went wrong."]
    assert sent[-1] == {"type": "speak_end", "listen": False, "failed": True, "turn": 1}


async def test_keep_listening_stops_after_so_many_commands_in_a_row():
    session, sent, assistant = _session("lights off", "Done.", [])
    session.engine.new_endpointer = lambda: NS(audio=b"pcm", feed=lambda pcm: "end")
    talk = session.engine.cfg.conversation
    talk.keep_listening, talk.keep_listening_limit = True, 2

    async def command(follow_up):
        await session.on_wake(follow_up=follow_up)
        await session.on_audio(b"a")
        await session._turn.task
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
    for text in ("Shut up.", "Be quiet!", "Never mind.", "Okay, stop talking.",
                 "Just shut up please"):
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
    await session._turn.task
    assert assistant.asked == []
    assert sent == [{"type": "listening_end", "turn": 7},
                    {"type": "transcript", "text": "Stop.", "turn": 7},
                    {"type": "idle", "turn": 7}]


async def test_stop_at_any_other_time_is_a_command_and_shut_up_never_is():
    session, sent, assistant = _session("Stop.", "Paused.", ["end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn.task
    assert assistant.asked == ["Stop."]

    session, sent, assistant = _session("Shut up.", "unused", ["end"])
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn.task
    assert assistant.asked == [] and sent[-1] == {"type": "idle"}


async def test_the_wake_word_over_a_command_still_being_answered_ends_that_one():
    session, sent, assistant = _session("what is stockholm", "unused", ["end", "end"])
    thinking, asked = asyncio.Event(), []

    async def ask(text, on_text=None, **told):
        asked.append(text)
        on_text("Stockholm is the capital. ")
        thinking.set()
        await asyncio.sleep(3600)

    assistant.ask = ask
    await session.on_wake(turn=1)
    await session.on_audio(b"a")
    first = session._turn.task
    await asyncio.wait_for(thinking.wait(), 2)
    # The bindle need not say that it interrupted: Hobo was still at it.
    await session.on_wake(turn=2)
    await asyncio.gather(first, return_exceptions=True)
    assert first.cancelled()
    session.engine.stt.transcribe = lambda pcm: "stop"
    await session.on_audio(b"b")
    await session._turn.task
    assert asked == ["what is stockholm"]
    kinds = [(m["type"], m["turn"]) for m in sent if isinstance(m, dict)]
    assert kinds[-3:] == [("listening_end", 2), ("transcript", 2), ("idle", 2)]
    # Nothing was sent for the first command once the second had begun.
    assert [turn for _, turn in kinds] == sorted(turn for _, turn in kinds)


async def test_stop_the_music_said_after_the_wake_word_over_a_reply_is_asked_whole():
    session, _, assistant = _session("Stop the music.", "Okay.", ["end"])
    await session.on_wake(interrupted=True, turn=2)
    await session.on_audio(b"a")
    await session._turn.task
    assert assistant.asked == ["Stop the music."]


def _long_reply(heard_over_it):
    """A session part-way through a long reply, with `heard_over_it` to be transcribed
    from what the bindle sends meanwhile."""
    session, sent, assistant = _session("what is stockholm", "unused", ["end", None, "end"])
    saying, asked = asyncio.Event(), []

    async def ask(text, on_text=None, **told):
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
    ("Stop.", False, False), ("No, I meant Goth", False, True), ("Stop.", True, False)])
async def test_stop_said_over_a_reply_without_the_wake_word_silences_it(heard, keep, listen):
    session, sent, asked, start = _long_reply(heard)
    session.engine.cfg.conversation.keep_listening = keep
    await start()
    await asyncio.gather(session._turn.task, return_exceptions=True)
    assert session._turn.task.cancelled() and asked == ["what is stockholm"]
    # After more than a "stop" it listens: over the reply only part of that was heard.
    # After a lone "stop" it does not, even with `keep_listening`: the sounds of the
    # room were taken for the next command, and that one stopped, and so on.
    assert sent[-1] == {"type": "stop", "listen": listen, "turn": 1}
    await session.on_audio(b"d")  # and nothing more is overheard
    assert session._overhear is None


@pytest.mark.parametrize("heard", ["I wonder how big it is.", "Stockholm is the capital",
                                   "The capital of Sweden."])
async def test_talk_in_the_room_and_its_own_voice_do_not_stop_a_reply(heard):
    session, sent, _, start = _long_reply(heard)
    await start()
    assert not session._turn.task.done() and "stop" not in [
        m["type"] for m in sent if isinstance(m, dict)]
    await session.close()


async def test_a_reply_that_says_stop_does_not_stop_itself():
    session, _, _, start = _long_reply("Stop.")
    original = session.assistant.ask

    async def ask(text, on_text=None, **told):
        on_text("To end it, say: stop. ")
        return await original(text, on_text)

    session.assistant.ask = ask
    await start()
    assert not session._turn.task.done()
    await session.close()


async def test_its_own_voice_is_what_it_is_saying_now_not_all_of_the_reply():
    # The reply is sent up to 20 s ahead of the speaker. Looked for in all of it, a "No."
    # was its own whenever a "no" was still to come, and was neither held nor obeyed.
    session, sent, _, start = _long_reply("No.")
    original = session.assistant.ask
    session.engine.tts.synthesize = (lambda text: bytes(48000 * 10)
                                     if text.startswith("Here is") else text.encode())

    async def ask(text, on_text=None, **told):
        on_text("Here is the forecast for the week, day by day. There is no rain today. ")
        return await original(text, on_text)

    session.assistant.ask = ask
    await start()
    await asyncio.wait([session._turn.task], timeout=2)
    assert sent[-1] == {"type": "stop", "listen": False, "turn": 1}
    assert session._turn.task.cancelled()
    await session.close()


async def test_its_own_voice_is_told_by_words_and_not_by_letters():
    # "no" is in "now" and in "not", but a "No." over this reply was not said by it.
    session, sent, _, start = _long_reply("No.")
    original = session.assistant.ask

    async def ask(text, on_text=None, **told):
        on_text("Not now. ")
        return await original(text, on_text)

    session.assistant.ask = ask
    await start()
    await asyncio.wait_for(asyncio.gather(session._turn.task, return_exceptions=True), 2)
    assert session._turn.task.cancelled() and sent[-1]["type"] == "stop"


@pytest.mark.parametrize("heard, listen", [
    # Whisper made a "no" of the reply's "the remote": the reply was cut off, and "Arctic
    # island." asked as a command.
    ("No, Arctic island.", None),
    # The reply's words before what the person said kept that from cutting in at all.
    ("Remote Arctic island. No, the kitchen.", True),
    # And after a "stop" they are nothing to listen on for.
    ("Stop, the remote Arctic island.", False)])
async def test_its_own_words_in_what_is_heard_over_a_reply_are_not_the_persons(heard, listen):
    session, sent, _, start = _long_reply(heard)
    original = session.assistant.ask

    async def ask(text, on_text=None, **told):
        assert on_text
        on_text("It lies on the remote Arctic island of Spitsbergen. ")
        return await original(text, on_text)

    session.assistant.ask = ask
    await start()
    turn = session._turn
    assert turn and turn.task
    if listen is None:
        assert not turn.task.done() and not {"stop", "pause"} & {
            m["type"] for m in sent if isinstance(m, dict)}
        await session.close()
        return
    await asyncio.wait_for(asyncio.gather(turn.task, return_exceptions=True), 2)
    assert sent[-1] == {"type": "stop", "listen": listen, "turn": 1}


async def test_stop_after_the_wake_word_over_a_reply_ends_the_listening():
    session, sent, assistant = _session("Stop.", "unused", ["end"])
    session.engine.cfg.conversation.keep_listening = True
    await session.on_wake(interrupted=True, turn=2)
    await session.on_audio(b"a")
    await session._turn.task
    # No command, "stop" is not for the music, and nothing is listened for after it.
    assert assistant.asked == [] and sent[-1] == {"type": "idle", "turn": 2}
    assert not session._after_stop


async def test_a_command_right_after_a_stop_is_answered_without_the_stops():
    session, _, assistant = _session("Stop, stop, stop. What's Africa?", "A continent.",
                                     ["end"])
    session._after_stop = True  # the reply was just cut off by a "stop"
    await session.on_wake(follow_up=True, turn=4)
    await session.on_audio(b"a")
    await session._turn.task
    assert assistant.asked == ["What's Africa?"]


async def test_never_mind_ends_the_listening_when_nothing_is_being_stopped():
    session, sent, assistant = _session("Never mind.", "unused", ["end"])
    session.engine.cfg.conversation.keep_listening = True
    await session.on_wake(follow_up=True, turn=3)
    await session.on_audio(b"b")
    await session._turn.task
    assert assistant.asked == [] and sent[-1] == {"type": "idle", "turn": 3}


async def test_stop_is_obeyed_while_the_person_is_still_saying_it():
    # Someone not obeyed at "stop" says it again and again, and never pauses.
    session, sent, assistant = _session("what is stockholm", "unused", ["end"])
    saying = asyncio.Event()

    async def ask(text, on_text=None, **told):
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
        if session._turn.task.cancelled():
            break
    # "No" so far could be the start of anything; at "stop" the reply is cut, and
    # nothing more is listened for: they want quiet.
    assert sent[-1] == {"type": "stop", "listen": False, "turn": 1}
    assert next(heard) == "Stop, stop"  # acted on at the first "stop" heard


@pytest.fixture
def unasked(monkeypatch):
    """No chime or ring to wait through, and next to no wait for the speaker to fall quiet."""
    monkeypatch.setattr("hobo.pipeline.chime", lambda rate, sound: b"ding " if sound else b"")
    monkeypatch.setattr("hobo.pipeline.ring",
                        lambda rate, sound, times: b"ring " * times if sound else b"")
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


async def test_what_is_said_unasked_of_what_was_not_done_tells_the_bindle_so(unasked):
    session, sent, _ = _session("unused", "unused", [])
    assert await session.announce("I could not turn off the lights.", failed=True)
    assert sent[-1] == {"type": "speak_end", "listen": False, "failed": True}
    session.assistant.status = dict
    assert session.status()["light"] == "trouble"


async def test_what_is_said_unasked_waits_for_the_command_and_its_reply_to_be_over(unasked):
    session, sent, _ = _session("lights off", "Done.", [None, "end"])
    # A reply that takes the bindle a fifth of a second to play.
    session.engine.tts.synthesize = lambda text: bytes(9600)
    when, send = [], session.send

    async def noted(message):
        when.append(time.monotonic())
        await send(message)

    session.send = noted
    await session.on_wake(turn=1)
    saying = asyncio.create_task(session.announce("Time is up."))
    await asyncio.sleep(0.03)
    await session.on_audio(b"a")  # still being heard
    await asyncio.sleep(0.03)
    assert sent == []
    await session.on_audio(b"b")
    await session._turn.task
    ended = time.monotonic()
    assert _kinds(sent)[-1] == "speak_end" and not saying.done()
    assert await saying
    assert _kinds(sent) == ["listening_end", "transcript", "speak_start", "audio", "speak_end",
                            "speak_start", "audio", "speak_end"]
    # Not into the reply the bindle was still playing: Hobo sent it in an instant. Timed
    # by when it began, as its own end comes after its own length whenever it began.
    began = next(t for t, m in zip(when, sent, strict=True)
                 if isinstance(m, dict) and m["type"] == "speak_start" and "turn" not in m)
    assert began - ended >= 0.18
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
    await until(lambda: _kinds(sent)[-1:] == ["speak_end"])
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
    await until(lambda: _kinds(sent)[-1:] == ["speak_end"])
    await session.on_wake(interrupted=True, turn=1)  # as it began: perhaps not heard
    await session.on_audio(b"a")
    await session._turn.task
    assert assistant.asked == ["lights off"] and not saying.done()
    assert await saying
    assert _kinds(sent)[-3:] == ["speak_start", "audio", "speak_end"]
    assert _kinds(sent).count("speak_start") == 3


async def test_what_the_wake_word_cut_off_before_it_was_played_is_said_again_in_full(unasked):
    # Cut off while it was still being made, it had not been heard at all: "hey hobo,
    # stop" then ended a timer nobody had heard, and one said again lost its ring.
    session, sent, _ = _session("Stop.", "unused", ["end"])
    session.engine.cfg.timers.ring_times = 10
    making, made = threading.Event(), threading.Event()

    def synthesize(text):
        if not making.is_set():
            making.set()
            made.wait(2)
        return text.encode()

    session.engine.tts.synthesize = synthesize
    saying = asyncio.create_task(session.announce("Time is up.", sound="ring"))
    await asyncio.to_thread(making.wait, 2)
    await session.on_wake(turn=1)  # the bindle was idle: nothing of it had come
    made.set()
    await session.on_audio(b"a")
    await session._turn.task
    assert await asyncio.wait_for(saying, 2)
    # The "stop" was a command like any other, said to a bindle that was quiet.
    audio = [m for m in sent if isinstance(m, bytes)]
    assert audio[-1] == b"ring " * 10 + b"Time is up." and len(audio) == 2
    assert _kinds(sent)[-3:] == ["speak_start", "audio", "speak_end"]


async def test_what_is_said_unasked_waits_for_the_bindle_to_listen_on(unasked):
    # Spoken to in the moment before its `wake` came, the bindle was listening, and took
    # none of it in.
    session, sent, _ = _session("turn off the lights", "Which room?", ["end"])
    await session.on_wake(turn=1)
    await session.on_audio(b"a")
    await session._turn.task
    assert sent[-1]["type"] == "speak_end" and sent[-1]["listen"]
    saying = asyncio.create_task(session.announce("Time is up."))
    await asyncio.sleep(0.1)
    assert _kinds(sent).count("speak_start") == 1  # the reply's alone
    session.engine.new_endpointer = lambda: NS(audio=b"", feed=lambda pcm: "timeout")
    await session.on_wake(follow_up=True, turn=2)
    await session.on_audio(b"b")  # nothing was said
    assert await asyncio.wait_for(saying, 2)
    assert _kinds(sent)[-4:] == ["idle", "speak_start", "audio", "speak_end"]


async def test_what_is_said_unasked_as_the_bindle_listens_on_is_not_taken_for_heard(
        unasked, monkeypatch):
    # Its `wake` came late, and what was said unasked had begun: the bindle, listening,
    # took none of it in. A "No." to the reply's question was then taken for the timer
    # heard and stopped, and the question was left open.
    monkeypatch.setattr("hobo.pipeline.LISTEN_ON_SECONDS", 0.01)
    session, sent, assistant = _session("turn off the lights", "Shall I turn them off?",
                                        ["end", "end"])
    session.engine.cfg.timers.ring_times = 10
    session.engine.tts.synthesize = lambda text: bytes(48000) if text == "Time is up." else (
        text.encode())
    await session.on_wake(turn=1)
    await session.on_audio(b"a")
    await session._turn.task
    saying = asyncio.create_task(session.announce("Time is up.", sound="ring"))
    await until(lambda: _kinds(sent)[-1:] == ["speak_end"] and "turn" not in sent[-1])
    session.engine.stt.transcribe = lambda pcm: "No."
    session.engine.tts.synthesize = lambda text: text.encode()
    await session.on_wake(follow_up=True, turn=2)
    await session.on_audio(b"b")
    await session._turn.task
    assert assistant.turned_down == ["No."]  # the answer to the question
    assert await asyncio.wait_for(saying, 2)
    # Said again, ring and all.
    assert [m for m in sent if isinstance(m, bytes)][-1] == b"ring " * 10 + b"Time is up."


@pytest.mark.parametrize("ring, times, before", [
    (True, 10, b"ring " * 10),
    (True, 2, b"ring " * 2),
    (False, 10, b"ding "),  # the chime in its place
])
async def test_a_timer_or_an_alarm_rings_before_it_is_said(unasked, ring, times, before):
    session, sent, _ = _session("unused", "unused", [])
    session.engine.cfg.timers.ring, session.engine.cfg.timers.ring_times = ring, times
    assert await session.announce("Time is up.", sound="ring")
    assert b"".join(m for m in sent if isinstance(m, bytes)) == before + b"Time is up."


@pytest.mark.parametrize("sound", ["alarm", "ring"])
async def test_an_alarm_and_a_timer_ring_for_as_long_as_they_are_set_to(unasked, sound):
    # A timer too: ten rings are over before someone in another room comes.
    session, sent, _ = _session("unused", "unused", [])
    # A ring of the stand-in is b"ring ", five bytes: a tenth of a millisecond.
    session.engine.cfg.timers.alarm_minutes = 3.5 * 5 / 2 / 24000 / 60
    assert await session.announce("Time is up.", sound=sound)
    assert b"".join(m for m in sent if isinstance(m, bytes)) == b"ring " * 4 + b"Time is up."


async def test_what_is_said_unasked_is_sent_no_further_ahead_than_it_needs(unasked, monkeypatch):
    monkeypatch.setattr("hobo.pipeline.AHEAD_SECONDS", 0.2)
    session, sent, _ = _session("unused", "unused", [])
    session.engine.tts.synthesize = lambda text: bytes(24000)  # half a second
    ahead, send = [], session.send

    async def noted(message):
        if isinstance(message, bytes):
            ahead.append(session.speaker.quiet_at - time.monotonic())
        await send(message)

    session.send = noted
    assert await session.announce("Time is up.")
    # A step of 0.1 s may go out when less than 0.2 s are left to play.
    assert sum(len(m) for m in sent if isinstance(m, bytes)) == len(b"ding ") + 24000
    assert max(ahead) <= 0.2 + SPEAK_CHUNK_MS / 1000 + 0.02 and min(ahead) > 0


async def test_a_long_reply_is_sent_no_further_ahead_than_it_needs(monkeypatch):
    # "Tell me about Africa": made in seconds, said over minutes, and a board holds less.
    monkeypatch.setattr("hobo.pipeline.REPLY_AHEAD_SECONDS", 0.3)
    session, sent, _ = _session("tell me about africa", "It is big. It is old. It is hot.",
                                ["end"])
    session.engine.tts.synthesize = lambda text: bytes(9600)  # 0.2 s a sentence
    ahead, send = [], session.send

    async def noted(message):
        if isinstance(message, bytes):
            ahead.append(session.speaker.quiet_at - time.monotonic())
        await send(message)

    session.send = noted
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn.task
    assert sum(len(m) for m in sent if isinstance(m, bytes)) == 3 * 9600  # all of it
    assert max(ahead) <= 0.3 + SPEAK_CHUNK_MS / 1000 + 0.02 and min(ahead) > 0
    assert sent[-1] == {"type": "speak_end", "listen": False}
    # Its time on the dashboard is what it took to make, not to say.
    assert session.engine.turns[-1]["total_ms"] < 150


async def test_what_rang_and_the_wake_word_cut_off_is_said_again_after_the_chime(unasked):
    session, sent, assistant = _session("lights off", "Done.", ["end"])
    session.engine.cfg.timers.ring_times = 10
    spoken = iter([bytes(48000), b"Done.", b"Time is up."])
    session.engine.tts.synthesize = lambda text: next(spoken)
    saying = asyncio.create_task(session.announce("Time is up.", sound="ring"))
    await until(lambda: _kinds(sent)[-1:] == ["speak_end"])
    await session.on_wake(interrupted=True, turn=1)
    await session.on_audio(b"a")
    await session._turn.task
    assert await saying and assistant.asked == ["lights off"]
    # The ring was heard, or the wake word would not have been said over it.
    audio = [m for m in sent if isinstance(m, bytes)]
    assert audio[0].startswith(b"ring ") and audio[-1] == b"ding Time is up."


async def test_the_wake_word_and_stop_over_what_rang_end_it(unasked):
    session, sent, assistant = _session("Stop.", "unused", ["end"])
    session.engine.cfg.timers.ring_times = 10
    session.engine.tts.synthesize = lambda text: bytes(48000)
    saying = asyncio.create_task(session.announce("Time is up.", sound="ring"))
    await until(lambda: _kinds(sent)[-1:] == ["speak_end"])
    await session.on_wake(interrupted=True, turn=1)  # "hey hobo, stop"
    await session.on_audio(b"a")
    await session._turn.task
    assert await asyncio.wait_for(saying, 0.5)  # heard, and not said again
    await asyncio.sleep(0.05)
    assert _kinds(sent).count("speak_start") == 1 and assistant.asked == []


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


@pytest.mark.parametrize("sound, played", [
    ("alarm", False),  # as it rings: sixty rings of a second
    ("chime", False),  # all sent, as the bindle plays it out, as reckoned
    ("chime", True),  # as told by a bindle that says how far it has come
])
async def test_what_is_no_longer_wanted_as_it_is_said_falls_quiet_at_once(
        unasked, monkeypatch, sound, played):
    # An alarm cancelled as it rang, from another bindle, rang on for `alarm_minutes`.
    monkeypatch.setattr("hobo.pipeline.ring", lambda rate, sound, times: bytes(rate * 2))
    session, sent, _ = _session("unused", "unused", ["timeout"], played=played)
    session.engine.cfg.timers.alarm_minutes = 1.0
    session.engine.tts.synthesize = lambda text: bytes(48000 * 2)  # two seconds of it
    await session.on_wake(turn=3)  # nothing said: the bindle's last turn
    await session.on_audio(b"a")
    wanted = [True]
    saying = asyncio.create_task(session.announce("This is your alarm.", lambda: wanted[0],
                                                  sound=sound))
    await until(lambda: _kinds(sent)[-1] == ("audio" if sound == "alarm" else "speak_end"))
    await asyncio.sleep(0.1)
    wanted[0] = False
    cancelled = time.monotonic()
    assert await asyncio.wait_for(saying, 2)  # settled: not to be said again
    assert time.monotonic() - cancelled < 1.2  # not the 1.9 s left to play out
    # Quiet at once, as at "stop", with the turn of the bindle's last `wake`.
    assert sent[-1] == {"type": "stop", "listen": False, "turn": 3}
    assert sum(len(m) for m in sent if isinstance(m, bytes)) / 48000 < 5  # of the seconds
    assert ("speak_end" in _kinds(sent)) is (sound == "chime")
    assert session.phase is Phase.IDLE and not session.speaker.speaking()


async def test_what_could_not_be_said_as_the_bindle_went_is_not_left_unlooked_at(
        unasked, caplog):
    session, _, _ = _session("unused", "unused", [])

    async def gone(message):
        await session.close()  # as the connection's end does
        raise ConnectionError("the bindle went away")

    session.send = gone
    assert await session.announce("Time is up.") is False
    # Taken from the task, and so not left in it: only once.
    assert caplog.text.count("the bindle went away") == 1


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
    await until(lambda: _kinds(sent)[-1:] == ["speak_end"])
    await session.close()
    assert await playing is False


async def test_the_tools_are_told_which_bindle_is_asking():
    session, _, assistant = _session("set a timer", "Done.", ["end"])
    session.name, seen = "kitchen", []

    async def ask(text, on_text=None, *, asker="", shown=b""):
        seen.append(asker)  # which the tools are told, for the turn (`base.asker`)
        on_text("Done.")
        return Answer(reply="Done.")

    assistant.ask = ask
    await session.on_wake()
    await session.on_audio(b"a")
    await session._turn.task
    assert seen == ["kitchen"]


async def test_the_chime_can_be_switched_off(unasked):
    session, sent, _ = _session("unused", "unused", [])
    session.engine.cfg.timers.chime = False
    assert await session.announce("Time is up.")
    assert [m for m in sent if isinstance(m, bytes)] == [b"Time is up."]


def _talked_over(heard_over_it, reply_seconds=0.0, so_far=None):
    """A session whose reply is being played when someone begins to talk, with
    `pause_on_speech` on. Returns it, what it sent, what the assistant was asked, and
    two steps: the talk beginning, of which `so_far` is made out while it goes on (its
    first word, unless given), and its end, transcribed as `heard_over_it`."""
    session, sent, assistant = _session("what is stockholm", "unused",
                                        ["end", None, None, None, "end"])
    so_far = heard_over_it.split()[0] if so_far is None else so_far
    session.engine.cfg.conversation.pause_on_speech = True
    session.engine.tts.synthesize = lambda text: bytes(int(48000 * reply_seconds)) or b"pcm"
    asked = []

    async def ask(text, on_text=None, **told):
        asked.append(text)
        on_text("Stockholm is the capital of Sweden. ")
        return Answer(reply="Stockholm is the capital of Sweden.")

    assistant.ask = ask
    endpointer = session.engine.new_endpointer()

    async def begin():
        await session.on_wake(turn=1)
        await session.on_audio(b"a")
        await session._turn.task
        endpointer.started = True  # the detector hears a voice in what comes next
        session.engine.stt.transcribe = lambda pcm: so_far
        await session.on_audio(b"b")
        for _ in range(2):  # and twice looks at what has been said so far
            endpointer.audio += bytes(16000)
            await session.on_audio(b"more")
            await asyncio.gather(*session._overheard)

    async def end():
        session.engine.stt.transcribe = lambda pcm: heard_over_it
        await session.on_audio(b"c")
        await asyncio.gather(*session._overheard)

    return session, sent, asked, begin, end


def _dicts(sent):
    return [m for m in sent if isinstance(m, dict)]


def test_what_may_turn_out_to_interrupt():
    for text in ("No", "No, turn", "Okay, wait", "Not", "Hobo", "Okay, Hobo, turn", "Hobo."):
        assert may_cut_in(text), text
    for text in ("", "Nobody", "I wonder", "Stop", "Baby, no", "Oh", "The hobo", "Hobos"):
        assert not may_cut_in(text), text


def test_the_assistants_name_said_first_makes_what_follows_a_command():
    assert cuts_in("Hobo, turn on the kitchen lights.") == "turn on the kitchen lights."
    assert cuts_in("Okay Hobo, what's Africa?") == "what's Africa?"
    assert cuts_in("Hobo, no, the Kitchen") == "the Kitchen"
    assert cuts_in("Hobo, stop.") == "" and cuts_in("Hobo.") == ""
    # While it is being said, what is wanted is still to come; "stop" is not waited for.
    assert cuts_in("Hobo, turn", unfinished=True) is None
    assert cuts_in("Hobo, stop", unfinished=True) == ""
    assert cuts_in("He is a hobo, they say.") is None


async def test_a_reply_is_held_at_a_no_and_played_on_if_it_was_not_for_the_assistant():
    _, sent, asked, begin, end = _talked_over("Nobody knows how big it is.", so_far="No")
    await begin()
    # Told once, though what was said so far was looked at twice.
    assert [m for m in _dicts(sent) if m["type"] == "pause"] == [{"type": "pause", "turn": 1}]
    await end()
    assert _dicts(sent)[-2:] == [{"type": "pause", "turn": 1}, {"type": "resume", "turn": 1}]
    assert asked == ["what is stockholm"]


@pytest.mark.parametrize("heard", ["No way!", "No problem."])
async def test_a_reply_held_for_what_was_said_to_someone_else_is_played_on(heard):
    # Cut at the "no", the rest of it was the next command: "way!", "problem.".
    _, sent, asked, begin, end = _talked_over(heard)
    await begin()
    await end()
    assert _dicts(sent)[-2:] == [{"type": "pause", "turn": 1}, {"type": "resume", "turn": 1}]
    assert asked == ["what is stockholm"]


async def test_whoever_a_reply_is_held_for_is_given_longer_to_finish():
    session, _, _, begin, end = _talked_over("No, wait, the kitchen lights.", so_far="No")
    endpointer = session.engine.new_endpointer()
    endpointer.end_silence_ms = 400
    await begin()
    # A pause after "no, wait" is not the end of what they have to say.
    assert session.speaker.held and endpointer.end_silence_ms == 800
    await end()


@pytest.mark.parametrize("heard", ["I wonder how big it is.", "Baby, no, don't go.", ""])
async def test_talk_and_music_in_the_room_do_not_hold_a_reply(heard):
    session, sent, asked, begin, end = _talked_over(heard, so_far=" ".join(heard.split()[:2]))
    endpointer = session.engine.new_endpointer()
    endpointer.end_silence_ms = 400
    await begin()
    assert endpointer.end_silence_ms == 400  # nobody to hear out
    await end()
    assert not {"pause", "resume", "stop"} & {m["type"] for m in _dicts(sent)}
    assert asked == ["what is stockholm"]


async def test_a_reply_is_not_held_unless_asked_for():
    session, sent, _, begin, end = _talked_over("Nobody knows how big it is.", so_far="No")
    session.engine.cfg.conversation.pause_on_speech = False
    await begin()
    await end()
    assert not {"pause", "resume"} & {m["type"] for m in _dicts(sent)}


async def test_a_held_reply_is_stopped_when_what_was_said_is_stop():
    session, sent, asked, begin, end = _talked_over("Wait, stop.")
    await begin()
    await end()
    assert _dicts(sent)[-2:] == [{"type": "pause", "turn": 1},
                                 {"type": "stop", "listen": False, "turn": 1}]
    assert asked == ["what is stockholm"] and not session.speaker.held


async def test_a_command_said_over_a_held_reply_is_answered_without_being_said_again():
    session, sent, asked, begin, end = _talked_over("No, turn on the kitchen lights.")
    await begin()
    await end()
    # The bindle is told to be quiet and to listen, as after any "no, ...".
    assert sent[-1] == {"type": "stop", "listen": True, "turn": 1}
    session.engine.stt.transcribe = lambda pcm: pytest.fail("it was heard already")
    await session.on_wake(follow_up=True, turn=2)
    await session._turn.task
    assert asked == ["what is stockholm", "turn on the kitchen lights."]
    assert [m["type"] for m in _dicts(sent)][-4:] == [
        "listening_end", "transcript", "speak_start", "speak_end"]
    assert _dicts(sent)[-3] == {"type": "transcript", "text": "turn on the kitchen lights.",
                                "turn": 2}


async def test_a_command_heard_over_a_reply_is_dropped_if_the_wake_word_comes_first():
    session, sent, asked, begin, end = _talked_over("No, turn on the kitchen lights.")
    await begin()
    await end()
    endpointer = session.engine.new_endpointer()
    endpointer.feed = lambda pcm: "timeout"
    await session.on_wake(turn=2)  # the wake word: what follows it is the command
    await session.on_audio(b"a")
    assert asked == ["what is stockholm"] and sent[-1] == {"type": "idle", "turn": 2}


async def test_a_reply_that_could_not_be_listened_over_is_played_on(caplog):
    session, sent, _, begin, _ = _talked_over("unused", so_far="No")
    await begin()

    def broken(pcm):
        raise RuntimeError("no model")

    session.engine.stt.transcribe = broken
    await session.on_audio(b"c")  # they have finished
    await asyncio.gather(*session._overheard)
    assert sent[-1] == {"type": "resume", "turn": 1} and "could not listen" in caplog.text


async def test_a_correction_with_a_time_said_over_a_held_reply_is_answered():
    session, sent, _, begin, end = _talked_over("No, make it 7:30.")
    await begin()
    await end()
    assert sent[-1] == {"type": "stop", "listen": True, "turn": 1}
    assert session._carry == "make it 7:30." and not session.speaker.held


async def test_a_correction_with_a_time_after_the_wake_word_is_answered():
    session, sent, assistant = _session("No, make it 7:30.", "Done.", ["end"])
    await session.on_wake(interrupted=True, turn=2)
    await session.on_audio(b"a")
    await session._turn.task
    assert assistant.asked == ["make it 7:30."] and sent[-1]["type"] == "speak_end"


async def test_a_reply_held_for_what_could_not_be_made_out_is_played_on(monkeypatch, caplog):
    session, sent, _, begin, end = _talked_over("No, the kitchen.")
    await begin()
    assert session.speaker.held

    def broken(text, unfinished=False):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr("hobo.pipeline.cuts_in", broken)
    await end()
    # Nothing else would let go of it: the bindle sends audio for as long as it holds it.
    assert sent[-1] == {"type": "resume", "turn": 1} and not session.speaker.held
    assert "could not make out" in caplog.text


async def test_a_stop_so_far_holds_the_reply_until_it_is_said_what_is_to_stop():
    assert may_take_an_object("Okay, stop") and may_take_an_object("Cancel")
    assert not may_take_an_object("Stop, stop") and not may_take_an_object("Stop it")
    session, sent, asked, begin, end = _talked_over("Stop the music.", so_far="Stop")
    await begin()
    # As quiet as if it were stopped, but "stop" may go on "the music".
    assert _dicts(sent)[-1] == {"type": "pause", "turn": 1} and session.speaker.held
    await end()
    assert sent[-1] == {"type": "stop", "listen": True, "turn": 1}
    await session.on_wake(follow_up=True, turn=2)
    await session._turn.task
    assert asked == ["what is stockholm", "Stop the music."]


async def test_a_stop_heard_with_half_its_object_so_far_holds_the_reply_too():
    session, sent, asked, begin, end = _talked_over("Stop the music.", so_far="Stop the")
    await begin()
    assert _dicts(sent)[-1] == {"type": "pause", "turn": 1} and session.speaker.held
    await end()
    assert sent[-1] == {"type": "stop", "listen": True, "turn": 1}
    await session.on_wake(follow_up=True, turn=2)
    await session._turn.task
    assert asked == ["what is stockholm", "Stop the music."]


async def test_a_stop_and_nothing_more_over_a_held_reply_stops_it():
    session, sent, _, begin, end = _talked_over("Stop.", so_far="Stop")
    await begin()
    await end()
    assert _dicts(sent)[-2:] == [{"type": "pause", "turn": 1},
                                 {"type": "stop", "listen": False, "turn": 1}]
    assert session._carry is None and not session.speaker.held


async def test_without_holding_a_stop_so_far_stops_the_reply_at_once():
    # With nothing to hold it by, "stop" is obeyed as it is heard, as before; a "stop the
    # music" is then that "stop", and the music is asked for again with the wake word.
    session, sent, _, begin, _ = _talked_over("Stop the music.", so_far="Stop")
    session.engine.cfg.conversation.pause_on_speech = False
    await begin()
    assert sent[-1] == {"type": "stop", "listen": False, "turn": 1}
    assert "pause" not in [m["type"] for m in _dicts(sent)]


async def test_nothing_is_said_unasked_into_a_held_reply(unasked):
    # A reply of which the bindle has most of a second left when it is told to hold it.
    session, sent, _, begin, end = _talked_over("Nobody knows.", reply_seconds=0.4,
                                                so_far="No")
    await begin()
    saying = asyncio.create_task(session.announce("Time is up."))
    await asyncio.sleep(0.6)  # longer than the reply would have taken
    assert _dicts(sent)[-1] == {"type": "pause", "turn": 1} and not saying.done()
    await end()
    resumed = time.monotonic()
    assert await saying
    assert [m["type"] for m in _dicts(sent)][-3:] == ["resume", "speak_start", "speak_end"]
    assert time.monotonic() - resumed >= 0.3  # after what was left of the reply


async def test_a_turn_that_fails_while_its_reply_is_held_lets_the_hold_go(unasked):
    session, sent, asked, _, _ = _talked_over("unused", so_far="No")
    failing, held = asyncio.Event(), asyncio.Event()

    async def ask(text, on_text=None, **told):
        asked.append(text)
        held.set()
        await failing.wait()
        raise RuntimeError("the model server went away")

    session.assistant.ask = ask
    endpointer = session.engine.new_endpointer()
    endpointer.feed = lambda pcm: "end" if not session._overhearing else None
    await session.on_wake(turn=1)
    await session.on_audio(b"a")
    await held.wait()
    # Someone says "no ..." while Hobo is still working: the reply is held from its start.
    endpointer.started = True
    session.engine.stt.transcribe = lambda pcm: "No"
    for _ in range(3):
        endpointer.audio += bytes(16000)
        await session.on_audio(b"more")
        await asyncio.gather(*session._overheard)
    assert session.speaker.held
    failing.set()
    await asyncio.gather(session._turn.task, return_exceptions=True)
    # Let go of with a `resume`, so that the bindle plays that it broke off: only an `idle`
    # ends a hold there without a word.
    assert [m["type"] for m in _dicts(sent)][-5:] == [
        "pause", "error", "resume", "speak_start", "speak_end"]
    # The turn is over, and the hold with it: what is said unasked is not kept waiting.
    assert not session.speaker.held
    assert await asyncio.wait_for(session.announce("Time is up."), 2)


async def test_a_hold_the_bindle_is_not_keeping_does_not_keep_hobo_waiting(
        unasked, monkeypatch):
    monkeypatch.setattr("hobo.pipeline.HOLD_LOST_SECONDS", 0.1)
    # The `pause` reached the bindle after it had played the reply out and gone quiet.
    session, sent, _, begin, _ = _talked_over("unused", so_far="No")
    await begin()
    assert session.speaker.held and _dicts(sent)[-1] == {"type": "pause", "turn": 1}
    saying = asyncio.create_task(session.announce("Time is up."))
    assert await asyncio.wait_for(saying, 2)  # and no more audio came
    assert not session.speaker.held and _dicts(sent)[-1]["type"] == "speak_end"


async def test_a_command_after_the_assistants_name_over_a_reply_is_done():
    session, sent, asked, begin, end = _talked_over("Hobo, turn on the kitchen lights.")
    await begin()
    assert sent[-1] == {"type": "pause", "turn": 1}  # at its name
    await end()
    assert sent[-1] == {"type": "stop", "listen": True, "turn": 1}
    await session.on_wake(follow_up=True, turn=2)
    await session._turn.task
    assert asked == ["what is stockholm", "turn on the kitchen lights."]


async def test_a_hold_the_bindle_is_not_keeping_is_let_go_of_with_nothing_waiting(
        unasked, monkeypatch):
    # The `pause` reached the bindle after it had played the reply out and gone quiet, and
    # nothing is to be said unasked: Hobo is to be idle again all the same, or the bindle
    # shows as speaking for ever and the models are never reloaded (`Engine.idle`).
    monkeypatch.setattr("hobo.pipeline.HOLD_LOST_SECONDS", 0.1)
    session, _, _, begin, _ = _talked_over("unused", so_far="No")
    session.engine.sessions["kitchen"] = session
    session.assistant.status = dict  # for the dashboard, which is not here
    await begin()
    assert session.status()["doing"] == "held" and not session.engine.idle()
    assert session.status()["light"] == "held"
    await asyncio.sleep(0.3)  # and no more audio came
    assert session.status()["doing"] == "idle" and session.engine.idle()
    assert session.speaker.quiet_at < math.inf


async def test_hobo_is_not_idle_while_the_telegram_chat_is_answered():
    # Or `Keeper` could reload the model under a command from the phone.
    session, _, _ = _session("unused", "unused", [])
    session.engine.sessions["kitchen"] = session
    session.assistant.status = dict  # for the dashboard, which is not here
    answering = [False]
    session.engine.chat = NS(busy=lambda: answering[0])
    assert session.engine.idle()
    answering[0] = True
    assert not session.engine.idle()


async def test_something_said_unasked_that_is_held_and_not_kept_held_ends(
        unasked, monkeypatch):
    # Held at a "no" said as it ended: the bindle had played it out, let the `pause` pass,
    # and sends no more audio. It ended, and the next waited behind it, for ever.
    monkeypatch.setattr("hobo.pipeline.HOLD_LOST_SECONDS", 0.1)
    session, sent, _ = _session("unused", "unused", [])
    session.engine.cfg.conversation.pause_on_speech = True
    session.engine.tts.synthesize = lambda text: bytes(4800)  # 0.1 s
    endpointer = session.engine.new_endpointer()
    endpointer.feed = lambda pcm: None
    saying = asyncio.create_task(session.announce("Your timer is done."))
    while not any(m == {"type": "speak_start", "rate": 24000} for m in _dicts(sent)):
        await asyncio.sleep(0.01)
    endpointer.started = True
    session.engine.stt.transcribe = lambda pcm: "No"
    for _ in range(3):
        endpointer.audio += bytes(16000)
        await session.on_audio(b"no")
        await asyncio.gather(*session._overheard)
    assert _dicts(sent)[-1] == {"type": "pause"}
    assert await asyncio.wait_for(saying, 2)
    assert await asyncio.wait_for(session.announce("Another timer."), 2)


async def test_a_bindle_that_connects_anew_goes_on_with_its_conversation():
    session, _, _ = _session("unused", "unused", [])
    engine = session.engine
    made = []
    engine.new_assistant = lambda: made.append(FakeAssistant("")) or made[-1]
    first = Session(engine, session.send, name="kitchen", room="Kitchen")
    again = Session(engine, session.send, name="kitchen", room="Kitchen")  # its Wi-Fi dropped
    other = Session(engine, session.send, name="bedroom")
    assert first.assistant is again.assistant and other.assistant is not first.assistant
    assert len(made) == 2 and first.assistant.room == "Kitchen" and other.assistant.room == ""


# A bindle that says how far its speaker has come (`played` in its hello, see protocol).


def test_how_far_ahead_of_the_speaker_hobo_is_is_what_the_bindle_says():
    speaker = Speaker(told=True)
    speaker.begin(1)
    speaker.will_say("Stop the music.", 2.0)
    speaker.sending(2.0)
    speaker.will_say("Then play jazz.", 2.0)
    speaker.sending(23.0)  # a long reply, sent as fast as it was made
    assert speaker.ahead() == pytest.approx(25.0, abs=0.01)
    # Its speaker started late, and has 3 s still to play of what came: more is sent now.
    assert speaker.heard(3.0, False, 1)
    assert speaker.ahead() == pytest.approx(3.0, abs=0.01) and speaker.started
    # 22 s in, it is saying neither sentence: it is past both.
    assert speaker.playing(1.0) == ""
    speaker.heard(24.0, False, 1)  # 1 s in: the first
    assert speaker.playing(0.5) == "Stop the music."
    # What is left of another turn's speech says nothing of this one.
    assert not speaker.heard(0.0, True, 2) and not speaker.played_out
    assert speaker.heard(0.0, True, 1) and speaker.played_out and speaker.ahead() == 0.0
    assert not speaker.heard(5.0, False, 1)  # nor what comes after it played out


async def test_what_is_said_unasked_waits_for_the_bindle_to_say_it_has_played_it(unasked):
    # Reckoned from when it was sent, it was over before the bindle had played it, and
    # what came next was sent as it still played, or as it listened on.
    session, sent, _ = _session("unused", "unused", [], played=True)
    session.assistant.status = dict
    saying = asyncio.create_task(session.announce("Your pasta timer is done."))
    await until(lambda: _kinds(sent)[-1:] == ["speak_end"])
    await asyncio.sleep(0.1)  # long past its reckoned end
    assert not saying.done() and session.status()["doing"] == "speaking"
    session.on_played(0.4)  # still playing
    await asyncio.sleep(0.02)
    assert not saying.done()
    session.on_played(0.0, done=True, turn=7)  # another turn's
    await asyncio.sleep(0.02)
    assert not saying.done()
    session.on_played(0.0, done=True)
    assert await asyncio.wait_for(saying, 1)
    assert session.status()["doing"] == "idle"


async def test_what_is_not_said_to_have_been_played_is_said_again(unasked, monkeypatch, caplog):
    # As on a connection gone dead unseen: written to it, and heard by nobody. Not for ever,
    # should a bindle never say it.
    monkeypatch.setattr("hobo.pipeline.LISTEN_ON_SECONDS", 0.05)
    session, sent, _ = _session("unused", "unused", [], played=True)
    assert await asyncio.wait_for(session.announce("Time is up."), 2)
    assert _kinds(sent).count("speak_start") == 3
    assert caplog.text.count("did not say it had played") == 2


async def test_what_is_said_unasked_waits_for_a_bindle_that_listens_on_to_have_played_out(
        unasked, monkeypatch):
    # Not by Hobo's reckoning of the reply, five seconds or not: by the bindle's word.
    monkeypatch.setattr("hobo.pipeline.LISTEN_ON_SECONDS", 0.05)
    session, sent, _ = _session("turn off the lights", "Which room?", ["end"], played=True)
    await session.on_wake(turn=1)
    await session.on_audio(b"a")
    await session._turn.task
    saying = asyncio.create_task(session.announce("Time is up."))
    session.on_played(2.0, turn=1)  # its speaker is behind
    await asyncio.sleep(0.2)
    assert _kinds(sent).count("speak_start") == 1  # the reply's alone
    session.engine.new_endpointer = lambda: NS(audio=b"", feed=lambda pcm: "timeout")
    session.on_played(0.0, done=True, turn=1)
    await session.on_wake(follow_up=True, turn=2)  # as it does once played out
    assert session.phase is Phase.LISTENING
    await session.on_audio(b"b")  # nothing was said
    await until(lambda: _kinds(sent)[-1:] == ["speak_end"] and "turn" not in sent[-1])
    session.on_played(0.0, done=True)
    assert await asyncio.wait_for(saying, 2)
    assert _kinds(sent)[-4:] == ["idle", "speak_start", "audio", "speak_end"]


async def test_a_hold_a_bindle_let_pass_ends_when_it_says_it_had_played_out(unasked):
    session, sent, _ = _session("lights off", "Done.", ["end"], played=True)
    await session.on_wake(turn=1)
    await session.on_audio(b"a")
    await session._turn.task
    await session._hold()  # someone began to talk, as the bindle played the last of it
    assert session.speaker.held and sent[-1] == {"type": "pause", "turn": 1}
    session.on_played(0.0, done=True, turn=1)  # it had, and let the pause pass
    assert not session.speaker.held and session._hold_watch is None
    session.assistant.status = dict
    assert session.status()["doing"] == "idle"
    await session._hold()  # and nothing more is held once it has played out
    assert sent[-1] == {"type": "pause", "turn": 1} and _kinds(sent).count("pause") == 1


async def test_what_the_wake_word_cut_before_the_bindle_said_it_played_is_said_in_full(unasked):
    # The ring was not heard yet, as far as Hobo knows: all of it again.
    session, sent, _ = _session("lights off", "Done.", ["end"], played=True)
    session.engine.cfg.timers.ring_times = 10
    saying = asyncio.create_task(session.announce("Time is up.", sound="ring"))
    await until(lambda: _kinds(sent)[-1:] == ["speak_end"])
    await session.on_wake(interrupted=True, turn=1)
    await session.on_audio(b"a")
    await session._turn.task
    session.on_played(0.0, done=True, turn=1)  # the reply to the command
    await until(lambda: _kinds(sent)[-1:] == ["speak_end"] and "turn" not in sent[-1])
    session.on_played(0.0, done=True)
    assert await asyncio.wait_for(saying, 2)
    audio = [m for m in sent if isinstance(m, bytes)]
    assert audio[-1] == b"ring " * 10 + b"Time is up."


async def test_what_the_wake_word_cut_as_the_bindle_said_it_played_is_said_after_the_chime(
        unasked):
    session, sent, _ = _session("lights off", "Done.", ["end"], played=True)
    session.engine.cfg.timers.ring_times = 10
    saying = asyncio.create_task(session.announce("Time is up.", sound="ring"))
    await until(lambda: _kinds(sent)[-1:] == ["speak_end"])
    session.on_played(0.5)  # playing it
    await session.on_wake(interrupted=True, turn=1)
    await session.on_audio(b"a")
    await session._turn.task
    session.on_played(0.0, done=True, turn=1)  # the reply to the command
    await until(lambda: _kinds(sent)[-1:] == ["speak_end"] and "turn" not in sent[-1])
    session.on_played(0.0, done=True)
    assert await asyncio.wait_for(saying, 2)
    assert [m for m in sent if isinstance(m, bytes)][-1] == b"ding Time is up."


class Warms(FakeAssistant):
    """Warms up as it is let (`go`), saying when it begins (`began`)."""

    def __init__(self):
        super().__init__()
        self.began, self.go = asyncio.Event(), asyncio.Event()

    async def warm_up(self):
        self.began.set()
        await self.go.wait()
        self.warmed += 1


def _bindles(*names) -> tuple[Engine, dict[str, Warms]]:
    """An engine with `names` connected, each with a conversation of its own."""
    made: dict[str, Warms] = {}
    engine = an_engine(new_endpointer=lambda: NS(feed=None), new_assistant=Warms)
    for name in names:
        engine.sessions[name] = Session(engine, lambda message: asyncio.sleep(0), name)
        made[name] = cast(Warms, engine.assistant_for(name))
    return engine, made


async def test_after_the_home_changes_each_bindle_s_prompt_is_read_anew_in_turn():
    engine, warms = _bindles("kitchen", "hall")
    warming = engine.warm_anew()
    await until(warms["kitchen"].began.is_set)
    assert not warms["hall"].began.is_set()  # one at a time, as the model server reads them
    warms["kitchen"].go.set()
    await until(warms["hall"].began.is_set)
    warms["hall"].go.set()
    await warming
    assert [w.warmed for w in warms.values()] == [1, 1]


async def test_a_change_while_the_prompts_are_read_starts_them_again():
    engine, warms = _bindles("kitchen")
    first = engine.warm_anew()
    await until(warms["kitchen"].began.is_set)
    second = engine.warm_anew()  # for the home as it is now
    warms["kitchen"].go.set()
    await second
    assert first.cancelled() and warms["kitchen"].warmed == 1


async def test_no_prompt_is_read_anew_while_a_bindle_is_spoken_to():
    engine, warms = _bindles("kitchen", "hall")
    for w in warms.values():
        w.go.set()
    await engine.sessions["hall"].on_wake()  # warms its own
    await until(lambda: warms["hall"].warmed == 1)
    await engine.warm_anew()
    assert [w.warmed for w in warms.values()] == [0, 1]


async def test_a_prompt_that_cannot_be_read_anew_is_let_be(caplog):
    engine, warms = _bindles("kitchen", "hall")

    async def down():
        raise ConnectionError("the model server is not there")

    warms["kitchen"].warm_up = down
    warms["hall"].go.set()
    with caplog.at_level(logging.DEBUG, "hobo.pipeline"):
        await engine.warm_anew()
    assert "[kitchen] the warm-up for what the home has now failed" in caplog.text
    assert warms["hall"].warmed == 0  # nor the others', from a model server that is down
