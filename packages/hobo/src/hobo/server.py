"""Hobo's network front: one WebSocket per bindle."""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import ssl
import sys
import time
import weakref
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Any

from protocol import Msg, decode, encode
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from . import tls
from .config import (
    Config,
    ConfigError,
    ServerConfig,
    bindle_rooms,
    bindle_tokens,
    config_dir,
    load_config,
)
from .devices import Home, connect_home, fake_home
from .firmware import FETCHED_AT, Firmware
from .llm import Assistant, Thinking, new_client
from .lmstudio import Keeper
from .memory import MEMORY_FILE, Memory
from .pipeline import Engine, Session, TurnedAway
from .tls import beyond_this_machine
from .tokens import Trying, same_token, slowly

log = logging.getLogger("hobo")
# A token shorter than this is warned of when Hobo listens beyond this machine: anyone
# on the network may try one token after another.
SHORT_TOKEN = 16
# How many may be connected at once without having said hello: in all, and from any one
# address. Each may send a message as long as a picture (`listen`'s max_size) before it
# does: whoever reaches the port could fill Hobo's memory with them. Counted in all
# alone, a few connections that never said hello kept every bindle out.
MOST_UNKNOWN = 16
MOST_UNKNOWN_EACH = 2
# How often a door that is full says so in the log, at most.
FULL_SAID_EVERY_S = 60.0
# The most of a hello's `id` the log shows before the bindle is let in, as long as a
# board's can be (`board.MOST`): anyone who reaches the port may say one as long as a
# picture, which went whole into the log and the 200 lines the dashboard keeps.
SHOWN_ID = 63
# How long a connection has to become a WebSocket, and to close: websockets' own defaults.
OPENING_S = 10.0
# And one that fetches firmware, to take it all: it is sent as the answer to that opening,
# and a board, which writes 1.4 MB to its flash as it comes, had it cut off after 10 s.
FETCHING_S = 120.0
# Before a job that runs for as long as Hobo does is started again, once it has failed.
RESTART_S = 10.0


class Door:
    """Who is let in, for the connections of one server.

    A bindle with a token of its own (`[bindles]` in secrets.toml, `config.bindle_token`)
    is let in by it, and as itself alone. One without is let in by Hobo's (`[server]
    token`), or by anything if Hobo has none: it then listens on this machine alone. So a
    board that is lost gives away its own token, which can be taken back, and not Hobo's.

    A wrong token is answered slowly, and while it is, any other from the same address is
    turned back unread: as a busy line, not as a wrong token, which a bindle takes as
    final. Tokens tried side by side would each be told at once whether they were right.
    Not those from other addresses: turned back too, anyone on the network kept every
    bindle out with a wrong token a second, and nothing said so. Each wrong token is
    logged, with where it came from.

    A hello as a bindle with a token of its own that is turned away is kept in
    `turned_away`, with where it came from and when, until that bindle is let in, for the
    dashboard to show. Not as the bindle itself turned away, which the dashboard showed
    red: anyone on the network may say hello as one it knows. Nor a hello as one without:
    anyone can make up a name, and each would be kept."""

    def __init__(self, cfg: ServerConfig,
                 own_tokens: Callable[[], dict[str, str]] = dict,
                 turned_away: dict[str, TurnedAway] | None = None) -> None:
        self.cfg, self.own_tokens = cfg, own_tokens
        self.turned_away = {} if turned_away is None else turned_away
        # Connected, and not yet let in or turned away: by address, and in all.
        self.unknown: dict[str, int] = {}
        self.trying = Trying()  # the addresses whose wrong token is being answered
        self._full_said = -math.inf  # when it was last logged that the door was full

    def enter(self, address: str) -> bool:
        """Count in a connection from `address` that has not said hello yet, if there is
        room for it (see `MOST_UNKNOWN`); `leave` counts it out."""
        if (sum(self.unknown.values()) >= MOST_UNKNOWN
                or self.unknown.get(address, 0) >= MOST_UNKNOWN_EACH):
            if time.monotonic() - self._full_said >= FULL_SAID_EVERY_S:
                self._full_said = time.monotonic()
                log.warning("too many connections that have not said hello, the last from "
                            "%s: turned back as busy", address or "an unknown address")
            return False
        self.unknown[address] = self.unknown.get(address, 0) + 1
        return True

    def leave(self, address: str) -> None:
        self.unknown[address] -= 1
        if not self.unknown[address]:
            del self.unknown[address]

    def lets_in(self, bindle: str, given: str, address: str = "") -> bool:
        """Whether a hello as `bindle` with the token `given`, from `address`, is let in."""
        if own := self.own_tokens().get(bindle):
            if same_token(given, own):
                self.turned_away.pop(bindle, None)
                return True
            before = self.turned_away.get(bindle)
            self.turned_away[bindle] = TurnedAway(address, time.time(),
                                                  before.times + 1 if before else 1)
            return False
        token = str(self.cfg.token)
        return not token or same_token(given, token)


def _as_said(bindle: str) -> str:
    """A hello's `id`, as the log shows it before the bindle is let in: no longer than
    `SHOWN_ID`, and with no line breaks of its own, which made lines the log never had."""
    shown = "".join(c if c.isprintable() else "?" for c in bindle[:SHOWN_ID])
    return shown + "..." if len(bindle) > SHOWN_ID else shown


def _address(ws) -> str:
    """The address a connection comes from, as far as the socket says."""
    remote = getattr(ws, "remote_address", None)
    return str(remote[0]) if isinstance(remote, tuple) and remote else ""


async def _greeted(ws, door: Door, address: str) -> dict | None:
    """The bindle's hello, if it is let in; None once it has been told why not."""
    try:
        kind, hello = decode(await asyncio.wait_for(ws.recv(), 5))
    except ConnectionClosed:
        return None
    except (ValueError, TimeoutError):
        await ws.close(1002, "expected hello")
        return None
    if address in door.trying:
        await ws.close(1013, "busy: try again")
        return None
    bindle = str(hello.get("id", "bindle"))
    if kind is Msg.HELLO and door.lets_in(bindle, str(hello.get("token", "")), address):
        return hello
    if kind is Msg.HELLO:
        log.warning("[%s] turned away: a wrong token, from %s", _as_said(bindle),
                    address or "an unknown address")
        async with door.trying.held(address):
            await slowly()
    try:
        await ws.send(encode(Msg.ERROR, message="not authorized"))
        await ws.close(1008, "not authorized")
    except ConnectionClosed:
        pass  # gone before it was told why: a traceback at ERROR for nothing
    return None


async def handle(ws, engine: Engine, door: Door | None = None,
                 rooms: Callable[[], dict[str, str]] = dict) -> None:
    """Serve one bindle until it disconnects. `rooms`: the rooms Hobo puts bindles in, by
    their id, over the one each says ([rooms], `bindle_rooms`), read as each connects."""
    door = door or Door(engine.cfg.server)
    address = _address(ws)
    if not door.enter(address):
        await ws.close(1013, "busy: try again")
        return
    try:
        hello = await _greeted(ws, door, address)
    finally:
        door.leave(address)
    if hello is None:
        return

    name = str(hello.get("id", "bindle"))
    said = hello.get("room")
    said = said.strip() if isinstance(said, str) else ""
    room = rooms().get(name, said)
    wake_word = hello.get("wake_word")
    session = Session(engine, ws.send, name, camera=bool(hello.get("camera")), room=room,
                      wake_word=wake_word if isinstance(wake_word, str) else "",
                      played=hello.get("played") is True)
    try:
        await ws.send(encode(Msg.READY))
    except ConnectionClosed:  # as above: no traceback for a bindle that went at once
        log.info("[%s] went before it was told it was let in", name)
        return
    log.info("[%s] connected%s%s", name, f", in {room}" if room else "",
             f" ([rooms]: it says {said or 'none'})" if room != said else "")
    replaced = engine.sessions.get(name)
    if replaced is not None:
        # The newer is the one asked for pictures and given timers. Right for a bindle
        # come back before its old connection was found to have gone; for two of one
        # name it is whichever came last.
        log.warning("[%s] connected while a bindle of that name already was: if it is "
                    "another one, give each its own `id` under [bindle]", name)
    engine.sessions[name] = session
    if replaced is not None:
        # What the old one was doing is stopped, as a "stop" stops it, and what it still
        # had to say unasked goes to this one (`Session.close`). Its connection is left
        # open: two of one name, each closing the other's, would never stop coming back.
        await replaced.close()
    # Before any turn, as nothing else is under way: a board that takes it goes, and comes
    # back with it in a minute or so.
    runs, machine = hello.get("firmware"), hello.get("machine")
    update = engine.firmware.offer(name, runs, machine) if (
        engine.firmware and isinstance(runs, str) and isinstance(machine, str)) else None
    if update and engine.firmware:
        try:
            await ws.send(encode(Msg.UPDATE, path=update))
        except ConnectionClosed:
            engine.firmware.not_sent(update)  # it is told as it comes back
    elif engine.timers:
        engine.timers.retry()  # one that ran out with no bindle to say so is said now
    image_next = False  # the next binary frame is the picture an `image` announced
    try:
        async for message in ws:
            if session.closed:  # a newer connection of its name has taken its place
                await _replaced(ws, name, message)
                continue
            if isinstance(message, bytes):
                if image_next:
                    # Not audio, whatever the microphone stream is doing.
                    image_next = False
                    session.on_image(message)
                else:
                    await session.on_audio(message)
                continue
            try:
                kind, data = decode(message)
            except ValueError:
                continue
            if kind is Msg.WAKE:
                turn = data.get("turn")
                await session.on_wake(follow_up=bool(data.get("follow_up")),
                                      interrupted=bool(data.get("interrupted")),
                                      turn=turn if isinstance(turn, int) else None)
            elif kind is Msg.PLAYED:
                left, turn = data.get("left"), data.get("turn")
                if isinstance(left, int | float) and not isinstance(left, bool):
                    session.on_played(float(left), done=data.get("done") is True,
                                      turn=turn if isinstance(turn, int) else None)
            elif kind is Msg.IMAGE:
                if data.get("failed"):  # no picture follows
                    session.on_image(None, str(data["failed"]))
                else:
                    image_next = True
            elif kind is Msg.EVENT:
                log.info("[%s] event %s (not handled yet)", name, data)
    except ConnectionClosed:
        pass  # the bindle went away, however abruptly
    finally:
        if engine.sessions.get(name) is session:  # not if it has connected anew since
            del engine.sessions[name]
        await session.close()
        log.info("[%s] disconnected", name)


async def _replaced(ws, name: str, message: str | bytes) -> None:
    """Answer what comes on a connection whose place a newer one of its name has taken: a
    command is refused, saying why, as a turn that broke off (`error`, then `idle`), and the
    rest let pass. Its turns ran on its closed session, beside the new one's in the same
    conversation, unseen on the dashboard; only Hobo's log said there were two. Now that
    bindle's own log says what to do, and its lights that the turn failed."""
    if isinstance(message, bytes):
        return
    try:
        kind, data = decode(message)
    except ValueError:
        return
    if kind is not Msg.WAKE:
        return
    log.warning("[%s] a command on a connection a newer one of its name replaced: refused",
                name)
    turn = data.get("turn")
    fields = {"turn": turn} if isinstance(turn, int) else {}
    await ws.send(encode(Msg.ERROR, message=f"another bindle connected as {name!r}: give "
                                             "each its own id", **fields))
    await ws.send(encode(Msg.IDLE, **fields))


def home_assistant(cfg: Config, home: Home, client, memory: Memory,
                   thinking: Thinking) -> Assistant:
    """An assistant as Hobo makes one, for a bindle or for a timer's command: the home's
    tools, the conversation settings, and the memory and the `Thinking` they all share.
    `hobo-eval` makes its own here too, so that what it scores is what runs in the home:
    it had the default conversation settings, whatever config.toml said."""
    return Assistant(cfg.llm, home.tools, home.description, client=client,
                     conversation=cfg.conversation, memory=memory, thinking=thinking)


async def build_engine(cfg: Config, dry_run: bool = False):
    from .intercom import Intercom
    from .stt import WhisperSTT
    from .timers import TIMERS_FILE, Timers
    from .tts import KokoroTTS
    from .turns import TURNS_FILE, KeptTurns
    from .vad import silero_endpointer
    from .vision import Vision

    if dry_run:
        home, _ = fake_home()
    else:
        home = await connect_home(cfg)
    try:
        for note in home.notes:
            log.warning(note)
        # No lights and no speakers, nor a light system set up that may answer later.
        if not home.description and not home.lights:
            raise SystemExit("No devices available. Pair Hue or use --dry-run.")
        log.info("loading speech models...")
        stt, tts = await asyncio.gather(
            asyncio.to_thread(WhisperSTT, cfg.stt),
            asyncio.to_thread(KokoroTTS, cfg.tts, cfg.timers.clock),
        )
        # One client and one memory for all bindles. A pretend home remembers nothing.
        llm = new_client(cfg.llm)
        memory = Memory(None if dry_run else config_dir() / MEMORY_FILE)
        thinking = Thinking()  # and one model, which thinks first or does not
        # A pretend home comes with its own, which keep nothing. Only Hobo has timers:
        # `hobo-cli` is gone before one could run out.
        timers = home.timers
        if timers is None:
            timers = Timers(config_dir() / TIMERS_FILE)
            home.tools += timers.tools()
        timers.clock = cfg.timers.clock  # the pretend home's too
        timers.morning_summary = cfg.timers.morning_summary
        # Sight is Hobo's too: it takes a bindle with a camera. The pretend home's
        # stand-in, which sees the same thing every time, gives way to the real one.
        home.tools = [t for t in home.tools if t.name != "look"]
        vision = None
        if cfg.vision.model:
            vision = Vision(cfg.vision, llm, cfg.llm.extra_body)
            home.tools += vision.tools()
        if home.phone:  # what it sends a picture from is the camera Hobo looks through
            home.phone.pictures = vision.taken if vision else None
        # And the bindles to say things on: those connected, not the pretend home's.
        intercom = Intercom()
        home.tools = [t for t in home.tools if t.name != "announce"] + intercom.tools()
    except BaseException:
        await home.close()  # the caller never gets it to close
        raise
    # Every conversation there is, a bindle's or a timer's command's own, is given what
    # the home has when a light system or a speaker comes or goes (`Home.follow`). One
    # made later is made with it.
    talking: weakref.WeakSet[Assistant] = weakref.WeakSet()

    def new_assistant() -> Assistant:
        assistant = home_assistant(cfg, home, llm, memory, thinking)
        talking.add(assistant)
        return assistant

    def offer_anew() -> None:
        log.info("the home's tools or its description have changed: the model is told")
        for assistant in list(talking):
            assistant.offer(home.tools, home.description)
        engine.warm_anew()  # made before any change can come: nothing is awaited till then

    home.changed = offer_anew
    engine = Engine(
        cfg=cfg, stt=stt, tts=tts,
        new_endpointer=lambda: silero_endpointer(cfg.vad),
        new_assistant=new_assistant,
        thinking=thinking,
        timers=timers,
        vision=vision,
        intercom=intercom,
        firmware=Firmware(),
    )
    # What the dashboard shows of the last turns outlives a restart. Not a pretend
    # home's, which would be mixed in with the real one's, and not without a
    # dashboard: nothing else reads them, and they are what was said in the home.
    if cfg.server.dashboard_port and not dry_run:
        engine.turns = KeptTurns(config_dir() / TURNS_FILE)
    return engine, home


def listen(engine: Engine, host: str, port: int, secure: ssl.SSLContext | None = None,
           own_tokens: Callable[[], dict[str, str]] = dict,
           rooms: Callable[[], dict[str, str]] = dict):
    """The WebSocket server, to use as `async with`; over TLS if given a context.
    `own_tokens`: the bindles' own tokens (see `Door`), and `rooms` the rooms Hobo puts
    them in (see `handle`), each read at each connection."""
    import websockets

    door = Door(engine.cfg.server, own_tokens, engine.turned_away)
    # Over TLS, what is still to be sent as a connection closes is dropped after this: the
    # end of the firmware.
    closing: dict[str, Any] = {"ssl_shutdown_timeout": FETCHING_S} if secure else {}
    # A bindle sends no Origin header; a browser always does, and lets any web page
    # open a WebSocket to this machine. Without this, a page visited on Hobo's
    # machine could give commands, without a token on 127.0.0.1, and hear the replies.
    return websockets.serve(lambda ws: handle(ws, engine, door, rooms), host, port,
                            max_size=2**22, origins=[None], ssl=secure,
                            create_connection=Connection, open_timeout=None,  # `Connection`'s
                            **closing,
                            process_request=lambda connection, request: _firmware_fetched(
                                engine, connection, request))


class Connection(ServerConnection):
    """One whose opening may be given longer, on its own: websockets has one time for all of
    them, and those that reach the port and say nothing are not to stay as long as a board
    fetching its firmware."""

    opening: asyncio.Timeout | None = None

    async def handshake(self, *args, **kwargs) -> None:
        async with asyncio.timeout(OPENING_S) as self.opening:
            await super().handshake(*args, **kwargs)

    def give(self, seconds: float) -> None:
        """Let the answer to the opening take this long to be sent, and the client to go."""
        if self.opening:
            self.opening.reschedule(asyncio.get_running_loop().time() + seconds)
        self.close_timeout = seconds


def _firmware_fetched(engine: Engine, connection: ServerConnection,
                      request: Request) -> Response | None:
    """The firmware a board was told to fetch (`update`), answered over plain HTTPS in place
    of a WebSocket; None for anything else, which goes on to be one."""
    if not request.path.startswith(FETCHED_AT):
        return None
    data = engine.firmware.fetch(request.path) if engine.firmware else None
    if data is None:
        return connection.respond(HTTPStatus.NOT_FOUND, "No firmware here.\n")
    if isinstance(connection, Connection):  # as `listen` makes them all
        connection.give(FETCHING_S)
    response = connection.respond(HTTPStatus.OK, "")
    del response.headers["Content-Type"], response.headers["Content-Length"]
    response.headers["Content-Type"] = "application/octet-stream"
    response.headers["Content-Length"] = str(len(data))
    response.body = data
    return response


async def supervised(what: str, job: Callable[[], Awaitable[None]]) -> None:
    """Run `job`, which is to run for as long as Hobo does, and start it again should it
    fail. Left to itself, a job that failed was gone without a word but a line at exit:
    the timers rang no more, or the models were no longer kept loaded, and Hobo went on
    as if they were."""
    while True:
        try:
            await job()
            return  # it has done all it had to: as `Keeper.keep` with another server
        except (Exception, ConfigError):  # a SystemExit: let through, it would stop Hobo
            log.exception("%s failed; starting it again in %.0f s", what, RESTART_S)
        await asyncio.sleep(RESTART_S)


async def _models(engine: Engine, keeper: Keeper) -> None:
    """Load the models, warm up the one that talks, and keep them loaded."""
    # First: the warm-up would have LM Studio load the model its own way.
    try:
        await keeper.check()
    except Exception:
        log.exception("could not see to the models")
    await _warm_up(engine)
    await supervised("keeping the models loaded", keeper.keep)


async def _warm_up(engine: Engine) -> None:
    llm = engine.cfg.llm
    try:
        # Whether the model thinks first is said now, not at the first command: whoever
        # changed the model or its chat template is looking at the log now.
        prompt = await engine.new_assistant().warm_up(see_thinking=True)
    except Exception as e:  # noqa: BLE001 - report and keep serving
        log.warning("LLM at %s did not answer (not running, or still loading?): %s",
                    llm.base_url, e)
        return
    # The context is shared among the requests the server runs at once, as LM Studio
    # does: the prompt and the tools alone may be most of it.
    if prompt and llm.context and llm.context < 3 * prompt:
        log.warning("%s has a context of %d tokens, and the prompt with the tools takes %d: "
                    "a conversation will soon not fit. Raise `[llm] context` (LM Studio "
                    "loads the model with it; another server must be told itself)",
                    llm.model, llm.context, prompt)


async def _dashboard(engine: Engine, home, dry_run: bool, secure: ssl.SSLContext | None):
    """The web page that shows what Hobo is doing, or None: it is switched off, or its
    port is taken. Hobo serves the bindles all the same."""
    s = engine.cfg.server
    if not s.dashboard_port:
        return None
    from .dashboard import Dashboard
    from .logins import Logins

    beyond = beyond_this_machine(s.dashboard_host)
    dashboard = Dashboard(engine, home, s.dashboard_port, pretend=dry_run,
                          host=s.dashboard_host, tls=secure if beyond else None,
                          authority=tls.authority(config_dir()) if beyond else None,
                          known=lambda: bindle_tokens().keys(),
                          logins=Logins() if beyond and s.token else None)
    try:
        await dashboard.start()
    except OSError as e:
        log.warning("no dashboard: port %d cannot be opened (%s)", s.dashboard_port, e)
        return None
    return dashboard


def _encryption(cfg: Config) -> ssl.SSLContext | None:
    """What Hobo serves other machines by, or None if it serves this machine alone."""
    s = cfg.server
    hosts = tls.listened_on(s)
    if not any(beyond_this_machine(h) for h in hosts):
        return None
    if not s.token:
        raise SystemExit(
            "Refusing to listen on the network without a token. "
            "Set [server] token in config/secrets.toml."
        )
    if len(s.token) < SHORT_TOKEN:
        log.warning("[server] token is short enough to be guessed by trying: anyone on the "
                    "network may try. Make it %d characters or more", SHORT_TOKEN)
    return tls.server_context(config_dir(), tls.machine_names(*hosts))


async def serve(cfg: Config, dry_run: bool) -> None:
    s = cfg.server
    secure = _encryption(cfg)
    engine, home = await build_engine(cfg, dry_run)
    dashboard = None
    try:
        # Before the bindles are let in, so that its log has them connecting.
        dashboard = await _dashboard(engine, home, dry_run, secure)
        bindles = secure if beyond_this_machine(s.host) else None
        async with listen(engine, s.host, s.port, bindles, bindle_tokens, bindle_rooms):
            log.info("listening on %s://%s:%d%s", "wss" if bindles else "ws", s.host, s.port,
                     " (pretend home)" if dry_run else "")
            # In the background: a model that is still loading must not keep the
            # bindles out, and their first command waits for it anyway.
            models = asyncio.create_task(_models(engine, Keeper(cfg, quiet=engine.idle)))
            ticking = (asyncio.create_task(supervised("ringing the timers", engine.timers.run))
                       if engine.timers else None)
            keeping = [asyncio.create_task(supervised(what, job)) for what, job in home.jobs]
            chatting = None
            if home.telegram:  # not the pretend home, which sends nothing anywhere
                from .telegram import Chat

                vision = engine.vision
                chat = Chat(home.telegram, cfg.telegram.user, engine.assistant_for,
                            pictures=vision.taken if vision else None,
                            keep=vision.keep_sent if vision else lambda picture: None,
                            record=engine.turns.append, hear=engine.transcribe,
                            speak=engine.synthesize)
                engine.chat = chat  # for `Engine.idle`, and the dashboard
                chatting = asyncio.create_task(supervised("reading Telegram", chat.run))
            try:
                await asyncio.Future()
            finally:
                models.cancel()
                for task in (ticking, chatting, *keeping):
                    if task:
                        task.cancel()
    finally:
        if dashboard:
            await dashboard.close()
        await home.close()


def main() -> None:
    p = argparse.ArgumentParser(description="Run Hobo.")
    p.add_argument("--dry-run", action="store_true",
                   help="use a pretend home; nothing real is changed")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx2", "httpcore2", "faster_whisper", "websockets", "aiohue",
                  "bleak", "pyplejd"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("phonemizer").setLevel(logging.ERROR)
    try:
        asyncio.run(serve(load_config(), args.dry_run))
    except KeyboardInterrupt:
        sys.exit(0)
