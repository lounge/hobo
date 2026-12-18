import pytest
from protocol import Msg, decode, encode


def test_a_message_reads_back_as_it_was_written():
    assert decode(encode(Msg.SPEAK_START, rate=24000)) == (Msg.SPEAK_START, {"rate": 24000})
    assert decode(encode(Msg.WAKE)) == (Msg.WAKE, {})
    assert decode(encode(Msg.WAKE, turn=3, follow_up=True)) == (
        Msg.WAKE, {"turn": 3, "follow_up": True})


@pytest.mark.parametrize("bad", ["", "nope", "[]", "{}", '{"type": "unknown"}'])
def test_what_is_not_a_message_is_refused(bad):
    with pytest.raises(ValueError):
        decode(bad)
