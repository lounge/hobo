"""The brain's network front: one WebSocket per satellite."""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import sys

from protocol import Msg, decode, encode

from .config import Config, load_config
from .devices import connect_home, fake_home
from .llm import Assistant
from .pipeline import Engine, Session

log = logging.getLogger("brain")


async def _messages(ws):
    """Messages until the satellite goes away, however abruptly."""
    from websockets.exceptions import ConnectionClosed

    try:
        async for message in ws:
            yield message
    except ConnectionClosed:
        return


async def handle(ws, engine: Engine) -> None:
    """Serve one satellite until it disconnects."""
    try:
        kind, hello = decode(await asyncio.wait_for(ws.recv(), 5))
    except (ValueError, TypeError, TimeoutError):
        await ws.close(1002, "expected hello")
        return
    token = engine.cfg.server.token
    if kind is not Msg.HELLO or (
        token and not hmac.compare_digest(str(hello.get("token", "")), token)
    ):
        await ws.send(encode(Msg.ERROR, message="not authorized"))
        await ws.close(1008, "not authorized")
        return

    name = str(hello.get("id", "satellite"))
    session = Session(engine, ws.send, name)
    await ws.send(encode(Msg.READY))
    log.info("[%s] connected", name)
    try:
        async for message in _messages(ws):
            if isinstance(message, bytes):
                await session.on_audio(message)
                continue
            try:
                kind, data = decode(message)
            except ValueError:
                continue
            if kind is Msg.WAKE:
                await session.on_wake()
            elif kind in (Msg.EVENT, Msg.IMAGE):
                log.info("[%s] %s %s (not handled yet)", name, kind.value, data)
    finally:
        await session.close()
        log.info("[%s] disconnected", name)


async def build_engine(cfg: Config, dry_run: bool = False):
    from .stt import WhisperSTT
    from .tts import KokoroTTS
    from .vad import silero_endpointer

    if dry_run:
        home, _ = fake_home()
    else:
        home = await connect_home(cfg)
    for note in home.notes:
        log.warning(note)
    if not home.tools:
        raise SystemExit("No devices available. Pair Hue or use --dry-run.")
    log.info("loading speech models...")
    stt, tts = await asyncio.gather(
        asyncio.to_thread(WhisperSTT, cfg.stt), asyncio.to_thread(KokoroTTS, cfg.tts)
    )
    engine = Engine(
        cfg=cfg, stt=stt, tts=tts,
        new_endpointer=lambda: silero_endpointer(cfg.vad),
        new_assistant=lambda: Assistant(cfg.llm, home.tools, home.description),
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
    for noisy in ("httpx", "httpx2", "httpcore", "faster_whisper", "websockets", "aiohue"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("phonemizer").setLevel(logging.ERROR)
    try:
        asyncio.run(serve(load_config(), args.dry_run))
    except KeyboardInterrupt:
        sys.exit(0)
