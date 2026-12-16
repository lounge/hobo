"""The handshake and the life of one satellite connection, with a scripted socket."""

import asyncio
import json
from types import SimpleNamespace as NS

from brain.config import Config
from brain.pipeline import Engine
from brain.server import handle
from protocol import Msg, encode
from websockets.exceptions import ConnectionClosedError


class FakeSocket:
    """Hands out `incoming` in order; an exception among them is raised instead."""

    def __init__(self, *incoming):
        self.incoming, self.sent, self.closed = list(incoming), [], None

    async def recv(self):
        if not self.incoming:
            await asyncio.Event().wait()  # nothing more is said
        message = self.incoming.pop(0)
        if isinstance(message, BaseException):
            raise message
        return message

    async def send(self, message):
        self.sent.append(json.loads(message))

    async def close(self, code, reason):
        self.closed = code

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.incoming:
            raise StopAsyncIteration
        return await self.recv()


def _engine(token=""):
    cfg = Config()
    cfg.server.token = token
    return Engine(cfg=cfg, stt=NS(), tts=NS(), new_endpointer=lambda: None,
                  new_assistant=lambda: NS())


async def test_a_satellite_with_the_token_is_welcomed():
    ws = FakeSocket(encode(Msg.HELLO, id="mac", token="hemlig-nyckel-åäö"))
    await handle(ws, _engine("hemlig-nyckel-åäö"))
    assert ws.sent == [{"type": "ready"}] and ws.closed is None


async def test_a_wrong_or_missing_token_is_turned_away():
    for hello in (encode(Msg.HELLO, id="mac", token="guess"), encode(Msg.HELLO, id="mac"),
                  encode(Msg.HELLO, id="mac", token="åäö")):
        ws = FakeSocket(hello)
        await handle(ws, _engine("secret"))
        assert ws.sent == [{"type": "error", "message": "not authorized"}] and ws.closed == 1008


async def test_anything_but_a_hello_first_is_turned_away(monkeypatch):
    ws = FakeSocket(encode(Msg.WAKE))
    await handle(ws, _engine("secret"))
    assert ws.closed == 1008

    ws = FakeSocket("not json")
    await handle(ws, _engine())
    assert ws.closed == 1002 and ws.sent == []

    ws = FakeSocket(TimeoutError())  # said nothing in time
    await handle(ws, _engine())
    assert ws.closed == 1002


async def test_a_satellite_that_vanishes_is_not_an_error():
    gone = ConnectionClosedError(None, None)
    await handle(FakeSocket(gone), _engine())  # before saying hello
    ws = FakeSocket(encode(Msg.HELLO, id="mac"), encode(Msg.WAKE), gone)  # in mid-conversation
    engine = _engine()
    engine.new_endpointer = lambda: NS(feed=lambda pcm: None)
    engine.new_assistant = lambda: NS(warm_up=lambda: asyncio.sleep(0))
    await handle(ws, engine)
    assert ws.sent == [{"type": "ready"}]
