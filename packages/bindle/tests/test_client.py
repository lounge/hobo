"""The bindle state machine, with a scripted hobo and no audio hardware."""

import asyncio
import wave

import numpy as np
import pytest
from bindle.client import State
from bindle_rig import (
    GONE,
    QUIET,
    SPEECH,
    WAKE,
    Rig,
    command,
    greet,
    is_audio,
    is_wake,
    reply,
    until,
)
from protocol import Msg, encode
from protocol.sounds import chime


async def answer_once(link):
    await greet(link)
    await command(link)
    link.say(*reply())


async def test_one_turn():
    rig = Rig([QUIET] * 5 + [WAKE, SPEECH, SPEECH], [answer_once])
    await rig.turn()
    received = rig.links[0].received
    # Nothing is sent before the wake word, nor the wake word itself; then the command.
    assert received[:3] == [(Msg.HELLO, {"id": "mac", "token": "t", "wake_word": "hey_hobo.onnx",
                                         "played": True}),
                            (Msg.WAKE, {"turn": 1}), SPEECH]
    assert WAKE not in received
    # The reply is played out before the wake word is listened for again.
    assert rig.audio.played == [(b"Done.", 24000)] and rig.audio.echoes == 0
    assert rig.bindle.state is State.IDLE and rig.bindle.trouble is None
    assert rig.wake.resets == 3  # on ready, once the command is in, and after the turn
    await rig.stop()


@pytest.mark.parametrize("cancels_echo", [False, True])
async def test_what_is_heard_after_the_command_is_sent_on_unless_it_is_the_reply(cancels_echo):
    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(encode(Msg.LISTENING_END, turn=1))
        await asyncio.sleep(0.05)  # working, while the microphone goes on hearing
        link.say(*reply(turn=1)[1:])

    rig = Rig([WAKE] + [SPEECH] * 300, [hobo], chunk_seconds=0.1, cancels_echo=cancels_echo)
    await rig.turn()
    events = rig.links[0].events

    def audio_after(message):
        return [item for what, item in events[events.index(("delivered", message)):]
                if what == "sent" and is_audio(item)]

    # While Hobo works, for it to hear a "stop" in.
    assert audio_after(encode(Msg.LISTENING_END, turn=1))
    # While the reply plays, only if the reply itself is not in it.
    assert bool(audio_after(encode(Msg.SPEAK_START, rate=24000, turn=1))) == cancels_echo
    assert rig.bindle.trouble is None and rig.audio.echoes == 0
    await rig.stop()


async def test_a_question_is_answered_without_the_wake_word(monkeypatch):
    monkeypatch.setattr("bindle.client.SETTLE_SECONDS", 0.01)

    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(*reply("Which room?", listen=True))
        assert await command(link) == {"turn": 2, "follow_up": True}
        link.say(*reply("Done.", heard="the kitchen"))

    rig = Rig([WAKE, SPEECH], [hobo])
    await rig.turn()
    assert rig.links[0].wakes() == [{"turn": 1}, {"turn": 2, "follow_up": True}]
    assert [pcm for pcm, _ in rig.audio.played] == [b"Which room?", b"Done."]
    # The answer is listened for only once the question has been played out.
    assert rig.audio.echoes == 0 and rig.audio.drains == 2
    assert rig.bindle.state is State.IDLE and rig.bindle.trouble is None
    await rig.stop()


async def test_the_chime_plays_whenever_the_bindle_starts_listening(monkeypatch):
    monkeypatch.setattr("bindle.client.SETTLE_SECONDS", 0.01)

    async def hobo(link):
        await greet(link)
        await command(link)
        # Sent while the chime plays: the first words of a command said in one breath
        # with the wake word are not lost to it, and Hobo takes no notice of it.
        assert link.audio.playing
        link.say(*reply("Which room?", listen=True, turn=1))
        assert await command(link) == {"turn": 2, "follow_up": True}
        link.say(*reply("Stockholm is the capital of Sweden.", turn=2)[:-1])
        assert await command(link) == {"turn": 3, "interrupted": True}
        link.say(*reply("Done.", turn=3))

    rig = Rig([WAKE, SPEECH], [hobo], chime=True, chunk_seconds=0.1)
    rig.start()
    await until(lambda: (b"Stockholm is the capital of Sweden.", 24000) in rig.audio.played)
    rig.audio.say(WAKE, SPEECH)
    await rig.turn()
    # After the wake word, after a question, and after the wake word over a reply.
    ding = (chime(24000), 24000)
    assert rig.audio.played == [ding, (b"Which room?", 24000),
                                ding, (b"Stockholm is the capital of Sweden.", 24000),
                                ding, (b"Done.", 24000)]
    assert rig.bindle.state is State.IDLE and rig.bindle.trouble is None
    await rig.stop()


@pytest.mark.parametrize("sound", [False, "own.wav"])
async def test_the_chime_can_be_switched_off_or_be_a_sound_of_ones_own(tmp_path, sound):
    own = np.full(2400, 1000, "<i2").tobytes()
    if sound:
        sound = str(tmp_path / sound)
        with wave.open(sound, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(own)
    rig = Rig([WAKE, SPEECH], [answer_once], chime=sound)
    await rig.turn()
    assert rig.audio.played == [(own, 24000)] * bool(sound) + [(b"Done.", 24000)]
    await rig.stop()


async def test_listening_on_after_a_reply_ends_when_nothing_more_is_said(monkeypatch):
    monkeypatch.setattr("bindle.client.SETTLE_SECONDS", 0.01)

    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(*reply(listen=True))  # as with keep_listening, after every reply
        await command(link)
        link.say(encode(Msg.IDLE))  # nothing more was said
        await command(link)
        link.say(*reply("Hello again."))

    rig = Rig([WAKE, SPEECH], [hobo])
    await rig.turn()
    assert rig.bindle.states[-3:] == [State.SPEAKING, State.LISTENING, State.IDLE]
    assert rig.bindle.trouble is None  # it did reply
    # The wake word is listened for again.
    rig.audio.say(WAKE, SPEECH)
    await rig.turn()
    assert rig.links[0].wakes() == [{"turn": 1}, {"turn": 2, "follow_up": True}, {"turn": 3}]
    assert rig.audio.played[-1] == (b"Hello again.", 24000) and rig.audio.echoes == 0
    await rig.stop()


async def test_a_reply_that_breaks_off_is_played_out_before_listening_again():
    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(encode(Msg.LISTENING_END), encode(Msg.SPEAK_START, rate=16000),
                 b"half a reply", encode(Msg.ERROR, message="Something went wrong."),
                 encode(Msg.IDLE))

    rig = Rig([WAKE, SPEECH], [hobo])
    await rig.turn()
    assert rig.audio.played == [(b"half a reply", 16000)] and rig.audio.echoes == 0
    assert rig.bindle.state is State.IDLE
    assert rig.bindle.trouble == "Hobo failed: Something went wrong."
    await rig.stop()


async def test_what_is_said_unasked_as_a_reply_plays_out_is_played_out_with_it():
    async def hobo(link):
        await greet(link)
        await command(link)
        # The speaker runs behind Hobo's reckoning of it: a timer is said, unasked, as the
        # reply still plays, and goes on coming once the reply has played.
        link.say(*reply(turn=1))
        await until(lambda: link.audio.drains)  # the reply has come, and is playing out
        link.say(encode(Msg.SPEAK_START, rate=24000), b"Ring.")
        await asyncio.sleep(0.3)
        link.say(b"Your egg timer is done.", encode(Msg.SPEAK_END, listen=False))

    rig = Rig([WAKE, SPEECH], [hobo], chunk_seconds=0.2)
    await rig.turn()
    assert [pcm for pcm, _ in rig.audio.played] == [b"Done.", b"Ring.",
                                                    b"Your egg timer is done."]
    # The wake word is listened for only once all of it has played.
    assert rig.bindle.state is State.IDLE and rig.audio.echoes == 0
    await rig.stop()


@pytest.mark.parametrize("rate", [0, "fast", None, 10**6, True])
async def test_a_reply_at_a_rate_that_cannot_be_played_is_not_and_the_link_is_kept(rate):
    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(encode(Msg.LISTENING_END), encode(Msg.SPEAK_START, rate=rate),
                 b"noise", encode(Msg.SPEAK_END))

    rig = Rig([WAKE, SPEECH], [hobo])
    await rig.turn()
    assert rig.audio.played == [] and rig.bindle.state is State.IDLE
    assert len(rig.links) == 1  # not taken for a lost link, and connected again
    await rig.stop()


@pytest.mark.parametrize("then", [(), (encode(Msg.LISTENING_END),)], ids=["listening", "waiting"])
async def test_a_hobo_that_goes_quiet_does_not_leave_the_bindle_stuck(monkeypatch, then):
    monkeypatch.setattr("bindle.client.STUCK_SECONDS", 0.05)

    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(*then)

    rig = Rig([WAKE, SPEECH], [hobo])
    await rig.turn()
    assert rig.bindle.state is State.IDLE
    assert rig.bindle.trouble == "Hobo did not answer"
    assert (State.WAITING in rig.bindle.states) == bool(then)
    await rig.stop()


async def test_a_reply_that_stops_coming_is_played_out_and_given_up_on(monkeypatch):
    monkeypatch.setattr("bindle.client.STUCK_SECONDS", 0.05)

    async def hobo(link):
        await greet(link)
        await command(link)
        # The first sentence is spoken, and then a tool hangs.
        link.say(encode(Msg.LISTENING_END), encode(Msg.SPEAK_START, rate=24000),
                 b"Let me check.")

    rig = Rig([WAKE, SPEECH], [hobo], chunk_seconds=0.2)  # still playing when given up on
    await rig.turn()
    assert rig.bindle.state is State.IDLE
    assert rig.bindle.trouble == "Hobo stopped half-way through its reply"
    assert rig.audio.played == [(b"Let me check.", 24000)] and rig.audio.echoes == 0
    await rig.stop()


async def test_a_long_reply_that_keeps_coming_is_not_given_up_on(monkeypatch):
    monkeypatch.setattr("bindle.client.STUCK_SECONDS", 0.1)
    sentences = [f"Sentence {i}.".encode() for i in range(8)]

    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(encode(Msg.LISTENING_END), encode(Msg.SPEAK_START, rate=24000))
        for sentence in sentences:  # 0.16 s of them, longer than STUCK_SECONDS
            link.say(sentence)
            await asyncio.sleep(0.02)
        link.say(encode(Msg.SPEAK_END))

    # Playing it all takes longer still, and waiting for that is no silence of Hobo's.
    rig = Rig([WAKE, SPEECH], [hobo], chunk_seconds=0.05)
    await rig.turn()
    assert [pcm for pcm, _ in rig.audio.played] == sentences
    assert rig.bindle.trouble is None and rig.audio.echoes == 0
    await rig.stop()


@pytest.mark.parametrize("stale", [
    (encode(Msg.SPEAK_START, rate=24000), b"old reply"),
    (encode(Msg.SPEAK_START, rate=24000), b"old reply", encode(Msg.SPEAK_END, listen=True)),
], ids=["cut-off", "whole"])
async def test_the_rest_of_an_abandoned_reply_does_not_strand_a_new_command(stale):
    async def hobo(link):
        await greet(link)
        await link.until(is_wake)
        # What Hobo had sent for an earlier command, given up on by the bindle,
        # before it heard of this one and stopped answering that.
        link.say(*stale)
        for _ in range(5):
            await link.until(is_audio)  # the new command keeps coming
        link.say(*reply("New reply."))

    rig = Rig([WAKE] + [SPEECH] * 10, [hobo])
    await rig.turn()
    assert rig.audio.played == [(b"New reply.", 24000)]
    assert rig.bindle.trouble is None and rig.links[0].wakes() == [{"turn": 1}]
    await rig.stop()


@pytest.mark.parametrize("said", [
    (),
    (encode(Msg.LISTENING_END),),
    (encode(Msg.LISTENING_END), encode(Msg.SPEAK_START, rate=24000), b"half a reply"),
], ids=["listening", "waiting", "speaking"])
async def test_a_turn_cut_off_by_the_connection_ends_and_the_next_one_works(monkeypatch, said):
    monkeypatch.setattr("bindle.client.RECONNECT_SECONDS", 0.01)

    async def first(link):
        await greet(link)
        await command(link)
        link.say(*said, GONE)

    async def second(link):
        await greet(link)
        await command(link)
        link.say(*reply("Back again."))

    rig = Rig([WAKE, SPEECH], [first, second], chunk_seconds=0.1)
    await rig.turn()
    assert rig.bindle.trouble == "the connection to Hobo was lost"
    rig.audio.say(WAKE, SPEECH)
    await rig.turn()
    assert rig.bindle.trouble is None and rig.audio.played[-1] == (b"Back again.", 24000)
    # What was playing when the connection went was played out before the wake word was
    # listened for again.
    assert rig.audio.echoes == 0
    assert len(rig.links) == 2 and rig.links[1].wakes() == [{"turn": 2}]
    await rig.stop()


async def test_a_bug_in_acting_on_a_message_is_logged_as_one_and_the_link_made_again(
        monkeypatch, caplog):
    # It was "connection to Hobo lost (RuntimeError)", with no traceback to find it by.
    monkeypatch.setattr("bindle.client.RECONNECT_SECONDS", 0.02)

    async def first(link):
        await greet(link)
        await command(link)
        link.say(*reply()[:4], encode(Msg.PAUSE))  # a reply begun, and held

    async def second(link):
        await greet(link)
        await command(link)
        link.say(*reply("Back again."))

    rig = Rig([WAKE, SPEECH], [first, second])

    def broken():
        raise RuntimeError("a bug")

    rig.audio.pause = broken
    caplog.set_level("INFO", "bindle")
    await rig.turn()
    [bug] = [r for r in caplog.records if r.levelname == "ERROR"]
    assert bug.getMessage() == ("could not act on Hobo's message '{\"type\": \"pause\"}'; "
                                "connecting again")
    assert bug.exc_info and "a bug" in caplog.text
    assert "connection to Hobo lost" not in caplog.text
    # And a recording's turn says so: it said the connection to Hobo was lost.
    assert rig.bindle.trouble == ("the bindle could not act on Hobo's message "
                                  "'{\"type\": \"pause\"}', by a bug: its traceback is in "
                                  "the log")
    # Back before the wake word is said again: one heard while connecting is not a turn.
    await until(lambda: len(rig.links) == 2 and rig.bindle.state is State.IDLE)
    rig.audio.say(WAKE, SPEECH)
    await rig.turn()
    assert rig.bindle.trouble is None and rig.audio.played[-1] == (b"Back again.", 24000)
    await rig.stop()


async def test_a_recording_is_not_used_up_before_hobo_is_there(monkeypatch):
    monkeypatch.setattr("bindle.client.RECONNECT_SECONDS", 0.02)
    # The wake word comes first in it, while Hobo is still starting.
    rig = Rig([WAKE, SPEECH], [None, None, answer_once])
    await rig.turn()
    assert rig.attempts == 3 and rig.bindle.trouble is None
    assert rig.audio.played == [(b"Done.", 24000)]
    await rig.stop()


async def test_the_wake_word_during_a_reply_stops_it_and_starts_a_new_command():
    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(*reply("Stockholm is the capital of Sweden.", turn=1)[:-1])
        assert await command(link) == {"turn": 2, "interrupted": True}
        # The rest of the reply that was cut off was already on its way.
        link.say(b"It lies on fourteen islands.", encode(Msg.SPEAK_END, listen=True, turn=1))
        for _ in range(5):
            await link.until(is_audio)  # the new command keeps coming
        link.say(*reply("Gothenburg is on the west coast.", heard="i meant gothenburg", turn=2))

    rig = Rig([WAKE, SPEECH], [hobo], chunk_seconds=0.5)
    rig.start()
    await until(lambda: rig.bindle.state is State.SPEAKING)
    rig.audio.say(WAKE, *[SPEECH] * 10)
    await rig.turn()
    assert rig.audio.stops == 1  # the speaker was cut off, not played out
    assert [pcm for pcm, _ in rig.audio.played] == [
        b"Stockholm is the capital of Sweden.", b"Gothenburg is on the west coast."]
    assert rig.bindle.states[2:] == [
        State.LISTENING, State.WAITING, State.SPEAKING,
        State.LISTENING, State.WAITING, State.SPEAKING, State.IDLE]
    assert rig.bindle.trouble is None and rig.audio.echoes == 0
    await rig.stop()


async def test_the_wake_word_while_hobo_works_starts_a_new_command():
    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(encode(Msg.LISTENING_END, turn=1))
        assert await command(link) == {"turn": 2, "interrupted": True}
        # The first command turned out to be noise, as Hobo said before it heard of
        # the second. That must not end the second.
        link.say(encode(Msg.TRANSCRIPT, text="", turn=1), encode(Msg.IDLE, turn=1))
        for _ in range(5):
            await link.until(is_audio)
        link.say(*reply("Done.", turn=2))

    rig = Rig([WAKE, SPEECH], [hobo])
    rig.start()
    await until(lambda: rig.bindle.state is State.WAITING)
    rig.audio.say(WAKE, *[SPEECH] * 10)
    await rig.turn()
    assert rig.audio.played == [(b"Done.", 24000)] and rig.bindle.trouble is None
    await rig.stop()


async def test_a_reply_that_is_stopped_ends_the_turn_quietly():
    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(*reply("Stockholm is the capital of Sweden.", listen=True, turn=1))
        assert await command(link) == {"turn": 2, "interrupted": True}
        link.say(encode(Msg.LISTENING_END, turn=2), encode(Msg.TRANSCRIPT, text="Stop.", turn=2),
                 encode(Msg.IDLE, turn=2))

    rig = Rig([WAKE, SPEECH], [hobo], chunk_seconds=0.5)
    rig.start()
    # The whole reply has arrived and is playing out.
    await until(lambda: rig.audio.drains)
    rig.audio.say(WAKE, SPEECH)
    await rig.turn()
    # Stopped, and not listened on after as the reply's end had asked for.
    assert rig.links[0].wakes() == [{"turn": 1}, {"turn": 2, "interrupted": True}]
    assert rig.audio.stops == 1 and rig.bindle.state is State.IDLE
    await rig.stop()


async def test_interrupting_can_be_switched_off():
    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(*reply("A long reply."))

    rig = Rig([WAKE, SPEECH], [hobo], chunk_seconds=0.1)
    rig.bindle.cfg.interrupt = False
    rig.start()
    await until(lambda: rig.bindle.state is State.SPEAKING)
    rig.audio.say(WAKE, SPEECH)
    await rig.turn()
    assert rig.audio.stops == 0 and rig.links[0].wakes() == [{"turn": 1}]
    await rig.stop()


@pytest.mark.parametrize("listen", [False, True])
async def test_hobo_can_stop_a_reply_that_is_playing(listen):
    async def hobo(link):
        await greet(link)
        await command(link)
        # All of a long reply has arrived.
        link.say(*reply("Stockholm is the capital of Sweden.", turn=1))
        await until(lambda: link.audio.drains)
        await link.until(is_audio)  # Hobo hears "stop" in this
        link.say(encode(Msg.STOP, turn=1, listen=listen))
        if listen:  # "no, ...": the rest is listened for, now that it is quiet
            link.audio.chunk_seconds = 0.01
            assert await command(link) == {"turn": 2, "follow_up": True}
            link.say(*reply("Gothenburg.", heard="I meant Gothenburg", turn=2))

    rig = Rig([WAKE] + [SPEECH] * 2000, [hobo], chunk_seconds=5.0, cancels_echo=True)
    rig.start()
    await asyncio.wait_for(rig.bindle.turn_done.wait(), 2)  # not after five seconds
    assert rig.audio.stops == 1 and rig.bindle.state is State.IDLE
    assert rig.bindle.trouble is None and len(rig.links[0].wakes()) == 1 + listen
    assert [pcm for pcm, _ in rig.audio.played][1:] == ([b"Gothenburg."] if listen else [])
    await rig.stop()


async def test_a_bindle_names_its_room_when_it_connects():
    rig = Rig([WAKE, SPEECH], [answer_once])
    rig.bindle.cfg.room = "Kitchen"
    await rig.turn()
    assert rig.links[0].received[0] == (
        Msg.HELLO, {"id": "mac", "token": "t", "wake_word": "hey_hobo.onnx", "room": "Kitchen",
                    "played": True})
    await rig.stop()


async def test_a_reply_is_held_and_played_on_when_hobo_says_so():
    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(*reply("Stockholm is the capital of Sweden.", turn=1))
        await until(lambda: link.audio.drains)
        link.say(encode(Msg.PAUSE, turn=1))  # someone talks over it
        await until(lambda: link.audio.pauses)
        await asyncio.sleep(0.3)  # longer than the reply would have taken to end
        assert rig.bindle.state is State.SPEAKING  # the turn does not end meanwhile
        await link.until(is_audio)  # and what they say is sent on
        link.say(encode(Msg.RESUME, turn=1))  # it was not for Hobo

    rig = Rig([WAKE] + [SPEECH] * 2000, [hobo], chunk_seconds=0.1, cancels_echo=True)
    await rig.turn()
    assert (rig.audio.pauses, rig.audio.resumes, rig.audio.stops) == (1, 1, 0)
    assert rig.bindle.state is State.IDLE and rig.bindle.trouble is None
    assert rig.audio.echoes == 0
    await rig.stop()


async def test_a_held_reply_can_be_stopped():
    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(*reply("Stockholm is the capital of Sweden.", turn=1))
        await until(lambda: link.audio.drains)
        link.say(encode(Msg.PAUSE, turn=1), encode(Msg.STOP, turn=1))

    rig = Rig([WAKE] + [SPEECH] * 2000, [hobo], chunk_seconds=5.0, cancels_echo=True)
    await rig.turn()
    assert rig.audio.pauses == 1 and rig.audio.stops == 1 and rig.audio.held is None
    assert rig.bindle.state is State.IDLE and rig.bindle.trouble is None
    await rig.stop()


async def test_a_reply_held_before_it_came_waits_for_the_word_to_play():
    async def hobo(link):
        await greet(link)
        await command(link)
        # While Hobo is still working, the person says something more.
        link.say(encode(Msg.LISTENING_END, turn=1), encode(Msg.PAUSE, turn=1))
        await until(lambda: link.audio.pauses)
        link.say(encode(Msg.SPEAK_START, rate=24000, turn=1), b"Done.",
                 encode(Msg.SPEAK_END, listen=False, turn=1))
        await asyncio.sleep(0.1)
        assert rig.audio.held is not None and rig.bindle.state is State.SPEAKING
        # What they go on to say is sent on, by a bindle that cannot take its own voice
        # out as well: the reply makes no sound while it is held.
        sent = len(link.received)
        await until(lambda: any(is_audio(item) for item in link.received[sent:]))
        link.say(encode(Msg.RESUME, turn=1))

    rig = Rig([WAKE] + [SPEECH] * 2000, [hobo])
    await rig.turn()
    assert rig.audio.played == [(b"Done.", 24000)] and rig.audio.resumes == 1
    assert rig.bindle.state is State.IDLE and rig.audio.echoes == 0
    await rig.stop()


async def test_a_hold_ends_with_the_turn_or_the_connection():
    async def idle(link):
        await greet(link)
        await command(link)
        link.say(encode(Msg.LISTENING_END, turn=1), encode(Msg.PAUSE, turn=1),
                 encode(Msg.IDLE, turn=1))  # nothing to say after all

    rig = Rig([WAKE] + [SPEECH] * 2000, [idle])
    await rig.turn()
    assert rig.audio.held is None and rig.bindle.state is State.IDLE
    await rig.stop()

    async def gone(link):
        await greet(link)
        await command(link)
        link.say(*reply("Stockholm.", turn=1)[:-1], encode(Msg.PAUSE, turn=1))
        await until(lambda: link.audio.pauses)
        link.say(GONE)

    rig = Rig([WAKE] + [SPEECH] * 2000, [gone], chunk_seconds=0.05, cancels_echo=True)
    await rig.turn()
    assert rig.audio.held is None  # played out, not kept for a hobo that is not there
    assert rig.bindle.trouble == "the connection to Hobo was lost"
    await rig.stop()


async def test_a_reply_held_when_hobo_fails_is_played_out_and_the_turn_ends():
    async def failed(link):
        await greet(link)
        await command(link)
        link.say(*reply("Stockholm.", turn=1)[:-1], encode(Msg.PAUSE, turn=1))
        await until(lambda: link.audio.pauses)
        # The model failed: Hobo ends the turn, and with it the hold, without `resume`.
        link.say(encode(Msg.ERROR, message="Something went wrong.", turn=1),
                 encode(Msg.IDLE, turn=1))

    rig = Rig([WAKE] + [SPEECH] * 2000, [failed], chunk_seconds=0.05, cancels_echo=True)
    await rig.turn()  # and not stuck speaking a paused reply
    assert rig.audio.held is None and rig.audio.resumes == 1
    assert rig.bindle.state is State.IDLE
    assert rig.bindle.trouble == "Hobo failed: Something went wrong."
    await rig.stop()


async def test_a_hold_that_comes_as_the_bindle_listens_on_is_given_up():
    async def late(link):
        await greet(link)
        await command(link)
        link.say(*reply("Anything else?", listen=True, turn=1))
        await until(lambda: link.audio.drains and not link.audio.playing)
        await asyncio.sleep(0.05)  # played out, and well inside the wait before listening
        # In the moment it waits before it listens on: Hobo takes the hold to end there.
        link.say(encode(Msg.PAUSE, turn=1))
        assert (await command(link))["follow_up"]
        assert rig.audio.held is None
        link.say(*reply(turn=2))  # so the next reply is heard, not kept for ever

    rig = Rig([WAKE] + [SPEECH] * 2000, [late], chunk_seconds=0.05)
    await rig.turn()
    assert rig.audio.played[-1] == (b"Done.", 24000) and rig.bindle.state is State.IDLE
    await rig.stop()


class Camera:
    def __init__(self, picture=b"\xff\xd8 a picture"):
        self.picture, self.snaps = picture, 0

    def snap(self):
        self.snaps += 1
        if isinstance(self.picture, Exception):
            raise self.picture
        return self.picture


async def test_a_bindle_with_a_camera_says_so_and_sends_a_picture_when_asked():
    async def hobo(link):
        kind, hello = await link.until(lambda item: True)
        assert kind is Msg.HELLO and hello["camera"] is True
        link.say(encode(Msg.READY))
        await command(link)
        link.say(encode(Msg.LISTENING_END, turn=1), encode(Msg.LOOK, turn=1))
        await link.until(lambda item: not is_audio(item) and item[0] is Msg.IMAGE)
        link.say(*reply("A red mug.", turn=1)[2:])

    rig = Rig([WAKE] + [SPEECH] * 2000, [hobo])
    rig.bindle.camera = camera = Camera()
    await rig.turn()
    got = rig.links[0].received
    at = got.index((Msg.IMAGE, {"turn": 1}))
    # The picture comes right after its message, though audio is sent all the while.
    assert got[at + 1] == camera.picture and camera.snaps == 1
    assert rig.bindle.trouble is None
    await rig.stop()


async def test_a_camera_that_fails_is_told_to_hobo_and_no_picture_follows(caplog):
    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(encode(Msg.LISTENING_END, turn=1), encode(Msg.LOOK, turn=1))
        _, said = await link.until(lambda item: not is_audio(item) and item[0] is Msg.IMAGE)
        assert said == {"failed": "the camera could not be opened", "turn": 1}
        link.say(*reply("I cannot see.", turn=1)[2:])

    rig = Rig([WAKE] + [SPEECH] * 2000, [hobo])
    rig.bindle.camera = Camera(RuntimeError("the camera could not be opened"))
    await rig.turn()
    assert "could not take a picture" in caplog.text
    await rig.stop()


async def test_a_bindle_without_a_camera_does_not_offer_one():
    async def hobo(link):
        _, hello = await link.until(lambda item: True)
        assert "camera" not in hello
        link.say(encode(Msg.READY))
        await command(link)
        link.say(encode(Msg.LISTENING_END, turn=1), encode(Msg.LOOK, turn=1))  # asked all the same
        _, said = await link.until(lambda item: not is_audio(item) and item[0] is Msg.IMAGE)
        assert said == {"failed": "this bindle has no camera", "turn": 1}
        link.say(*reply(turn=1)[2:])

    rig = Rig([WAKE] + [SPEECH] * 2000, [hobo])
    await rig.turn()
    await rig.stop()
