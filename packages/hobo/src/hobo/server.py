"""Hobo's network front: one WebSocket per bindle."""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import sys

from protocol import Msg, decode, encode
from websockets.exceptions import ConnectionClosed

from .config import Config, config_dir, load_config
from .devices import connect_home, fake_home
from .llm import Assistant, new_client
from .memory import MEMORY_FILE, Memory
from .pipeline import Engine, Session

log = logging.getLogger("hobo")


async def handle(ws, engine: Engine) -> None:
    """Serve one bindle until it disconnects."""
    try:
        kind, hello = decode(await asyncio.wait_for(ws.recv(), 5))
    except ConnectionClosed:
        return
    except (ValueError, TimeoutError):
        await ws.close(1002, "expected hello")
        return
    token = str(engine.cfg.server.token)
    given = str(hello.get("token", ""))
    # Compared as bytes: compare_digest refuses text that is not plain ASCII. JSON can
    # carry a lone surrogate, which plain UTF-8 cannot encode; it is just a wrong token.

    def as_bytes(s: str) -> bytes:
        return s.encode("utf-8", "surrogatepass")

    if kind is not Msg.HELLO or (
        token and not hmac.compare_digest(as_bytes(given), as_bytes(token))
    ):
        await ws.send(encode(Msg.ERROR, message="not authorized"))
        await ws.close(1008, "not authorized")
        return

    name = str(hello.get("id", "bindle"))
    room = hello.get("room")
    room = room.strip() if isinstance(room, str) else ""
    voice = await _voice(engine, room, name) if hello.get("speak_in_room") else None
    wake_word = hello.get("wake_word")
    session = Session(engine, ws.send, name, voice, camera=bool(hello.get("camera")),
                      room=room, wake_word=wake_word if isinstance(wake_word, str) else "")
    await ws.send(encode(Msg.READY))
    log.info("[%s] connected%s", name, f", in {room}" if room else "")
    if name in engine.sessions:
        # The newer is the one asked for pictures and given timers. Right for a bindle
        # come back before its old connection was found to have gone; for two of one
        # name it is whichever came last.
        log.warning("[%s] connected while a bindle of that name already was: if it is "
                    "another one, give each its own `id` under [bindle]", name)
    engine.sessions[name] = session
    if engine.timers:
        engine.timers.retry()  # one that ran out with no bindle to say so is said now
    image_next = False  # the next binary frame is the picture an `image` announced
    try:
        async for message in ws:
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


async def _voice(engine: Engine, room: str, name: str):
    """The Sonos speaker in a bindle's room, for one that wants its replies spoken there,
    if they can be. If not, the bindle is still served: it speaks them itself."""
    if not room:
        log.warning("[%s] wants its replies in its room, but has not said which that is", name)
        return None
    if engine.voice is None:
        log.warning("[%s] wants its replies in %r, but there are no Sonos speakers", name, room)
        return None
    voice = await engine.voice.room(room)
    if voice:
        log.info("[%s] replies are spoken in %s", name, voice.name)
    return voice


async def build_engine(cfg: Config, dry_run: bool = False):
    from .clips import SonosVoice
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
        if not home.description:  # no lights and no speakers
            raise SystemExit("No devices available. Pair Hue or use --dry-run.")
        log.info("loading speech models...")
        stt, tts = await asyncio.gather(
            asyncio.to_thread(WhisperSTT, cfg.stt), asyncio.to_thread(KokoroTTS, cfg.tts)
        )
        # One client and one memory for all bindles. A pretend home remembers nothing.
        llm = new_client(cfg.llm)
        memory = Memory(None if dry_run else config_dir() / MEMORY_FILE)
        # A pretend home comes with its own, which keep nothing. Only Hobo has timers:
        # `hobo-cli` is gone before one could run out.
        timers = home.timers
        if timers is None:
            timers = Timers(config_dir() / TIMERS_FILE)
            home.tools += timers.tools()
        # Sight is Hobo's too: it takes a bindle with a camera. The pretend home's
        # stand-in, which sees the same thing every time, gives way to the real one.
        home.tools = [t for t in home.tools if t.name != "look"]
        vision = None
        if cfg.vision.model:
            vision = Vision(cfg.vision, llm, cfg.llm.extra_body)
            home.tools += vision.tools()
    except BaseException:
        await home.close()  # the caller never gets it to close
        raise
    engine = Engine(
        cfg=cfg, stt=stt, tts=tts,
        new_endpointer=lambda: silero_endpointer(cfg.vad),
        new_assistant=lambda: Assistant(cfg.llm, home.tools, home.description, client=llm,
                                        conversation=cfg.conversation, memory=memory),
        voice=SonosVoice(home.sonos.speakers, cfg.server.audio_port) if home.sonos else None,
        timers=timers,
        vision=vision,
    )
    # What the dashboard shows of the last turns outlives a restart. Not a pretend
    # home's, which would be mixed in with the real one's, and not without a
    # dashboard: nothing else reads them, and they are what was said in the home.
    if cfg.server.dashboard_port and not dry_run:
        engine.turns = KeptTurns(config_dir() / TURNS_FILE)
    return engine, home


def listen(engine: Engine, host: str, port: int):
    """The WebSocket server, to use as `async with`."""
    import websockets

    # A bindle sends no Origin header; a browser always does, and lets any web page
    # open a WebSocket to this machine. Without this, a page visited on Hobo's
    # machine could give commands, without a token on 127.0.0.1, and hear the replies.
    return websockets.serve(lambda ws: handle(ws, engine), host, port, max_size=2**22,
                            origins=[None])


def _loaded_context(url: str, model: str) -> int | None:
    """How many tokens of context LM Studio has loaded the model with. None if the
    server is another kind or does not say."""
    import json
    import urllib.request

    try:
        with urllib.request.urlopen(url.rstrip("/").removesuffix("/v1") + "/api/v0/models",
                                    timeout=3) as answer:
            models = json.load(answer)["data"]
        return next(int(m["loaded_context_length"]) for m in models
                    if m["id"] == model and m.get("state") == "loaded")
    except Exception:  # noqa: BLE001 - only LM Studio has this, and it is only a warning
        return None


async def _warm_up(engine: Engine, url: str) -> None:
    try:
        prompt = await engine.new_assistant().warm_up()
    except Exception as e:  # noqa: BLE001 - report and keep serving
        log.warning("LLM at %s did not answer (not running, or still loading?): %s", url, e)
        return
    room = await asyncio.to_thread(_loaded_context, url, engine.cfg.llm.model) if prompt else None
    if room and not engine.cfg.llm.context:
        engine.cfg.llm.context = room  # the assistants cut their conversations back by it
    # LM Studio loads a model with 4096 tokens unless told otherwise, and shares them
    # among the requests it runs at once: the prompt and the tools alone are most of that.
    if room and room < 3 * prompt:
        log.warning("%s is loaded with a context of %d tokens, and the prompt with the tools "
                    "takes %d: a conversation will soon not fit. Load it with more, e.g. "
                    "`lms load %s --context-length 16384`",
                    engine.cfg.llm.model, room, prompt, engine.cfg.llm.model)


async def _dashboard(engine: Engine, home, port: int, dry_run: bool):
    """The web page that shows what Hobo is doing, or None: it is switched off, or its
    port is taken. Hobo serves the bindles all the same."""
    if not port:
        return None
    from .dashboard import Dashboard

    dashboard = Dashboard(engine, home, port, pretend=dry_run)
    try:
        await dashboard.start()
    except OSError as e:
        log.warning("no dashboard: port %d cannot be opened (%s)", port, e)
        return None
    return dashboard


async def serve(cfg: Config, dry_run: bool) -> None:
    s = cfg.server
    if s.host not in ("127.0.0.1", "localhost", "::1") and not s.token:
        raise SystemExit(
            "Refusing to listen on the network without a token. "
            "Set [server] token in config/secrets.toml."
        )
    engine, home = await build_engine(cfg, dry_run)
    dashboard = None
    try:
        # Before the bindles are let in, so that its log has them connecting.
        dashboard = await _dashboard(engine, home, s.dashboard_port, dry_run)
        async with listen(engine, s.host, s.port):
            log.info("listening on ws://%s:%d%s", s.host, s.port,
                     " (pretend home)" if dry_run else "")
            # In the background: a model that is still loading must not keep the
            # bindles out, and their first command waits for it anyway.
            warm = asyncio.create_task(_warm_up(engine, cfg.llm.base_url))
            ticking = asyncio.create_task(engine.timers.run()) if engine.timers else None
            try:
                await asyncio.Future()
            finally:
                warm.cancel()
                if ticking:
                    ticking.cancel()
    finally:
        if dashboard:
            await dashboard.close()
        if engine.voice:
            await engine.voice.close()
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
