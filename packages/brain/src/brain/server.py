"""The brain's network front: one WebSocket per satellite."""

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
from .llm import Assistant
from .memory import MEMORY_FILE, Memory
from .pipeline import Engine, Session

log = logging.getLogger("brain")


async def handle(ws, engine: Engine) -> None:
    """Serve one satellite until it disconnects."""
    try:
        kind, hello = decode(await asyncio.wait_for(ws.recv(), 5))
    except ConnectionClosed:
        return
    except (ValueError, TimeoutError):
        await ws.close(1002, "expected hello")
        return
    token = str(engine.cfg.server.token)
    given = str(hello.get("token", ""))
    # Compared as bytes: compare_digest refuses text that is not plain ASCII.
    if kind is not Msg.HELLO or (
        token and not hmac.compare_digest(given.encode(), token.encode())
    ):
        await ws.send(encode(Msg.ERROR, message="not authorized"))
        await ws.close(1008, "not authorized")
        return

    name = str(hello.get("id", "satellite"))
    session = Session(engine, ws.send, name)
    await ws.send(encode(Msg.READY))
    log.info("[%s] connected", name)
    try:
        async for message in ws:
            if isinstance(message, bytes):
                await session.on_audio(message)
                continue
            try:
                kind, data = decode(message)
            except ValueError:
                continue
            if kind is Msg.WAKE:
                await session.on_wake(follow_up=bool(data.get("follow_up")))
            elif kind in (Msg.EVENT, Msg.IMAGE):
                log.info("[%s] %s %s (not handled yet)", name, kind.value, data)
    except ConnectionClosed:
        pass  # the satellite went away, however abruptly
    finally:
        await session.close()
        log.info("[%s] disconnected", name)


async def build_engine(cfg: Config, dry_run: bool = False):
    from openai import AsyncOpenAI

    from .stt import WhisperSTT
    from .tts import KokoroTTS
    from .vad import silero_endpointer

    if dry_run:
        home, _ = fake_home()
    else:
        home = await connect_home(cfg)
    for note in home.notes:
        log.warning(note)
    if not home.description:  # no lights and no speakers
        raise SystemExit("No devices available. Pair Hue or use --dry-run.")
    log.info("loading speech models...")
    try:
        stt, tts = await asyncio.gather(
            asyncio.to_thread(WhisperSTT, cfg.stt), asyncio.to_thread(KokoroTTS, cfg.tts)
        )
    except BaseException:
        await home.close()  # the caller never gets it to close
        raise
    # One client and one memory for all satellites. A pretend home remembers nothing.
    llm = AsyncOpenAI(base_url=cfg.llm.base_url, api_key=cfg.llm.api_key)
    memory = Memory(None if dry_run else config_dir() / MEMORY_FILE)
    engine = Engine(
        cfg=cfg, stt=stt, tts=tts,
        new_endpointer=lambda: silero_endpointer(cfg.vad),
        new_assistant=lambda: Assistant(cfg.llm, home.tools, home.description, client=llm,
                                        conversation=cfg.conversation, memory=memory),
    )
    return engine, home


async def serve(cfg: Config, dry_run: bool) -> None:
    import websockets

    s = cfg.server
    if s.host not in ("127.0.0.1", "localhost", "::1") and not s.token:
        raise SystemExit(
            "Refusing to listen on the network without a token. "
            "Set [server] token in config/secrets.toml."
        )
    engine, home = await build_engine(cfg, dry_run)
    try:
        await engine.new_assistant().warm_up()
    except Exception as e:  # noqa: BLE001 - report and keep serving
        log.warning("LLM not reachable at %s: %s", cfg.llm.base_url, e)
    try:
        async with websockets.serve(lambda ws: handle(ws, engine), s.host, s.port,
                                    max_size=2**22):
            log.info("listening on ws://%s:%d%s", s.host, s.port,
                     " (pretend home)" if dry_run else "")
            await asyncio.Future()
    finally:
        await home.close()


def main() -> None:
    p = argparse.ArgumentParser(description="Run the brain.")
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
