"""Running on a recording: one turn, and an exit that says how it went."""

import argparse
import functools
import sys
import wave

import pytest
from bindle import main as bindle_main
from bindle.client import Bindle, TurnedAway
from bindle.config import BindleConfig
from bindle.main import one_turn
from bindle_rig import GONE, SPEECH, WAKE, FakeWake, Rig, command, greet, reply, until
from protocol import MIC_FRAME_SAMPLES, Msg, encode


async def _outcome(rig, timeout=2.0):
    rig.start()
    try:
        return await one_turn(rig.bindle, timeout)
    finally:
        await rig.stop()


async def test_a_turn_with_a_reply_went_well():
    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(*reply())

    assert await _outcome(Rig([WAKE, SPEECH], [hobo])) is None


@pytest.mark.parametrize("heard, why", [
    ("", "Hobo heard no command"),
    ("Uh.", "Hobo heard 'Uh.', which it did not take as a command"),
])
async def test_a_turn_without_a_reply_failed_and_says_why(heard, why):
    async def hobo(link):
        await greet(link)
        await command(link)
        link.say(encode(Msg.LISTENING_END), encode(Msg.TRANSCRIPT, text=heard),
                 encode(Msg.IDLE))

    assert await _outcome(Rig([WAKE, SPEECH], [hobo])) == f"the turn failed: {why}"


async def test_a_hobo_that_goes_quiet_fails_the_turn(monkeypatch):
    monkeypatch.setattr("bindle.client.STUCK_SECONDS", 0.05)

    async def hobo(link):
        await greet(link)
        await command(link)

    assert (await _outcome(Rig([WAKE, SPEECH], [hobo]))
            == "the turn failed: Hobo did not answer")


async def test_what_is_said_unasked_is_not_the_recordings_turn():
    # A timer that rings, or words from another room, before the recording's command: the
    # run goes on to the reply to its command, and ends there.
    async def hobo(link):
        await greet(link)
        link.say(encode(Msg.SPEAK_START, rate=24000), b"Ring.", encode(Msg.SPEAK_END))
        await link.until(lambda item: item[0] is Msg.PLAYED and item[1].get("done"))
        link.audio.say(WAKE, SPEECH)
        await command(link)
        link.say(*reply(turn=1))

    rig = Rig(hobos=[hobo])
    assert await _outcome(rig) is None
    assert [pcm for pcm, _ in rig.audio.played] == [b"Ring.", b"Done."]


async def test_what_goes_wrong_with_what_is_said_unasked_is_not_the_recordings_failure(
        monkeypatch):
    monkeypatch.setattr("bindle.client.STUCK_SECONDS", 0.05)

    async def hobo(link):
        await greet(link)
        link.say(encode(Msg.SPEAK_START, rate=24000), b"Ri")  # and no more of it
        await until(lambda: link.audio.drains)  # given up on
        link.audio.say(WAKE, SPEECH)
        await command(link)
        link.say(*reply(turn=1))

    assert await _outcome(Rig(hobos=[hobo])) is None


async def turned_away(link):
    await link.until(lambda item: True)
    link.say(encode(Msg.ERROR, message="not authorized"), GONE)


async def silent(link):
    await greet(link)
    await command(link)


NO_HOBO = "no hobo took the bindle at ws://127.0.0.1:8765"


@pytest.mark.parametrize("frames, hobos, why", [
    ([WAKE], [], NO_HOBO),
    ([SPEECH], [greet], "the wake word in the recording was not heard"),
    ([WAKE, SPEECH], [silent], "Hobo did not finish the turn"),
], ids=["no hobo", "no wake word", "unfinished"])
async def test_a_turn_that_never_ends_says_where_it_stopped(frames, hobos, why):
    assert await _outcome(Rig(frames, hobos), timeout=0.2) == f"timed out: {why}"


async def test_a_bindle_turned_away_says_so_at_once_and_does_not_try_again():
    rig = Rig([WAKE], [turned_away, greet])
    rig.start()
    assert await one_turn(rig.bindle, timeout=5) == (
        "Hobo at ws://127.0.0.1:8765 turned the bindle away (not authorized): `token` under "
        "[bindle] must be the one Hobo keeps for this bindle's id, \"mac\", under [bindles] "
        "in its secrets.toml, which `uv run hobo-bindle-token mac` prints on Hobo's "
        "machine; or Hobo's [server] token, if it keeps none for that id")
    with pytest.raises(TurnedAway):
        await rig.task
    assert rig.attempts == 1  # a wrong token stays wrong: it is not tried every two seconds


@pytest.mark.parametrize("heard, problem", [
    ("lights off", None),
    ("", "the turn failed: Hobo heard no command"),
])
async def test_a_recording_is_played_and_the_reply_saved(tmp_path, monkeypatch, heard, problem):
    wake, speech = b"\x00\x20" * MIC_FRAME_SAMPLES, b"\x00\x10" * MIC_FRAME_SAMPLES
    with wave.open(str(tmp_path / "in.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(wake + speech * 3)

    async def hobo(link):
        await greet(link)
        await command(link)
        if heard:
            link.say(encode(Msg.LISTENING_END), encode(Msg.TRANSCRIPT, text=heard),
                     encode(Msg.SPEAK_START, rate=24000), b"\x01\x00" * 4, encode(Msg.SPEAK_END))
        else:
            link.say(encode(Msg.LISTENING_END), encode(Msg.TRANSCRIPT, text=""),
                     encode(Msg.IDLE))

    rig = Rig(hobos=[hobo])  # only its connection to the scripted hobo is used
    monkeypatch.setattr("bindle.audio.FRAME_SECONDS", 0.002)
    monkeypatch.setattr(bindle_main, "load_config", BindleConfig)
    monkeypatch.setattr(bindle_main, "load", lambda *_: FakeWake(word=wake))
    monkeypatch.setattr(bindle_main, "Bindle", functools.partial(Bindle, connect=rig.connect))
    args = argparse.Namespace(hobo=None, wav_in=str(tmp_path / "in.wav"),
                              wav_out=str(tmp_path / "out.wav"), timeout=2)
    assert await bindle_main._run(args) == problem
    with wave.open(str(tmp_path / "out.wav"), "rb") as w:
        # The reply alone: no chime before it, though the settings have one.
        assert w.readframes(4) == (b"\x01\x00" * 4 if heard else b"")


def test_the_program_exits_with_what_went_wrong(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["bindle", "--wav-in", "command.wav"])

    async def failed(args):
        return "the turn failed: Hobo heard no command"

    monkeypatch.setattr(bindle_main, "_run", failed)
    with pytest.raises(SystemExit) as stopped:
        bindle_main.main()
    assert stopped.value.code == "the turn failed: Hobo heard no command"

    async def went_well(args):
        return None

    monkeypatch.setattr(bindle_main, "_run", went_well)
    bindle_main.main()  # returns, so the exit status is 0


async def test_it_will_not_send_the_token_unencrypted_to_another_machine(monkeypatch):
    monkeypatch.setattr(bindle_main, "load_config", BindleConfig)
    args = argparse.Namespace(hobo="ws://192.168.0.20:8765", wav_in=None, wav_out=None,
                              timeout=1)
    with pytest.raises(SystemExit, match=r"unencrypted.*wss://"):
        await bindle_main._run(args)


@pytest.mark.parametrize("url, why", [
    ("http://hobo.local:8765", "scheme isn't ws or wss"),
    ("hobo.local:8765", "scheme isn't ws or wss"),
    ("wss://:8765", "hostname isn't provided"),
    ("wss://hobo.local:87650", "Port out of range"),
    ("wss://hobo.local:port", "Port could not be cast to integer"),
    ("wss://[fe80::1:8765", "Invalid IPv6 URL"),
])
async def test_an_address_hobo_can_never_be_reached_at_is_refused_at_the_start(
        monkeypatch, url, why):
    # Not tried every two seconds for ever, as one where Hobo is not answering yet.
    monkeypatch.setattr(bindle_main, "load_config", BindleConfig)

    def went_on(*_):
        raise AssertionError("it went on to listen")

    monkeypatch.setattr(bindle_main, "load", went_on)
    args = argparse.Namespace(hobo=url, wav_in=None, wav_out=None, timeout=1)
    with pytest.raises(SystemExit) as stopped:
        await bindle_main._run(args)
    assert str(stopped.value).startswith(f"Hobo's address {url!r} (`hobo_url` under [bindle], "
                                         "or --hobo) can never be reached")
    assert why in str(stopped.value) and "wss://hobo.local:8765" in str(stopped.value)


@pytest.mark.parametrize("wake_word", ["hey_hobbo", "hey_hobo.onnx", "elsewhere/hey.tflite"])
async def test_a_wake_word_there_is_no_model_for_stops_it_and_says_what_to_give(
        monkeypatch, wake_word):
    # It was a traceback.
    monkeypatch.setattr(bindle_main, "load_config", lambda: BindleConfig(wake_word=wake_word))
    args = argparse.Namespace(hobo=None, wav_in=None, wav_out=None, timeout=1)
    with pytest.raises(SystemExit) as stopped:
        await bindle_main._run(args)
    assert str(stopped.value) == (
        f"`wake_word` under [bindle]: no wake word model at '{wake_word}': give \"hey_hobo\", "
        "\"hey_hobo.tflite\" or the path of an .onnx or .tflite file")


@pytest.mark.parametrize("make, why", [
    (lambda path: _wav(path, rate=44100, channels=2), "it is 44100 Hz, 2 channel(s), 16-bit"),
    (lambda path: path.write_bytes(b"not a recording"), "file does not start with RIFF id"),
    (lambda path: None, "No such file or directory"),
])
async def test_a_recording_that_cannot_be_played_stops_it_and_says_what_it_takes(
        tmp_path, monkeypatch, make, why):
    # It was a traceback.
    monkeypatch.setattr(bindle_main, "load_config", BindleConfig)
    monkeypatch.setattr(bindle_main, "load", lambda *_: FakeWake())
    make(tmp_path / "in.wav")
    args = argparse.Namespace(hobo=None, wav_in=str(tmp_path / "in.wav"), wav_out=None,
                              timeout=1)
    with pytest.raises(SystemExit) as stopped:
        await bindle_main._run(args)
    said = str(stopped.value)
    assert said.startswith(f"--wav-in {tmp_path / 'in.wav'} cannot be played (") and why in said
    assert said.endswith("it takes a 16 kHz mono 16-bit WAV, as `afconvert -f WAVE -d "
                         "LEI16@16000 -c 1 in.m4a command.wav` makes on a Mac")


def _wav(path, rate=16000, channels=1):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(2 * channels * rate // 10))


async def test_a_certificate_authority_that_cannot_be_read_stops_it_and_says_what_to_do(
        tmp_path, monkeypatch):
    # Not tried every two seconds for ever, as a link to Hobo that was lost.
    monkeypatch.setattr(bindle_main, "load_config",
                        lambda: BindleConfig(ca=str(tmp_path / "hobo-ca.pem")))
    args = argparse.Namespace(hobo="wss://hobo.local:8765", wav_in=None, wav_out=None,
                              timeout=1)
    with pytest.raises(SystemExit, match=r"hobo-ca\.pem cannot be read.*`ca` under"):
        await bindle_main._run(args)
