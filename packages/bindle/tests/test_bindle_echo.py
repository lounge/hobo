"""Echo cancelling: what the canceller is told of the speaker and the microphone, and that
the real one takes a reply out of what the microphone hears and leaves a person in."""

import numpy as np
import pytest
from bindle.echo import MIC_STEP, EchoCanceller, Resampler

REPLY_RATE = 24000  # the voice's
REPLY_STEP = REPLY_RATE // 100 * 2  # 10 ms of it, as the player gives it, in bytes


def _sine(rate, seconds, hz=440.0, start=0.0):
    t = start + np.arange(int(rate * seconds)) / rate
    return np.round(10000 * np.sin(2 * np.pi * hz * t)).astype(np.int16)


def test_audio_resampled_in_pieces_is_as_if_resampled_whole():
    reply = _sine(REPLY_RATE, 1.0).tobytes()
    in_pieces, whole = Resampler(REPLY_RATE, 16000), Resampler(REPLY_RATE, 16000)
    pieces = b"".join(in_pieces(reply[i:i + REPLY_STEP])
                      for i in range(0, len(reply), REPLY_STEP))
    assert pieces == whole(reply)
    # And it is the same sound at the microphone's rate: no seam 100 times a second.
    out = np.frombuffer(pieces, dtype=np.int16).astype(float)
    assert abs(len(out) - 16000) <= 1
    assert np.abs(out - _sine(16000, 1.0)[:len(out)]).max() < 50


def test_pieces_of_any_size_go_on_from_one_another():
    reply = _sine(REPLY_RATE, 0.1).tobytes()
    resample = Resampler(REPLY_RATE, 16000)
    sizes = [2, 6, 0, 480, 34, 2, 1000]
    out, at = b"", 0
    for size in sizes:
        out += resample(reply[at:at + size])
        at += size
    out += resample(reply[at:])
    assert out == Resampler(REPLY_RATE, 16000)(reply)


class FakeProcessing:
    """Stands in for WebRTC's: it records what it is told and leaves the sound be."""

    def __init__(self, **_):
        self.reverse, self.stream, self.delays = [], [], []

    def process_reverse_stream(self, frame):
        self.reverse.append(bytes(frame.data))

    def process_stream(self, frame):
        self.stream.append(bytes(frame.data))

    def set_stream_delay_ms(self, ms):
        self.delays.append(ms)


@pytest.fixture
def told(monkeypatch):
    monkeypatch.setattr("livekit.rtc.AudioProcessingModule", FakeProcessing)
    canceller = EchoCanceller()
    return canceller, canceller._apm


def test_what_is_played_is_told_in_whole_steps(told):
    canceller, apm = told
    canceller.played(b"\x01" * (MIC_STEP + MIC_STEP // 2), 16000)
    assert apm.reverse == [b"\x01" * MIC_STEP]  # the half step waits for the rest of it
    canceller.played(b"\x02" * (MIC_STEP // 2), 16000)
    assert apm.reverse[1] == b"\x01" * (MIC_STEP // 2) + b"\x02" * (MIC_STEP // 2)
    canceller.played(bytes(REPLY_STEP), REPLY_RATE)  # 10 ms of the voice is one step
    assert len(apm.reverse) == 3 and all(len(step) == MIC_STEP for step in apm.reverse)


def test_silence_is_told_for_what_the_player_did_not_cover(told):
    # Told of nothing, the canceller goes on as if the last thing played still were.
    canceller, apm = told
    heard = bytes(range(256)) * (MIC_STEP * 8 // 256) + bytes(MIC_STEP * 8 % 256)
    assert canceller.clean(heard) == heard
    assert apm.reverse == [bytes(MIC_STEP)] * 8 and len(apm.stream) == 8
    apm.reverse.clear()
    canceller.played(b"\x01" * MIC_STEP * 3, 16000)
    canceller.clean(heard)
    assert apm.reverse == [b"\x01" * MIC_STEP] * 3 + [bytes(MIC_STEP)] * 5
    apm.reverse.clear()
    canceller.played(b"\x01" * MIC_STEP * 10, 16000)  # the player is ahead of the microphone
    canceller.clean(heard)
    canceller.clean(heard)
    assert apm.reverse.count(bytes(MIC_STEP)) == 6  # two of the player's were left over


def test_the_player_and_the_microphone_never_call_the_canceller_at_once(told):
    import threading
    import time

    canceller, apm = told
    inside, overlaps = [], []

    def one_at_a_time(record):
        def call(frame):
            if inside:
                overlaps.append(record)
            inside.append(record)
            time.sleep(0.001)  # long enough for the other thread to come in, if it may
            inside.pop()
        return call

    apm.process_reverse_stream = one_at_a_time("played")
    apm.process_stream = one_at_a_time("heard")
    player = threading.Thread(target=lambda: [canceller.played(bytes(MIC_STEP), 16000)
                                              for _ in range(60)])
    player.start()
    for _ in range(20):
        canceller.clean(bytes(MIC_STEP * 3))
    player.join()
    assert overlaps == []


def test_the_delay_it_starts_from_is_kept_to_what_it_can_take(told):
    canceller, apm = told
    for seconds in (0.0423, 2.0, -0.5):
        canceller.delay(seconds)
    assert apm.delays == [42, 500, 0]


def _voice(seconds, seed):
    """Noise with most of its sound low, as a voice's is, at the voice's rate."""
    raw = np.random.default_rng(seed).standard_normal(int(REPLY_RATE * seconds))
    return np.round(np.convolve(raw, np.ones(6) / 6, "same") * 6000).astype(np.int16)


def _at_mic_rate(samples):
    return np.round(np.interp(np.arange(0, len(samples) - 1, REPLY_RATE / 16000),
                              np.arange(len(samples)), samples)).astype(np.int16)


def _loudness(samples):
    return 10 * np.log10(max(1.0, float(np.mean(samples.astype(float) ** 2))))


def _run(reply, person):
    """The reply played, told 10 ms at a time as the player tells it, and heard back at
    the microphone with `person` over it. Returns what the canceller leaves."""
    canceller = EchoCanceller()
    canceller.delay(0.0)
    heard = (_at_mic_rate(reply).astype(int) + person).clip(-32768, 32767).astype(np.int16)
    out, frame = [], MIC_STEP * 8 // 2  # samples in 80 ms at the microphone
    played = frame * REPLY_RATE // 16000  # and in 80 ms of the reply
    for n in range(len(heard) // frame):
        for i in range(n * played, (n + 1) * played, REPLY_STEP // 2):
            canceller.played(reply[i:i + REPLY_STEP // 2].tobytes(), REPLY_RATE)
        out.append(canceller.clean(heard[n * frame:(n + 1) * frame].tobytes()))
    return np.frombuffer(b"".join(out), dtype=np.int16)


def test_the_real_canceller_takes_the_reply_out_and_leaves_a_person_in():
    reply = _voice(4.0, seed=2)
    silent = np.zeros(len(_at_mic_rate(reply)), dtype=np.int16)
    left = _run(reply, silent)[-16000:]  # the last second, once it has found the echo
    # Resampled in pieces with a seam in each, the reply was only 28 dB down.
    assert _loudness(_at_mic_rate(reply)[-16000:]) - _loudness(left) > 35
    # Someone talking over the last second of it, with a voice's harmonics: noise as
    # alike the reply's as this stand-in's is taken for more of it, and kept down too.
    t = np.arange(len(silent)) / 16000
    person = np.round(1500 * (np.sin(2 * np.pi * 220 * t) + np.sin(2 * np.pi * 660 * t)))
    person[:-16000] = 0
    kept = _run(reply, person.astype(np.int16))[-16000:]
    assert abs(_loudness(kept) - _loudness(person[-16000:])) < 6
