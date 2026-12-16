"""The satellite state machine, with a scripted brain and no audio hardware."""

import asyncio

import pytest
from protocol import Msg, encode
from satellite.client import State
from satellite_rig import GONE, QUIET, SPEECH, WAKE, Rig, command, greet, is_audio, is_wake, reply


async def answer_once(link):
    await greet(link)
    await command(link)
    link.say(*reply())


async def test_one_turn():
    rig = Rig([QUIET] * 5 + [WAKE, SPEECH, SPEECH], [answer_once])
    await rig.turn()
    received = rig.links[0].received
    # Nothing is sent before the wake word, nor the wake word itself; then the command.
    assert received[:3] == [(Msg.HELLO, {"id": "mac", "token": "t"}), (Msg.WAKE, {}), SPEECH]
    assert WAKE not in received
    # The reply is played out before the wake word is listened for again.
    assert rig.audio.played == [(b"Done.", 24000)] and rig.audio.echoes == 0
    assert rig.satellite.state is State.IDLE and rig.satellite.trouble is None
    assert rig.wake.resets == 2  # on ready and after the turn
    await rig.stop()


async def test_no_audio_is_sent_once_the_brain_has_heard_enough():
    async def brain(link):
        await greet(link)
        await command(link)
        link.say(encode(Msg.LISTENING_END))
        await asyncio.sleep(0.05)  # transcribing, while the microphone goes on hearing
        link.say(*reply()[1:])

    rig = Rig([WAKE] + [SPEECH] * 50, [brain])
    await rig.turn()
    events = rig.links[0].events
    after = events[events.index(("delivered", encode(Msg.LISTENING_END))):]
    assert not [item for what, item in after if what == "sent" and is_audio(item)]
    assert rig.satellite.trouble is None
    await rig.stop()


async def test_a_question_is_answered_without_the_wake_word(monkeypatch):
    monkeypatch.setattr("satellite.client.SETTLE_SECONDS", 0.01)

    async def brain(link):
        await greet(link)
        await command(link)
        link.say(*reply("Which room?", listen=True))
        assert await command(link) == {"follow_up": True}
        link.say(*reply("Done.", heard="the kitchen"))

    rig = Rig([WAKE, SPEECH], [brain])
    await rig.turn()
    assert rig.links[0].wakes() == [{}, {"follow_up": True}]
    assert [pcm for pcm, _ in rig.audio.played] == [b"Which room?", b"Done."]
    # The answer is listened for only once the question has been played out.
    assert rig.audio.echoes == 0 and rig.audio.drains == 2
    assert rig.satellite.state is State.IDLE and rig.satellite.trouble is None
    await rig.stop()


async def test_listening_on_after_a_reply_ends_when_nothing_more_is_said(monkeypatch):
    monkeypatch.setattr("satellite.client.SETTLE_SECONDS", 0.01)

    async def brain(link):
        await greet(link)
        await command(link)
        link.say(*reply(listen=True))  # as with keep_listening, after every reply
        await command(link)
        link.say(encode(Msg.IDLE))  # nothing more was said
        await command(link)
        link.say(*reply("Hello again."))

    rig = Rig([WAKE, SPEECH], [brain])
    await rig.turn()
    assert rig.satellite.states[-3:] == [State.SPEAKING, State.LISTENING, State.IDLE]
    assert rig.satellite.trouble is None  # it did reply
    # The wake word is listened for again.
    rig.audio.say(WAKE, SPEECH)
    await rig.turn()
    assert rig.links[0].wakes() == [{}, {"follow_up": True}, {}]
    assert rig.audio.played[-1] == (b"Hello again.", 24000) and rig.audio.echoes == 0
    await rig.stop()


async def test_a_reply_that_breaks_off_is_played_out_before_listening_again():
    async def brain(link):
        await greet(link)
        await command(link)
        link.say(encode(Msg.LISTENING_END), encode(Msg.SPEAK_START, rate=16000),
                 b"half a reply", encode(Msg.ERROR, message="Something went wrong."),
                 encode(Msg.IDLE))

    rig = Rig([WAKE, SPEECH], [brain])
    await rig.turn()
    assert rig.audio.played == [(b"half a reply", 16000)] and rig.audio.echoes == 0
    assert rig.satellite.state is State.IDLE
    assert rig.satellite.trouble == "the brain failed: Something went wrong."
    await rig.stop()


@pytest.mark.parametrize("then", [(), (encode(Msg.LISTENING_END),)], ids=["listening", "waiting"])
async def test_a_brain_that_goes_quiet_does_not_leave_the_satellite_stuck(monkeypatch, then):
    monkeypatch.setattr("satellite.client.STUCK_SECONDS", 0.05)

    async def brain(link):
        await greet(link)
        await command(link)
        link.say(*then)

    rig = Rig([WAKE, SPEECH], [brain])
    await rig.turn()
    assert rig.satellite.state is State.IDLE
    assert rig.satellite.trouble == "the brain did not answer"
    assert (State.WAITING in rig.satellite.states) == bool(then)
    await rig.stop()


async def test_a_reply_that_stops_coming_is_played_out_and_given_up_on(monkeypatch):
    monkeypatch.setattr("satellite.client.STUCK_SECONDS", 0.05)

    async def brain(link):
        await greet(link)
        await command(link)
        # The first sentence is spoken, and then a tool hangs.
        link.say(encode(Msg.LISTENING_END), encode(Msg.SPEAK_START, rate=24000),
                 b"Let me check.")

    rig = Rig([WAKE, SPEECH], [brain], chunk_seconds=0.2)  # still playing when given up on
    await rig.turn()
    assert rig.satellite.state is State.IDLE
    assert rig.satellite.trouble == "the brain stopped half-way through its reply"
    assert rig.audio.played == [(b"Let me check.", 24000)] and rig.audio.echoes == 0
    await rig.stop()


async def test_a_long_reply_that_keeps_coming_is_not_given_up_on(monkeypatch):
    monkeypatch.setattr("satellite.client.STUCK_SECONDS", 0.1)
    sentences = [f"Sentence {i}.".encode() for i in range(8)]

    async def brain(link):
        await greet(link)
        await command(link)
        link.say(encode(Msg.LISTENING_END), encode(Msg.SPEAK_START, rate=24000))
        for sentence in sentences:  # 0.16 s of them, longer than STUCK_SECONDS
            link.say(sentence)
            await asyncio.sleep(0.02)
        link.say(encode(Msg.SPEAK_END))

    # Playing it all takes longer still, and waiting for that is no silence of the brain's.
    rig = Rig([WAKE, SPEECH], [brain], chunk_seconds=0.05)
    await rig.turn()
    assert [pcm for pcm, _ in rig.audio.played] == sentences
    assert rig.satellite.trouble is None and rig.audio.echoes == 0
    await rig.stop()


@pytest.mark.parametrize("stale", [
    (encode(Msg.SPEAK_START, rate=24000), b"old reply"),
    (encode(Msg.SPEAK_START, rate=24000), b"old reply", encode(Msg.SPEAK_END, listen=True)),
], ids=["cut-off", "whole"])
async def test_the_rest_of_an_abandoned_reply_does_not_strand_a_new_command(stale):
    async def brain(link):
        await greet(link)
        await link.until(is_wake)
        # What the brain had sent for an earlier command, given up on by the satellite,
        # before it heard of this one and stopped answering that.
        link.say(*stale)
        for _ in range(5):
            await link.until(is_audio)  # the new command keeps coming
        link.say(*reply("New reply."))

    rig = Rig([WAKE] + [SPEECH] * 10, [brain])
    await rig.turn()
    assert rig.audio.played == [(b"New reply.", 24000)]
    assert rig.satellite.trouble is None and rig.links[0].wakes() == [{}]
    await rig.stop()


@pytest.mark.parametrize("said", [
    (),
    (encode(Msg.LISTENING_END),),
    (encode(Msg.LISTENING_END), encode(Msg.SPEAK_START, rate=24000), b"half a reply"),
], ids=["listening", "waiting", "speaking"])
async def test_a_turn_cut_off_by_the_connection_ends_and_the_next_one_works(monkeypatch, said):
    monkeypatch.setattr("satellite.client.RECONNECT_SECONDS", 0.01)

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
    assert rig.satellite.trouble == "the connection to the brain was lost"
    rig.audio.say(WAKE, SPEECH)
    await rig.turn()
    assert rig.satellite.trouble is None and rig.audio.played[-1] == (b"Back again.", 24000)
    # What was playing when the connection went was played out before the wake word was
    # listened for again.
    assert rig.audio.echoes == 0
    assert len(rig.links) == 2 and rig.links[1].wakes() == [{}]
    await rig.stop()


async def test_a_recording_is_not_used_up_before_the_brain_is_there(monkeypatch):
    monkeypatch.setattr("satellite.client.RECONNECT_SECONDS", 0.02)
    # The wake word comes first in it, while the brain is still starting.
    rig = Rig([WAKE, SPEECH], [None, None, answer_once])
    await rig.turn()
    assert rig.attempts == 3 and rig.satellite.trouble is None
    assert rig.audio.played == [(b"Done.", 24000)]
    await rig.stop()
