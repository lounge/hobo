"""The handshake and the life of one bindle connection, with a scripted socket."""

import asyncio
import json
import socket
from types import SimpleNamespace as NS

import pytest
import websockets
from hobo import server
from hobo.config import Config
from hobo.pipeline import Engine
from hobo.server import handle, listen
from protocol import Msg, encode
from websockets.exceptions import ConnectionClosedError, InvalidStatus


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


async def test_a_bindle_with_the_token_is_welcomed():
    ws = FakeSocket(encode(Msg.HELLO, id="mac", token="hemlig-nyckel-åäö"))
    await handle(ws, _engine("hemlig-nyckel-åäö"))
    assert ws.sent == [{"type": "ready"}] and ws.closed is None


async def test_a_wrong_or_missing_token_is_turned_away():
    for hello in (encode(Msg.HELLO, id="mac", token="guess"), encode(Msg.HELLO, id="mac"),
                  encode(Msg.HELLO, id="mac", token="åäö"),
                  # A lone surrogate: JSON can carry it, UTF-8 cannot encode it.
                  '{"type": "hello", "id": "mac", "token": "\\ud800"}'):
        ws = FakeSocket(hello)
        await handle(ws, _engine("secret"))
        assert ws.sent == [{"type": "error", "message": "not authorized"}] and ws.closed == 1008


async def test_anything_but_a_hello_first_is_turned_away():
    ws = FakeSocket(encode(Msg.WAKE))
    await handle(ws, _engine("secret"))
    assert ws.closed == 1008

    ws = FakeSocket("not json")
    await handle(ws, _engine())
    assert ws.closed == 1002 and ws.sent == []

    ws = FakeSocket(TimeoutError())  # said nothing in time
    await handle(ws, _engine())
    assert ws.closed == 1002


async def test_a_bindle_that_vanishes_is_not_an_error():
    gone = ConnectionClosedError(None, None)
    await handle(FakeSocket(gone), _engine())  # before saying hello
    ws = FakeSocket(encode(Msg.HELLO, id="mac"), encode(Msg.WAKE), gone)  # in mid-conversation
    engine = _engine()
    engine.new_endpointer = lambda: NS(feed=lambda pcm: None)
    engine.new_assistant = lambda: NS(warm_up=lambda: asyncio.sleep(0))
    await handle(ws, engine)
    assert ws.sent == [{"type": "ready"}]


class StaysOpen(FakeSocket):
    """Stays connected once all is said, as a bindle does between commands."""

    async def __anext__(self):
        return await self.recv()


async def test_a_second_bindle_of_the_same_name_is_said_to_need_its_own(caplog):
    engine = _engine()
    first = asyncio.create_task(handle(StaysOpen(encode(Msg.HELLO, id="mac")), engine))
    async with asyncio.timeout(2):
        while "mac" not in engine.sessions:
            await asyncio.sleep(0)
    earlier = engine.sessions["mac"]
    with caplog.at_level("WARNING"):
        second = asyncio.create_task(handle(StaysOpen(encode(Msg.HELLO, id="mac")), engine))
        async with asyncio.timeout(2):
            while engine.sessions["mac"] is earlier:
                await asyncio.sleep(0)
    assert "give each its own `id`" in caplog.text
    for task in (first, second):
        task.cancel()
    await asyncio.gather(first, second, return_exceptions=True)


async def test_the_picture_after_an_image_message_is_not_taken_for_audio():
    fed = []
    engine = _engine()
    engine.new_endpointer = lambda: NS(feed=fed.append)  # never says the command ended
    engine.new_assistant = lambda: NS(warm_up=lambda: asyncio.sleep(0))
    ws = FakeSocket(encode(Msg.HELLO, id="door"), encode(Msg.WAKE), encode(Msg.IMAGE),
                    b"\xff\xd8 a JPEG", b"pcm")
    await handle(ws, engine)
    assert fed == [b"pcm"]


async def test_a_browser_is_turned_away_but_a_bindle_is_not():
    # Any web page can open a WebSocket to this machine, and a browser always says
    # which page it is from; a bindle sends no Origin header. No token on 127.0.0.1.
    async with listen(_engine(), "127.0.0.1", 0) as srv:
        url = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"
        with pytest.raises(InvalidStatus) as refused:
            async with websockets.connect(url, origin="https://example.com"):
                pass
        assert refused.value.response.status_code == 403
        async with websockets.connect(url) as ws:
            await ws.send(encode(Msg.HELLO, id="mac"))
            assert json.loads(await ws.recv()) == {"type": "ready"}


async def test_hobo_will_not_listen_on_the_network_without_a_token(monkeypatch):
    async def never(cfg, dry_run):
        raise AssertionError("got as far as loading the models")

    monkeypatch.setattr(server, "build_engine", never)
    cfg = Config()
    cfg.server.host = "0.0.0.0"
    with pytest.raises(SystemExit, match="without a token"):
        await server.serve(cfg, dry_run=True)


async def test_hobo_listens_while_the_model_is_still_loading(monkeypatch):
    loading, closed = asyncio.Event(), []
    engine = _engine()

    async def warm_up():  # a model server that takes its time
        loading.set()
        await asyncio.Event().wait()

    async def close():
        closed.append(True)

    async def build(cfg, dry_run):
        return engine, NS(close=close)

    engine.new_assistant = lambda: NS(warm_up=warm_up)
    monkeypatch.setattr(server, "build_engine", build)
    with socket.socket() as s:  # a free port
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg = Config()
    cfg.server.port = port
    serving = asyncio.create_task(server.serve(cfg, dry_run=True))
    try:
        await asyncio.wait_for(loading.wait(), 2)
        async with websockets.connect(f"ws://127.0.0.1:{port}", open_timeout=2) as ws:
            await ws.send(encode(Msg.HELLO, id="mac"))
            assert json.loads(await asyncio.wait_for(ws.recv(), 2)) == {"type": "ready"}
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
    assert closed == [True]


async def test_a_bindle_that_asks_has_its_replies_spoken_in_its_room(monkeypatch, caplog):
    sessions, rooms = [], []
    monkeypatch.setattr(server, "Session", lambda engine, send, name, voice, **has: (
        sessions.append(voice), rooms.append(has["room"])) and NS(close=lambda: asyncio.sleep(0)))
    kitchen = NS(name="Kitchen")

    async def room(name):
        return kitchen if name == "kitchen" else None

    engine = _engine()
    engine.voice = NS(room=room)
    for hello in ({"room": "kitchen", "speak_in_room": True},
                  {"room": "kitchen"},  # it is in the kitchen, and speaks for itself
                  {"room": "garage", "speak_in_room": True}, {},
                  {"room": 7, "speak_in_room": True}):
        ws = FakeSocket(encode(Msg.HELLO, id="mac", **hello))
        await handle(ws, engine)
        assert ws.sent == [{"type": "ready"}]  # served either way: the bindle can speak
    assert sessions == [kitchen, None, None, None, None]
    # Whoever speaks, the session knows the room: commands that name none are for it.
    assert rooms == ["kitchen", "kitchen", "garage", "", ""]
    assert "has not said which" in caplog.text  # the one whose room was no name

    # A pretend home, or one without Sonos: said in the log, and the bindle speaks.
    ws = FakeSocket(encode(Msg.HELLO, id="mac", room="kitchen", speak_in_room=True))
    await handle(ws, _engine())
    assert ws.sent == [{"type": "ready"}] and sessions[-1] is None
    assert "there are no Sonos speakers" in caplog.text


async def test_hobo_knows_which_bindles_are_connected_and_rings_what_waited_for_one():
    engine = _engine()
    engine.timers = NS(retries=0)
    engine.timers.retry = lambda: setattr(engine.timers, "retries", engine.timers.retries + 1)
    seen = []

    class Socket(FakeSocket):
        async def recv(self):
            seen.append(dict(engine.sessions))
            return await super().recv()

    ws = Socket(encode(Msg.HELLO, id="kitchen"), encode(Msg.TRANSCRIPT))
    await handle(ws, engine)
    assert seen[0] == {} and list(seen[-1]) == ["kitchen"]  # from `ready` on
    assert engine.sessions == {} and engine.timers.retries == 1


async def test_a_bindle_says_which_model_it_wakes_with(monkeypatch):
    made = []
    monkeypatch.setattr(server, "Session", lambda engine, send, name, voice, **has: made.append(
        has["wake_word"]) or NS(close=lambda: asyncio.sleep(0)))
    for said in ({"wake_word": "hey_hobo.tflite"}, {}, {"wake_word": 7}):
        await handle(FakeSocket(encode(Msg.HELLO, id="mac", **said)), _engine())
    assert made == ["hey_hobo.tflite", "", ""]  # shown on the dashboard: only a name is


async def test_a_picture_a_bindle_sends_reaches_its_session(monkeypatch):
    got = []
    session = NS(close=lambda: asyncio.sleep(0), on_audio=None,
                 on_image=lambda picture, failed="": got.append((picture, failed)))
    made = []
    monkeypatch.setattr(server, "Session", lambda engine, send, name, voice, **has: made.append(
        has) or session)
    ws = FakeSocket(encode(Msg.HELLO, id="door", camera=True), encode(Msg.IMAGE, turn=1),
                    b"\xff\xd8 a JPEG", encode(Msg.IMAGE, failed="the lens is covered"))
    await handle(ws, _engine())
    assert made == [{"camera": True, "room": "", "wake_word": ""}]
    # The second has no frame after it: nothing that follows is taken for its picture.
    assert got == [(b"\xff\xd8 a JPEG", ""), (None, "the lens is covered")]
