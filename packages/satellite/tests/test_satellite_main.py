"""Running on a recording: one turn, and an exit that says how it went."""

import argparse
import functools
import sys
import wave

import pytest
from protocol import MIC_FRAME_SAMPLES, Msg, encode
from satellite import main as satellite_main
from satellite.client import Satellite
from satellite.config import SatelliteConfig
from satellite.main import one_turn
from satellite_rig import GONE, SPEECH, WAKE, FakeWake, Rig, command, greet, reply


async def _outcome(rig, timeout=2.0):
    rig.start()
    try:
        return await one_turn(rig.satellite, timeout)
    finally:
        await rig.stop()


async def test_a_turn_with_a_reply_went_well():
    async def brain(link):
        await greet(link)
        await command(link)
        link.say(*reply())

    assert await _outcome(Rig([WAKE, SPEECH], [brain])) is None


@pytest.mark.parametrize("heard, why", [
    ("", "the brain heard no command"),
    ("Uh.", "the brain heard 'Uh.', which it did not take as a command"),
])
async def test_a_turn_without_a_reply_failed_and_says_why(heard, why):
    async def brain(link):
        await greet(link)
        await command(link)
        link.say(encode(Msg.LISTENING_END), encode(Msg.TRANSCRIPT, text=heard),
                 encode(Msg.IDLE))

    assert await _outcome(Rig([WAKE, SPEECH], [brain])) == f"the turn failed: {why}"


async def test_a_brain_that_goes_quiet_fails_the_turn(monkeypatch):
    monkeypatch.setattr("satellite.client.STUCK_SECONDS", 0.05)

    async def brain(link):
        await greet(link)
        await command(link)

    assert (await _outcome(Rig([WAKE, SPEECH], [brain]))
            == "the turn failed: the brain did not answer")


async def turned_away(link):
    await link.until(lambda item: True)
    link.say(encode(Msg.ERROR, message="not authorized"), GONE)


async def silent(link):
    await greet(link)
    await command(link)


NO_BRAIN = "no brain took the satellite at ws://127.0.0.1:8765"


@pytest.mark.parametrize("frames, brains, why", [
    ([WAKE], [], NO_BRAIN),
    ([WAKE], [turned_away], f"{NO_BRAIN} (not authorized)"),
    ([SPEECH], [greet], "the wake word in the recording was not heard"),
    ([WAKE, SPEECH], [silent], "the brain did not finish the turn"),
], ids=["no brain", "turned away", "no wake word", "unfinished"])
async def test_a_turn_that_never_ends_says_where_it_stopped(frames, brains, why):
    assert await _outcome(Rig(frames, brains), timeout=0.2) == f"timed out: {why}"


@pytest.mark.parametrize("heard, problem", [
    ("lights off", None),
    ("", "the turn failed: the brain heard no command"),
])
async def test_a_recording_is_played_and_the_reply_saved(tmp_path, monkeypatch, heard, problem):
    wake, speech = b"\x00\x20" * MIC_FRAME_SAMPLES, b"\x00\x10" * MIC_FRAME_SAMPLES
    with wave.open(str(tmp_path / "in.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(wake + speech * 3)

    async def brain(link):
        await greet(link)
        await command(link)
        if heard:
            link.say(encode(Msg.LISTENING_END), encode(Msg.TRANSCRIPT, text=heard),
                     encode(Msg.SPEAK_START, rate=24000), b"\x01\x00" * 4, encode(Msg.SPEAK_END))
        else:
            link.say(encode(Msg.LISTENING_END), encode(Msg.TRANSCRIPT, text=""),
                     encode(Msg.IDLE))

    rig = Rig(brains=[brain])  # only its connection to the scripted brain is used
    monkeypatch.setattr("satellite.audio.FRAME_SECONDS", 0.002)
    monkeypatch.setattr(satellite_main, "load_config", SatelliteConfig)
    monkeypatch.setattr(satellite_main, "WakeWord", lambda *_: FakeWake(word=wake))
    monkeypatch.setattr(satellite_main, "Satellite", functools.partial(Satellite,
                                                                       connect=rig.connect))
    args = argparse.Namespace(brain=None, wav_in=str(tmp_path / "in.wav"),
                              wav_out=str(tmp_path / "out.wav"), timeout=2)
    assert await satellite_main._run(args) == problem
    with wave.open(str(tmp_path / "out.wav"), "rb") as w:
        assert w.readframes(4) == (b"\x01\x00" * 4 if heard else b"")


def test_the_program_exits_with_what_went_wrong(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["satellite", "--wav-in", "command.wav"])

    async def failed(args):
        return "the turn failed: the brain heard no command"

    monkeypatch.setattr(satellite_main, "_run", failed)
    with pytest.raises(SystemExit) as stopped:
        satellite_main.main()
    assert stopped.value.code == "the turn failed: the brain heard no command"

    async def went_well(args):
        return None

    monkeypatch.setattr(satellite_main, "_run", went_well)
    satellite_main.main()  # returns, so the exit status is 0
