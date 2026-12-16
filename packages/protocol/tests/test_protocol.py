import pytest
from protocol import Msg, decode, encode


def test_round_trip():
    assert decode(encode(Msg.SPEAK_START, rate=24000)) == (Msg.SPEAK_START, {"rate": 24000})
    assert decode(encode(Msg.WAKE)) == (Msg.WAKE, {})


@pytest.mark.parametrize("bad", ["", "nope", "[]", "{}", '{"type": "unknown"}'])
def test_rejects_garbage(bad):
    with pytest.raises(ValueError):
        decode(bad)
