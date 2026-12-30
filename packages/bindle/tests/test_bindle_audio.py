"""Speaker and microphone access, with a stand-in for the sounddevice module."""

import asyncio
import logging
import sys
import threading
import time
import wave
from contextlib import suppress

import pytest
from bindle.audio import SoundDeviceAudio, WavAudio
from bindle_rig import FakeAudio, until


class PortAudioError(Exception):
    pass


class FakeOutput:
    def __init__(self, sd, samplerate, **_):
        self.sd, self.samplerate = sd, samplerate
        self.written, self.stopped, self.closed = [], False, False
        self.latency = 0.01  # seconds from a write to the sound, which the canceller is told

    def start(self):
        pass

    def write(self, pcm):
        if self.sd.hang:
            self.sd.hang.wait()
        time.sleep(self.sd.write_seconds)
        if self.sd.failing_writes:
            self.sd.failing_writes -= 1
            raise PortAudioError("Unanticipated host error")
        self.written.append(pcm)

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class FakeInput:
    def __init__(self, sd, chunks, callback, **_):
        self.sd, self.chunks, self.callback, self.closed = sd, chunks, callback, False

    def start(self):
        def hear():
            for chunk in self.chunks:
                self.callback(chunk, len(chunk) // 2, None, None)

        self.thread = threading.Thread(target=hear)
        self.thread.start()

    def close(self):
        self.thread.join()
        self.closed = True


class FakeSoundDevice:
    """Stands in for the sounddevice module: what it is told to do, it does."""

    def __init__(self):
        self.outputs, self.input = [], None
        self.refusals = 0  # opening the speaker fails this many times
        self.failing_writes = 0  # this many writes fail
        self.hang = None  # writes wait for this event, if set
        self.write_seconds = 0.0  # how long each write takes to play
        # What the microphone does each time it is opened, in turn: hears those chunks and
        # then nothing, as one unplugged does, or fails to open with that error. Opened
        # once more than that, it is not there.
        self.openings = []
        self.inputs = []
        # PortAudio's own count, which sounddevice keeps: it lists the devices as it starts.
        self._initialized = 1
        self.renewals = 0  # times it was started anew, to list the devices again
        self.renewed_while_open = 0  # and of those, with a stream still open: cut off

    def RawOutputStream(self, **kwargs):
        if self.refusals:
            self.refusals -= 1
            raise ValueError("No output device matching 'USB Speaker'")
        self.outputs.append(FakeOutput(self, **kwargs))
        return self.outputs[-1]

    def RawInputStream(self, **kwargs):
        opening = self.openings.pop(0) if self.openings else GONE
        if isinstance(opening, Exception):
            raise opening
        self.inputs.append(FakeInput(self, opening, **kwargs))
        return self.inputs[-1]

    def _terminate(self):
        if any(not stream.closed for stream in self.outputs + self.inputs):
            self.renewed_while_open += 1
        self._initialized -= 1

    def _initialize(self):
        self._initialized += 1
        self.renewals += 1


GONE = PortAudioError("Error querying device -1")  # no microphone to open


@pytest.fixture
def sd(monkeypatch):
    fake = FakeSoundDevice()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    yield fake
    if fake.hang:
        fake.hang.set()


@pytest.fixture
def speaker(sd):
    audio = SoundDeviceAudio(output_device="USB Speaker")
    yield audio
    audio.close()


async def test_a_reply_is_played_in_order_and_drain_waits_for_the_device(sd, speaker):
    sd.write_seconds = 0.05
    speaker.play(b"one", 24000)
    speaker.play(b"two", 24000)
    await asyncio.wait_for(speaker.drain(), 1)
    [stream] = sd.outputs
    assert stream.written == [b"one", b"two"] and stream.stopped and stream.closed


async def test_a_missing_speaker_loses_a_reply_but_not_the_bindle(sd, speaker, caplog):
    sd.refusals = 1
    speaker.play(b"lost", 24000)
    speaker.play(b"lost too", 24000)
    await asyncio.wait_for(speaker.drain(), 1)
    speaker.play(b"heard", 24000)
    await asyncio.wait_for(speaker.drain(), 1)
    assert [stream.written for stream in sd.outputs] == [[b"heard"]]
    assert caplog.text.count("cannot play the reply") == 1  # once a reply, not every chunk


async def test_a_speaker_that_fails_mid_reply_loses_the_rest_of_that_reply(sd, speaker):
    sd.failing_writes = 1
    for chunk in (b"a", b"b", b"c"):
        speaker.play(chunk, 24000)
    await asyncio.wait_for(speaker.drain(), 1)
    speaker.play(b"next reply", 24000)
    await asyncio.wait_for(speaker.drain(), 1)
    assert [stream.written for stream in sd.outputs] == [[], [b"next reply"]]


async def test_a_speaker_that_hangs_is_waited_for_only_so_long(sd, speaker, monkeypatch):
    monkeypatch.setattr("bindle.audio.DRAIN_SPARE_SECONDS", 0.1)
    monkeypatch.setattr("bindle.audio.CLOSE_SECONDS", 0.1)
    sd.hang = threading.Event()
    speaker.play(bytes(4800), 24000)  # 0.1 s of audio
    started = time.monotonic()
    await asyncio.wait_for(speaker.drain(), 2)
    # The bounds are wide, for a slow machine: what they guard against is waiting for ever.
    assert 0.15 < time.monotonic() - started < 1.5
    started = time.monotonic()
    speaker.close()  # the program can still end
    assert time.monotonic() - started < 1
    sd.hang.set()


def test_stopping_mid_reply_is_prompt(sd):
    sd.write_seconds = 0.05  # each chunk takes as long to play as it lasts
    speaker = SoundDeviceAudio()

    async def interrupted_reply():
        for _ in range(40):  # two seconds of reply
            speaker.play(bytes(2400), 24000)
        with suppress(TimeoutError):
            await asyncio.wait_for(speaker.drain(), 0.1)  # Ctrl-C comes mid-reply

    started = time.monotonic()
    asyncio.run(interrupted_reply())
    speaker.close()
    assert time.monotonic() - started < 1  # not the two seconds of the reply
    assert not speaker._player.is_alive() and len(sd.outputs[0].written) < 10


async def test_microphone_audio_arrives_from_the_audio_thread_in_order(sd, speaker):
    heard = [bytes([i]) * 2560 for i in range(3)]
    sd.openings = [heard]
    frames = speaker.frames()
    assert [await anext(frames) for _ in range(3)] == heard
    await frames.aclose()
    assert sd.inputs[0].closed


@pytest.fixture
def mic_fails_fast(monkeypatch, caplog):
    monkeypatch.setattr("bindle.audio.MIC_QUIET_SECONDS", 0.05)
    monkeypatch.setattr("bindle.audio.MIC_RETRY_SECONDS", 0.01)
    caplog.set_level(logging.INFO, "bindle")


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


async def test_a_microphone_that_stops_is_opened_again_until_it_is_back(
        sd, speaker, mic_fails_fast, caplog):
    # It hears a frame and is unplugged, is not there to open twice, and is plugged in.
    first, back = bytes([1]) * 2560, bytes([2]) * 2560
    sd.openings = [[first], GONE, GONE, [back]]
    frames = speaker.frames()
    async with asyncio.timeout(2):  # it did not stay deaf
        assert [await anext(frames) for _ in range(2)] == [first, back]
    await frames.aclose()
    assert len(sd.inputs) == 2 and all(stream.closed for stream in sd.inputs)
    # PortAudio lists the devices as it starts: one plugged in since is found only anew.
    assert sd.renewals >= 1 and not sd.renewed_while_open
    [stopped] = _warnings(caplog)  # said once, not at every try
    assert "the microphone has stopped" in stopped
    assert "the microphone is back" in caplog.text


async def test_a_microphone_that_hears_nothing_at_all_says_what_to_do_and_is_opened_again(
        sd, speaker, mic_fails_fast, monkeypatch, caplog):
    # As macOS has one it does not let the bindle use: a stream that goes on, all zeros. The
    # bindle was deaf, and nothing said so.
    monkeypatch.setattr("bindle.audio.MIC_SILENT_SECONDS", 0.16)  # two frames
    zeros, heard = bytes(2560), b"\x01\x00" * 1280
    sd.openings = [[zeros] * 2, [zeros] * 2, [zeros, heard]]
    frames = speaker.frames()
    async with asyncio.timeout(2):
        while await anext(frames) != heard:
            pass
    await frames.aclose()
    assert len(sd.inputs) == 3
    [said] = _warnings(caplog)  # once, not at every try
    assert said == (
        "the microphone hears nothing at all, 0.16 s of exact silence: it is muted, or macOS "
        "does not let this app use it (System Settings > Privacy & Security > Microphone); "
        "opening it again until it is back")
    assert caplog.text.count("the microphone is back") == 1  # not as silence came again


async def test_silence_echo_cancelling_makes_is_not_taken_for_a_microphone_that_hears_none(
        sd, mic_fails_fast, monkeypatch, caplog):
    # The canceller quiets the microphone while the speaker is loud: what it heard is the
    # microphone's, before that.
    monkeypatch.setattr("bindle.audio.MIC_SILENT_SECONDS", 0.16)
    quieted = SoundDeviceAudio(echo=QuietsAll())
    sd.openings = [[b"\x01\x00" * 1280] * 4]
    frames = quieted.frames()
    try:
        assert [await anext(frames) for _ in range(4)] == [bytes(2560)] * 4
    finally:
        await frames.aclose()
        quieted.close()
    assert not _warnings(caplog) and len(sd.inputs) == 1


class QuietsAll:
    """An echo canceller that takes all of what is heard out, as one may while the speaker
    is loud."""

    def clean(self, frame):
        return bytes(len(frame))

    def played(self, pcm, rate):
        pass

    def delay(self, seconds):
        pass


async def test_a_microphone_not_there_at_the_start_is_waited_for(sd, speaker, mic_fails_fast,
                                                                caplog):
    sd.openings = [GONE, GONE, [b"\x01\x00" * 1280]]
    frames = speaker.frames()
    async with asyncio.timeout(2):
        assert await anext(frames) == b"\x01\x00" * 1280
    await frames.aclose()
    [said] = _warnings(caplog)
    assert said == ("cannot open the microphone (Error querying device -1): trying again "
                    "until it is there")


class NewerSoundDevice(FakeSoundDevice):
    """A sounddevice without the private names PortAudio is started anew by, as a release
    may come."""

    def __getattribute__(self, name):
        if name in ("_initialized", "_terminate", "_initialize"):
            raise AttributeError(f"module 'sounddevice' has no attribute '{name}'")
        return super().__getattribute__(name)


async def test_a_sounddevice_without_its_private_names_is_said_so_and_done_without(
        monkeypatch, mic_fails_fast, caplog):
    # The microphone was never opened again, and the log said nothing.
    sd = NewerSoundDevice()
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    first, back = bytes([1]) * 2560, bytes([2]) * 2560
    sd.openings = [[first], GONE, GONE, [back], GONE, [back]]
    audio = SoundDeviceAudio()
    try:
        frames = audio.frames()
        async with asyncio.timeout(2):
            assert [await anext(frames) for _ in range(3)] == [first, back, back]
        await frames.aclose()
    finally:
        audio.close()
    stopped, cannot_list, stopped_again = _warnings(caplog)  # said once, not at every try
    assert "the microphone has stopped" in stopped and "the microphone has stopped" in (
        stopped_again)
    assert cannot_list == ("this sounddevice has no _initialized, _terminate, _initialize to "
                           "list the devices again by: a microphone is found only as it was "
                           "when the bindle started")


async def test_a_bug_in_opening_the_microphone_is_said_while_it_is_gone(
        sd, speaker, mic_fails_fast, caplog):
    first, back = bytes([1]) * 2560, bytes([2]) * 2560
    bug = AttributeError("'NoneType' object has no attribute 'start'")
    sd.openings = [[first], GONE, bug, bug, [back]]
    frames = speaker.frames()
    async with asyncio.timeout(2):
        assert [await anext(frames) for _ in range(2)] == [first, back]
    await frames.aclose()
    stopped, said = _warnings(caplog)
    assert "the microphone has stopped" in stopped
    assert said == "could not open the microphone, by a bug; trying again until it is there"
    [record] = [r for r in caplog.records if r.exc_info]  # with where it is, once
    assert record.exc_info[1] is bug


async def test_the_devices_are_not_listed_anew_while_the_speaker_plays(sd, speaker,
                                                                      mic_fails_fast):
    # Starting PortAudio anew closes every stream it has: the reply's under the player.
    sd.hang = threading.Event()
    speaker.play(bytes(480), 24000)
    await until(lambda: sd.outputs)
    sd.openings = [[]]  # it hears nothing at all: it has stopped at once
    frames = speaker.frames()
    reading = asyncio.ensure_future(anext(frames))
    await asyncio.sleep(0.2)  # tried again and again meanwhile
    assert sd.renewals == 0 and len(sd.inputs) == 1
    sd.hang.set()
    await asyncio.wait_for(speaker.drain(), 1)
    await until(lambda: sd.renewals)
    sd.openings = [[bytes(2560)]]
    assert await asyncio.wait_for(reading, 2) == bytes(2560)
    await frames.aclose()
    assert not sd.renewed_while_open


class BrokenEcho:
    """An echo canceller that fails, on the microphone's side or on the speaker's."""

    def __init__(self, fails_on):
        self.fails_on = fails_on

    def clean(self, frame):
        if self.fails_on == "clean":
            raise RuntimeError("the canceller broke")
        return frame

    def played(self, pcm, rate):
        if self.fails_on == "played":
            raise RuntimeError("the canceller broke")

    def delay(self, seconds):
        pass


@pytest.mark.parametrize("fails_on", ["clean", "played"])
async def test_echo_cancelling_that_fails_is_said_once_and_done_without(sd, caplog, fails_on):
    audio = SoundDeviceAudio(echo=BrokenEcho(fails_on))
    try:
        heard = [bytes([i]) * 2560 for i in range(3)]
        sd.openings = [heard]
        audio.play(STEP * 3, 24000)
        await asyncio.wait_for(audio.drain(), 1)
        frames = audio.frames()
        async with asyncio.timeout(2):
            assert [await anext(frames) for _ in range(3)] == heard  # as they were heard
        await frames.aclose()
        audio.play(STEP, 24000)
        await asyncio.wait_for(audio.drain(), 1)
    finally:
        audio.close()
    assert _written(sd) == len(STEP) * 4  # no reply lost to it
    # The bindle no longer sends what it hears over a reply: Hobo would hear itself.
    assert not audio.cancels_echo
    [said] = _warnings(caplog)
    assert said == ("echo cancelling failed (the canceller broke): going on without it, so "
                    "only the wake word can interrupt a reply")


def _wav(path, pcm, rate=16000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return str(path)


async def test_a_recording_stands_in_for_the_microphone(tmp_path, monkeypatch):
    monkeypatch.setattr("bindle.audio.FRAME_SECONDS", 0)
    first, second = b"\x01\x00" * 1280, b"\x02\x00" * 1280
    audio = WavAudio(_wav(tmp_path / "in.wav", first + second + b"\x03\x00" * 100))
    frames = audio.frames()
    # A frame's worth is taken at a time; the part left over, and all after, is silence.
    assert [await anext(frames) for _ in range(4)] == [first, second, bytes(2560), bytes(2560)]


def test_only_a_16_khz_recording_is_taken(tmp_path):
    with pytest.raises(ValueError):
        WavAudio(_wav(tmp_path / "in.wav", bytes(2560), rate=8000))


async def test_what_would_be_spoken_is_written_out(tmp_path):
    audio = WavAudio(_wav(tmp_path / "in.wav", bytes(2560)), str(tmp_path / "out.wav"))
    audio.play(b"\x01\x00" * 10, 24000)
    audio.play(b"\x02\x00" * 10, 24000)
    await audio.drain()
    audio.close()
    with wave.open(str(tmp_path / "out.wav"), "rb") as w:
        assert w.getframerate() == 24000
        assert w.readframes(20) == b"\x01\x00" * 10 + b"\x02\x00" * 10


STEP = bytes(480)  # as much as the player writes at a time, at 24 kHz


def _written(sd):
    return sum(len(pcm) for stream in sd.outputs for pcm in stream.written)


async def test_a_paused_speaker_keeps_what_is_left_and_plays_on_from_there(sd, speaker):
    sd.write_seconds = 0.01
    for _ in range(3):
        speaker.play(STEP * 10, 24000)  # a hundred milliseconds each
    await asyncio.sleep(0.05)
    speaker.pause()
    await asyncio.sleep(0.05)
    held = _written(sd)
    assert 0 < held < len(STEP) * 30
    speaker.play(STEP, 24000)  # what still comes is kept too
    await asyncio.sleep(0.1)
    assert _written(sd) == held  # nothing more while paused, however long
    speaker.resume()
    await asyncio.wait_for(speaker.drain(), 2)
    assert _written(sd) == len(STEP) * 31 and len(sd.outputs) == 1


async def test_a_pause_is_not_counted_against_a_speaker_that_is_waited_for(
        sd, speaker, monkeypatch, caplog):
    monkeypatch.setattr("bindle.audio.DRAIN_SPARE_SECONDS", 0.1)
    speaker.play(STEP * 2, 24000)
    speaker.pause()
    draining = asyncio.create_task(speaker.drain())
    await asyncio.sleep(0.4)  # far longer than a speaker is otherwise waited for
    assert not draining.done()
    speaker.resume()
    await asyncio.wait_for(draining, 1)
    assert _written(sd) == len(STEP) * 2 and "did not finish playing" not in caplog.text


async def test_a_wait_cut_short_leaves_the_next_one_all_there_is_to_play(
        sd, speaker, monkeypatch, caplog):
    monkeypatch.setattr("bindle.audio.DRAIN_SPARE_SECONDS", 0.3)
    sd.write_seconds = 0.01  # a step of 10 ms takes 10 ms to play
    for _ in range(50):  # half a second of reply, in pieces as Hobo sends it
        speaker.play(STEP, 24000)
    playing_out = asyncio.create_task(speaker.drain())
    await asyncio.sleep(0.05)
    playing_out.cancel()  # the connection is lost as the reply plays out
    await asyncio.wait_for(speaker.drain(), 2)  # and what had come is played all the same
    assert _written(sd) == len(STEP) * 50 and "did not finish playing" not in caplog.text


async def test_a_sound_the_speaker_failed_on_does_not_lose_the_next(sd, speaker, monkeypatch):
    monkeypatch.setattr("bindle.audio.RETRY_SECONDS", 0.05)
    sd.refusals = 1
    speaker.play(b"chime", 24000)  # as the bindle starts listening: no drain() after it
    await asyncio.sleep(0.2)  # the command is said
    speaker.play(b"reply", 24000)
    await asyncio.wait_for(speaker.drain(), 1)
    assert [stream.written for stream in sd.outputs] == [[b"reply"]]


async def test_stopping_a_paused_speaker_drops_what_it_kept(sd, speaker):
    sd.write_seconds = 0.01
    speaker.play(STEP * 10, 24000)
    speaker.play(STEP * 10, 24000)
    await asyncio.sleep(0.03)
    speaker.pause()
    await asyncio.sleep(0.03)
    held = _written(sd)
    speaker.stop()
    speaker.play(b"next", 24000)  # and it is not left paused for the next reply
    await asyncio.wait_for(speaker.drain(), 1)
    assert _written(sd) == held + len(b"next") and held < len(STEP) * 20


# The rig's speaker (`FakeAudio`) is what the bindle's tests play replies on, so what they
# rely on of it must hold of the real one. Each test below is run on both: the real one
# over the pretend device, and the rig's. The rig's drain once waited for audio put in
# after it, and for a pause that came when all had been played, as the real one does not.
@pytest.fixture(params=["real", "rig"])
def either(request):
    """A speaker, and how to put 30 ms of audio in it."""
    if request.param == "rig":
        audio = FakeAudio(chunk_seconds=0.03)
        yield audio, lambda: audio.play(b"pcm", 24000)
        return
    sd = request.getfixturevalue("sd")
    sd.write_seconds = 0.01  # a step of 10 ms takes 10 ms to play
    audio = SoundDeviceAudio(output_device="USB Speaker")
    yield audio, lambda: audio.play(STEP * 3, 24000)
    audio.close()


async def test_drain_waits_for_what_was_put_in_before_it_and_not_after(either):
    audio, put = either
    put()
    draining = asyncio.create_task(audio.drain())
    await asyncio.sleep(0)  # it has begun
    for _ in range(10):
        put()  # 300 ms more
    assert not draining.done()
    await asyncio.wait_for(draining, 0.2)
    audio.stop()


async def test_a_pause_holds_up_drain_only_while_some_of_its_audio_is_left(either):
    audio, put = either
    put()
    put()
    audio.pause()
    draining = asyncio.create_task(audio.drain())
    await asyncio.sleep(0.15)
    assert not draining.done()
    audio.resume()
    await asyncio.wait_for(draining, 1)
    put()
    await asyncio.sleep(0.1)  # played out
    audio.pause()
    await asyncio.wait_for(audio.drain(), 0.1)  # none of it is left to hold up
    audio.stop()


async def test_stop_ends_a_drain_held_up_by_a_pause(either):
    audio, put = either
    put()
    audio.pause()
    draining = asyncio.create_task(audio.drain())
    await asyncio.sleep(0.05)
    audio.stop()
    await asyncio.wait_for(draining, 0.5)


async def test_what_is_left_to_play_is_what_was_put_in_less_what_has_played(either):
    # What Hobo is told, as `played`, of how far ahead of the speaker it is.
    audio, put = either
    for _ in range(4):
        put()
    assert audio.left() == pytest.approx(0.12, abs=0.015)
    await asyncio.sleep(0.05)
    audio.pause()
    kept = audio.left()
    assert 0.0 < kept < 0.1
    await asyncio.sleep(0.05)
    assert audio.left() == pytest.approx(kept, abs=0.015)  # nothing plays while it is held
    audio.resume()
    await asyncio.wait_for(audio.drain(), 1)
    assert audio.left() == 0.0
    put()
    audio.stop()  # what is dropped is not left to play either
    assert audio.left() == 0.0


async def test_what_a_speaker_failed_on_is_not_left_to_play(sd, speaker):
    sd.failing_writes = 1
    for _ in range(3):
        speaker.play(STEP * 3, 24000)
    await asyncio.wait_for(speaker.drain(), 1)
    assert speaker.left() == 0.0  # or Hobo would wait for it to play for ever
