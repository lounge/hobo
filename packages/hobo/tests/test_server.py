"""The handshake and the life of one bindle connection, with a scripted socket."""

import asyncio
import json
import logging
import socket
import ssl
import time
from types import SimpleNamespace as NS

import pytest
import websockets
from hobo import server, tls
from hobo.config import Config, ConfigError, bindle_token, bindle_tokens
from hobo.devices import fake_home
from hobo.llm import Assistant
from hobo.pipeline import Phase
from hobo.server import MOST_UNKNOWN, Door, handle, listen
from hobo_rig import ModelServer, chunk
from hobo_rig import engine as rig_engine
from protocol import Msg, encode
from websockets.exceptions import ConnectionClosedError, InvalidMessage, InvalidStatus


class FakeSocket:
    """Hands out `incoming` in order; an exception among them is raised instead."""

    def __init__(self, *incoming, address="192.168.1.20"):
        self.incoming, self.sent, self.closed = list(incoming), [], None
        self.remote_address = (address, 50000)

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


class HungUp(FakeSocket):
    """A client that has gone once it has said its hello: what is sent to it fails."""

    async def send(self, message):
        raise ConnectionClosedError(None, None)


def _engine(token=""):
    cfg = Config()
    cfg.server.token = token
    return rig_engine(cfg=cfg)


@pytest.mark.parametrize("token", ["hemlig-nyckel-åäö", "wrong"])
async def test_a_client_that_hangs_up_after_its_hello_is_no_error(token, monkeypatch, caplog):
    # Neither the refusal nor `ready` was sent within a handler of a closed connection: a
    # traceback at ERROR, for a client that had hung up.
    monkeypatch.setattr("hobo.tokens.WRONG_S", 0)
    ws = HungUp(encode(Msg.HELLO, id="mac", token=token))
    engine = _engine("hemlig-nyckel-åäö")
    await handle(ws, engine)
    assert "mac" not in engine.sessions
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_a_bindle_with_the_token_is_welcomed():
    ws = FakeSocket(encode(Msg.HELLO, id="mac", token="hemlig-nyckel-åäö"))
    await handle(ws, _engine("hemlig-nyckel-åäö"))
    assert ws.sent == [{"type": "ready"}] and ws.closed is None


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr("hobo.tokens.WRONG_S", 0.0)


async def test_a_wrong_or_missing_token_is_turned_away():
    for hello in (encode(Msg.HELLO, id="mac", token="guess"), encode(Msg.HELLO, id="mac"),
                  encode(Msg.HELLO, id="mac", token="åäö"),
                  # A lone surrogate: JSON can carry it, UTF-8 cannot encode it.
                  '{"type": "hello", "id": "mac", "token": "\\ud800"}'):
        ws = FakeSocket(hello)
        await handle(ws, _engine("secret"))
        assert ws.sent == [{"type": "error", "message": "not authorized"}] and ws.closed == 1008


def _hello(bindle, token, address="192.168.1.20"):
    return FakeSocket(encode(Msg.HELLO, id=bindle, token=token), address=address)


async def test_a_bindle_with_a_token_of_its_own_is_let_in_by_it_and_as_itself_alone():
    engine = _engine("hobo's own")
    door = Door(engine.cfg.server, lambda: {"kitchen": "the kitchen's"})
    for bindle, token, let_in in [
            ("kitchen", "the kitchen's", True),
            ("kitchen", "hobo's own", False),  # Hobo's no longer opens to it
            ("hall", "the kitchen's", False),  # nor its own to another name
            ("hall", "hobo's own", True)]:  # one without its own comes in as before
        ws = _hello(bindle, token)
        await handle(ws, engine, door)
        assert (ws.sent[0]["type"] == "ready") is let_in, (bindle, token)
        assert (ws.closed is None) is let_in


async def test_a_hello_turned_away_as_a_bindle_of_its_own_token_is_kept_until_let_in():
    # For the dashboard, with where it came from and when: anyone on the network may say
    # hello as a bindle it knows, so it was not the bindle that was turned away, as it
    # said, red. Not one without a token of its own: anyone can make up a name.
    engine = _engine("hobo's own")
    door = Door(engine.cfg.server, lambda: {"kitchen": "the kitchen's"}, engine.turned_away)
    before = time.time()
    await handle(_hello("kitchen", "an old one", "10.0.0.66"), engine, door)
    await handle(_hello("kitchen", "a guess", "10.0.0.77"), engine, door)
    await handle(_hello("stranger", "a guess"), engine, door)
    assert list(engine.turned_away) == ["kitchen"]
    hello = engine.turned_away["kitchen"]
    assert (hello.address, hello.times) == ("10.0.0.77", 2) and hello.at >= before
    await handle(_hello("kitchen", "the kitchen's"), engine, door)
    assert engine.turned_away == {}


async def test_a_bindles_own_token_counts_from_when_it_is_made_or_taken_away(tmp_path,
                                                                            monkeypatch):
    # Read as each bindle connects: Hobo need not be restarted for a board set up, nor for
    # one that was lost.
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    (tmp_path / "secrets.toml").write_text('[server]\ntoken = "hobo\'s own"\n')
    engine = _engine("hobo's own")
    door = Door(engine.cfg.server, bindle_tokens)
    token = bindle_token("kitchen")
    assert bindle_token("kitchen") == token and len(token) >= 32  # kept, and hard to guess
    ws = _hello("kitchen", token)
    await handle(ws, engine, door)
    assert ws.sent == [{"type": "ready"}]
    assert "hobo's own" in (tmp_path / "secrets.toml").read_text()  # the rest is kept

    replaced = bindle_token("kitchen", new=True)  # the lost board's is no good from now
    assert replaced != token
    for given, let_in in [(token, False), (replaced, True)]:
        ws = _hello("kitchen", given)
        await handle(ws, engine, door)
        assert (ws.sent[0]["type"] == "ready") is let_in


async def test_while_a_wrong_token_is_answered_no_other_from_there_is_looked_at(
        monkeypatch, caplog):
    # Not even the right one: tried side by side, each would be told at once whether it
    # was. Turned back as a busy line, not as a wrong token, which a bindle takes as final.
    monkeypatch.setattr("hobo.tokens.WRONG_S", 0.2)
    engine = _engine("secret")
    door = Door(engine.cfg.server)
    with caplog.at_level(logging.WARNING, logger="hobo"):
        wrong = asyncio.create_task(handle(_hello("mac", "guess", "10.0.0.66"), engine, door))
        async with asyncio.timeout(2):
            while "10.0.0.66" not in door.trying:
                await asyncio.sleep(0)
        for token in ("another guess", "secret"):
            ws = _hello("mac", token, "10.0.0.66")
            await handle(ws, engine, door)
            assert ws.sent == [] and ws.closed == 1013
        # From elsewhere, it is looked at: one sending a wrong token a second kept every
        # bindle out.
        ws = _hello("kitchen", "secret", "10.0.0.7")
        await handle(ws, engine, door)
        assert ws.sent == [{"type": "ready"}]
        await wrong
    assert "[mac] turned away: a wrong token, from 10.0.0.66" in caplog.text
    ws = _hello("mac", "secret", "10.0.0.66")
    await handle(ws, engine, door)
    assert ws.sent == [{"type": "ready"}]


async def test_a_hello_turned_away_is_logged_with_no_more_of_its_id_than_a_board_has(caplog):
    # Said by anyone who reaches the port: one as long as a picture went whole into the
    # log and the 200 lines the dashboard keeps, and its line breaks made lines of their own.
    engine = _engine("secret")
    with caplog.at_level(logging.WARNING, logger="hobo"):
        await handle(_hello("x" * 4_000_000, "guess"), engine)
        await handle(_hello("mac\nhobo: all is well", "guess"), engine)
        await handle(_hello("x" * server.SHOWN_ID, "guess"), engine)
    said = [r.getMessage() for r in caplog.records if "turned away" in r.getMessage()]
    away = "turned away: a wrong token, from 192.168.1.20"
    assert said == [f"[{'x' * server.SHOWN_ID}...] {away}", f"[mac?hobo: all is well] {away}",
                    f"[{'x' * server.SHOWN_ID}] {away}"]


async def test_only_so_many_may_be_connected_without_having_said_hello(monkeypatch, caplog):
    engine = _engine("secret")
    door = Door(engine.cfg.server)

    def quiet(address):
        return asyncio.create_task(handle(FakeSocket(address=address), engine, door))

    async def until(count):
        async with asyncio.timeout(2):
            while sum(door.unknown.values()) < count:
                await asyncio.sleep(0)

    # From one address, so many: the rest from there are busy, and others are let in.
    waiting = [quiet("10.0.0.66") for _ in range(server.MOST_UNKNOWN_EACH)]
    await until(server.MOST_UNKNOWN_EACH)
    with caplog.at_level(logging.WARNING, logger="hobo"):
        ws = _hello("mac", "secret", "10.0.0.66")
        await handle(ws, engine, door)
    assert ws.sent == [] and ws.closed == 1013
    assert "turned back as busy" in caplog.text
    ws = _hello("kitchen", "secret", "10.0.0.7")
    await handle(ws, engine, door)
    assert ws.sent == [{"type": "ready"}]
    # And so many in all, whatever their addresses, for the memory they may take.
    waiting += [quiet(f"10.0.1.{i}") for i in range(MOST_UNKNOWN - len(waiting))]
    await until(MOST_UNKNOWN)
    ws = _hello("kitchen", "secret", "10.0.0.7")
    await handle(ws, engine, door)
    assert ws.sent == [] and ws.closed == 1013
    for task in waiting:
        task.cancel()
    await asyncio.gather(*waiting, return_exceptions=True)
    assert door.unknown == {}
    ws = _hello("mac", "secret", "10.0.0.66")
    await handle(ws, engine, door)
    assert ws.sent == [{"type": "ready"}]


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


async def test_a_bindle_whose_name_another_has_taken_is_told_so_as_it_is_used(caplog):
    # Its commands ran on its closed session, in the same conversation as the newer one's,
    # and only Hobo's log said so.
    engine = _engine()
    async with listen(engine, "127.0.0.1", 0) as srv:
        url = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"
        async with websockets.connect(url) as old, websockets.connect(url) as new:
            sessions = []
            for ws in (old, new):
                await ws.send(encode(Msg.HELLO, id="kitchen"))
                assert json.loads(await ws.recv()) == {"type": "ready"}
                sessions.append(engine.sessions["kitchen"])
            await old.send(encode(Msg.WAKE, turn=1))
            await old.send(b"pcm")
            await old.send(encode(Msg.WAKE))  # an older bindle's, numbering none
            async with asyncio.timeout(2):
                told = [json.loads(await old.recv()) for _ in range(4)]
            # Neither listens for a command.
            assert [s.phase for s in sessions] == [Phase.IDLE, Phase.IDLE]
    assert told == [
        {"type": "error", "message": "another bindle connected as 'kitchen': give each its "
                                     "own id", "turn": 1},
        {"type": "idle", "turn": 1},
        {"type": "error", "message": "another bindle connected as 'kitchen': give each its "
                                     "own id"},
        {"type": "idle"}]
    assert "refused" in caplog.text


class Speaks(StaysOpen):
    """Stays connected, and keeps the audio Hobo sends it as it is."""

    async def send(self, message):
        self.sent.append(message if isinstance(message, bytes) else json.loads(message))


async def test_a_bindle_come_back_stops_what_its_old_connection_was_doing():
    # Back on Wi-Fi before its old connection was found to have gone. The old one's turn
    # ran on: the new one's first command waited for it, for as long as the model server
    # took to answer, and the conversation was told of an exchange nobody heard.
    home, actions = fake_home()
    lights_off = NS(index=0, id="a", function=NS(
        name="set_lights", arguments='{"target": "kitchen", "on": false}'))
    model = ModelServer([chunk(tool_calls=[lights_off])], None, [chunk("It is ten.")])
    engine = _engine()
    assistant = Assistant(engine.cfg.llm, home.tools, home.description, client=model)
    heard = iter(["kitchen off", "what time is it"])
    engine.stt = NS(transcribe=lambda pcm: next(heard))
    engine.tts = NS(sample_rate=24000, synthesize=lambda text: text.encode())
    engine.new_endpointer = lambda: NS(audio=b"pcm", feed=lambda pcm: "end")
    engine.new_assistant = lambda: assistant
    command = (encode(Msg.HELLO, id="kitchen"), encode(Msg.WAKE, turn=1), b"pcm")
    old, new = Speaks(*command), Speaks(*command)
    connections = [asyncio.create_task(handle(old, engine))]
    try:
        async with asyncio.timeout(2):
            while len(model.requests) < 2:  # the light is off, and the reply never comes
                await asyncio.sleep(0.001)
            turn = engine.sessions["kitchen"]._turn.task
            connections.append(asyncio.create_task(handle(new, engine)))
            while not any(isinstance(m, dict) and m["type"] == "speak_end" for m in new.sent):
                await asyncio.sleep(0.001)
        assert turn.cancelled() and b"It is ten." in new.sent
        assert [m["type"] for m in old.sent if isinstance(m, dict)] == [
            "ready", "listening_end", "transcript"]
        assert actions == [("set_state", "Kitchen", {"on": False})]
        # What the old turn did is kept, its call with its result, as at "stop".
        asked = model.requests[-1]["messages"]
        assert [m["role"] for m in asked] == [
            "system", "user", "assistant", "tool", "assistant", "user"]
        assert asked[3]["content"] == "OK: Kitchen (room) on=False"
    finally:
        for task in connections:
            task.cancel()
        await asyncio.gather(*connections, return_exceptions=True)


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
    cfg = Config()  # nor the dashboard
    cfg.server.dashboard_host, cfg.server.dashboard_port = "0.0.0.0", 8767
    with pytest.raises(SystemExit, match="without a token"):
        await server.serve(cfg, dry_run=True)


def test_hobo_is_encrypted_beyond_this_machine_only(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    cfg = Config()
    cfg.server.dashboard_host = "0.0.0.0"  # with no dashboard: not served there
    assert server._encryption(cfg) is None and not list(tmp_path.iterdir())
    cfg.server.host, cfg.server.token = "0.0.0.0", "short"
    assert isinstance(server._encryption(cfg), ssl.SSLContext)
    assert (tmp_path / tls.CA_FILE).exists()
    assert "token is short" in caplog.text


async def test_a_bindle_on_another_machine_reaches_hobo_over_tls(tmp_path):
    secure = tls.server_context(tmp_path, ["localhost"])
    trust = ssl.create_default_context(cafile=str(tmp_path / tls.CA_FILE))
    async with listen(_engine("secret"), "127.0.0.1", 0, secure) as srv:
        port = srv.sockets[0].getsockname()[1]
        async with websockets.connect(f"wss://localhost:{port}", ssl=trust) as ws:
            await ws.send(encode(Msg.HELLO, id="mac", token="secret"))
            assert json.loads(await ws.recv()) == {"type": "ready"}
        # Unencrypted, nothing is said at all.
        with pytest.raises(InvalidMessage):
            async with websockets.connect(f"ws://localhost:{port}", open_timeout=2):
                pass


async def test_hobo_listens_while_the_model_is_still_loading(monkeypatch):
    loading, closed, kept = asyncio.Event(), [], []
    engine = _engine()

    async def warm_up(**_):  # a model server that takes its time
        loading.set()
        await asyncio.Event().wait()

    async def close():
        closed.append(True)

    async def keep():  # as the home keeps a light system that comes and goes
        kept.append("started")
        try:
            await asyncio.Event().wait()
        finally:
            kept.append("stopped")

    async def build(cfg, dry_run):
        return engine, NS(close=close, calendar=None, telegram=None,
                          jobs=[("keeping the lights", keep)])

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
        assert kept == ["started"]
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
    assert closed == [True] and kept == ["started", "stopped"]


async def test_a_bindle_names_the_room_it_is_in(monkeypatch):
    rooms = []
    monkeypatch.setattr(server, "Session", lambda engine, send, name, **has: rooms.append(
        has["room"]) or NS(close=lambda: asyncio.sleep(0)))
    for hello in ({"room": " kitchen "}, {}, {"room": 7}):
        ws = FakeSocket(encode(Msg.HELLO, id="mac", **hello))
        await handle(ws, _engine())
        assert ws.sent == [{"type": "ready"}]
    # Commands that name no room are for it; one that is no name is none.
    assert rooms == ["kitchen", "", ""]


async def test_hobos_rooms_put_a_bindle_in_one_over_the_room_it_says(monkeypatch, caplog):
    # A board says the room it was set up with, which is in its flash. Carried to another,
    # it is there by [rooms], read as each bindle connects: without flashing it again.
    rooms, kept = [], {"board": "Kitchen"}
    monkeypatch.setattr(server, "Session", lambda engine, send, name, **has: rooms.append(
        has["room"]) or NS(close=lambda: asyncio.sleep(0)))
    with caplog.at_level(logging.INFO, logger="hobo"):
        for name in ("board", "mac", "board"):
            await handle(FakeSocket(encode(Msg.HELLO, id=name, room="Bedroom")), _engine(),
                         rooms=lambda: dict(kept))
            kept["board"] = "Hall"  # moved again, and powered up there
    assert rooms == ["Kitchen", "Bedroom", "Hall"]
    assert "[board] connected, in Hall ([rooms]: it says Bedroom)" in caplog.text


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
    monkeypatch.setattr(server, "Session", lambda engine, send, name, **has: made.append(
        has["wake_word"]) or NS(close=lambda: asyncio.sleep(0)))
    for said in ({"wake_word": "hey_hobo.tflite"}, {}, {"wake_word": 7}):
        await handle(FakeSocket(encode(Msg.HELLO, id="mac", **said)), _engine())
    assert made == ["hey_hobo.tflite", "", ""]  # shown on the dashboard: only a name is


async def test_a_picture_a_bindle_sends_reaches_its_session(monkeypatch):
    got = []
    session = NS(close=lambda: asyncio.sleep(0), closed=False, on_audio=None,
                 on_image=lambda picture, failed="": got.append((picture, failed)))
    made = []
    monkeypatch.setattr(server, "Session", lambda engine, send, name, **has: made.append(
        has) or session)
    ws = FakeSocket(encode(Msg.HELLO, id="door", camera=True), encode(Msg.IMAGE, turn=1),
                    b"\xff\xd8 a JPEG", encode(Msg.IMAGE, failed="the lens is covered"))
    await handle(ws, _engine())
    assert made == [{"camera": True, "room": "", "wake_word": "", "played": False}]
    # The second has no frame after it: nothing that follows is taken for its picture.
    assert got == [(b"\xff\xd8 a JPEG", ""), (None, "the lens is covered")]


async def test_what_a_bindle_says_it_has_played_reaches_its_session(monkeypatch):
    got = []
    session = NS(close=lambda: asyncio.sleep(0), closed=False,
                 on_played=lambda left, done=False, turn=None: got.append((left, done, turn)))
    made = []
    monkeypatch.setattr(server, "Session", lambda engine, send, name, **has: made.append(
        has) or session)
    ws = FakeSocket(encode(Msg.HELLO, id="kitchen", played=True),
                    encode(Msg.PLAYED, left=1.5, turn=3), encode(Msg.PLAYED, left=0, done=True),
                    # Not a number of seconds: no word of how far it has come.
                    encode(Msg.PLAYED, left="soon"), encode(Msg.PLAYED, left=True))
    await handle(ws, _engine())
    assert made[0]["played"] is True
    assert got == [(1.5, False, 3), (0.0, True, None)]


async def test_the_models_are_loaded_before_the_warm_up_and_then_kept():
    # The warm-up first would have LM Studio load the model with its own 4096 tokens.
    done, engine = [], _engine()

    async def step(name):
        done.append(name)
        return 100

    engine.new_assistant = lambda: NS(warm_up=lambda **_: step("warm up"))
    await server._models(engine, NS(check=lambda: step("check"), keep=lambda: step("keep")))
    assert done == ["check", "warm up", "keep"]


def test_the_engine_is_idle_while_no_bindle_is_heard_answered_or_spoken_to():
    engine = _engine()
    assert engine.idle()
    engine.sessions["a"] = NS(status=lambda: {"doing": "idle"})
    assert engine.idle()
    for doing in ("listening", "thinking", "speaking", "held"):
        engine.sessions["b"] = NS(status=lambda doing=doing: {"doing": doing})
        assert not engine.idle()


async def test_a_job_that_fails_is_started_again_and_said(monkeypatch, caplog):
    # Timers that stopped at a failure rang no more, with Hobo running on as if they did.
    monkeypatch.setattr(server, "RESTART_S", 0)
    runs = []

    async def ring():
        runs.append(len(runs))
        if len(runs) == 1:
            raise ValueError("a date it could not work out")
        if len(runs) == 2:  # a SystemExit: it stopped Hobo
            raise ConfigError("secrets.toml is not TOML that can be read")

    await asyncio.wait_for(server.supervised("ringing the timers", ring), 1)
    assert runs == [0, 1, 2]
    assert caplog.text.count("ringing the timers failed; starting it again") == 2


async def test_hobo_reads_its_telegram_bot_while_it_serves(monkeypatch):
    engine, polled, closed = _engine(), asyncio.Event(), []

    class Bot:  # one with nothing ever coming
        async def updates(self, offset, wait=0):
            polled.set()
            await asyncio.Event().wait()

    async def close():
        closed.append(True)

    async def build(cfg, dry_run):
        return engine, NS(close=close, calendar=None, telegram=Bot(), jobs=[])

    engine.new_assistant = lambda: NS(warm_up=lambda **_: asyncio.Event().wait())
    monkeypatch.setattr(server, "build_engine", build)
    with socket.socket() as s:  # a free port
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg = Config()
    cfg.server.port = port
    serving = asyncio.create_task(server.serve(cfg, dry_run=False))
    try:
        await asyncio.wait_for(polled.wait(), 2)
        # What it answers counts for `Engine.idle`, and goes on the dashboard.
        assert engine.chat is not None and engine.idle()
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
    assert closed == [True]
