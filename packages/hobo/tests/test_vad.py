from hobo.config import VADConfig
from hobo.vad import Endpointer

CHUNK = 1024  # 512 samples = 32 ms
SPEECH, QUIET = b"\x01\x00" * 512, b"\x00\x00" * 512


def _endpointer(**cfg):
    return Endpointer(VADConfig(**cfg), lambda chunk: 1.0 if chunk == SPEECH else 0.0, CHUNK)


def _feed(ep, *chunks):
    for i, chunk in enumerate(chunks):
        if (result := ep.feed(chunk)) is not None:
            return result, i
    return None, len(chunks)


def test_ends_after_silence_following_speech():
    ep = _endpointer(end_silence_ms=400)
    result, at = _feed(ep, *[QUIET] * 5, *[SPEECH] * 20, *[QUIET] * 30)
    assert result == "end"
    assert at == 5 + 20 + 12  # 13 quiet chunks of 32 ms is the first to reach 400 ms


def test_short_pause_does_not_end_the_command():
    ep = _endpointer(end_silence_ms=400)
    result, _ = _feed(ep, *[SPEECH] * 10, *[QUIET] * 8, *[SPEECH] * 10)
    assert result is None


def test_the_quiet_that_ends_it_can_be_made_longer_while_someone_talks():
    ep = _endpointer(end_silence_ms=400)
    assert _feed(ep, *[SPEECH] * 10, *[QUIET] * 8) == (None, 18)
    ep.end_silence_ms = 800  # they are to be heard out
    assert _feed(ep, *[QUIET] * 10, *[SPEECH] * 10) == (None, 20)  # 576 ms: a pause
    result, at = _feed(ep, *[QUIET] * 30)
    assert result == "end" and at == 24  # the 25th quiet chunk of 32 ms reaches 800 ms


def test_times_out_when_nothing_is_said():
    ep = _endpointer(no_speech_timeout_s=1.0)
    assert _feed(ep, *[QUIET] * 100)[0] == "timeout"


def test_how_long_it_waits_for_speech_can_be_made_shorter():
    ep = _endpointer(no_speech_timeout_s=4.0)
    ep.no_speech_ms = 1000  # nobody said the wake word
    assert _feed(ep, *[QUIET] * 100) == ("timeout", 31)  # the 32nd chunk of 32 ms


def test_a_click_is_not_speech():
    ep = _endpointer(no_speech_timeout_s=1.0)
    assert _feed(ep, SPEECH, *[QUIET] * 100)[0] == "timeout"


def test_long_leading_silence_is_trimmed():
    ep = _endpointer()
    _feed(ep, *[QUIET] * 60, *[SPEECH] * 10)
    assert len(ep.audio) < 25 * CHUNK


def test_handles_frames_that_are_not_chunk_sized():
    ep = _endpointer(end_silence_ms=400)
    stream = SPEECH * 10 + QUIET * 20
    result = None
    for i in range(0, len(stream), 2560):  # 80 ms frames, as the bindle sends
        result = result or ep.feed(stream[i:i + 2560])
    assert result == "end"


def test_a_command_that_never_pauses_is_cut_off():
    ep = _endpointer(max_seconds=1.0)
    result, at = _feed(ep, *[SPEECH] * 100)
    assert result == "end" and at == 31  # 32 chunks of 32 ms pass the one second


def test_a_command_has_its_whole_length_however_late_it_begins():
    ep = _endpointer(max_seconds=1.0, no_speech_timeout_s=4.0)
    result, at = _feed(ep, *[QUIET] * 100, *[SPEECH] * 100)  # begun after 3.2 s
    assert result == "end" and at == 100 + 31
