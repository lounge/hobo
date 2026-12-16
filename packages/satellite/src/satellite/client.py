"""The satellite's loop: wait for the wake word, send the command, play the reply."""

from __future__ import annotations

import asyncio
import logging
import time
from enum import Enum

from protocol import Msg, decode, encode

from .audio import Audio
from .config import SatelliteConfig

log = logging.getLogger("satellite")

RECONNECT_SECONDS = 2
STUCK_SECONDS = 30  # return to idle if the brain goes quiet mid-turn
SETTLE_SECONDS = 0.25  # after a reply, before listening: its last echo must not be heard


class State(Enum):
    OFFLINE = "offline"
    IDLE = "idle"  # waiting for the wake word
    LISTENING = "listening"  # streaming the command to the brain
    WAITING = "waiting"  # brain is working
    SPEAKING = "speaking"  # playing the reply; microphone ignored


class Satellite:
    def __init__(self, cfg: SatelliteConfig, audio: Audio, wake, connect=None) -> None:
        self.cfg, self.audio, self.wake = cfg, audio, wake
        self._connect = connect
        self.state = State.OFFLINE
        self._since = time.monotonic()
        self._ws = None
        self._rate = 24000  # of the reply being played; the brain says it in speak_start
        self.turn_done = asyncio.Event()

    def _set(self, state: State) -> None:
        if state is not self.state:
            log.info("%s", state.value)
        self.state, self._since = state, time.monotonic()

    async def run(self) -> None:
        link = asyncio.create_task(self._link())
        try:
            await self._microphone()
        finally:
            link.cancel()

    async def _microphone(self) -> None:
        async for frame in self.audio.frames():
            if self.state is State.IDLE:
                if self.wake.detect(frame):
                    self._set(State.LISTENING)
                    await self._send(encode(Msg.WAKE))
            elif self.state is State.LISTENING:
                await self._send(frame)
            if (self.state in (State.LISTENING, State.WAITING)
                    and time.monotonic() - self._since > STUCK_SECONDS):
                log.warning("no answer from the brain; giving up on this turn")
                self._finish_turn()

    async def _send(self, message: str | bytes) -> None:
        try:
            await self._ws.send(message)
        except Exception:  # noqa: BLE001 - the link task notices and reconnects
            log.debug("send failed")

    async def _listen_for_answer(self) -> None:
        """The reply asked something: take the answer without the wake word."""
        await asyncio.sleep(SETTLE_SECONDS)
        # Announced before the state changes, so no audio can reach the brain first.
        await self._send(encode(Msg.WAKE, follow_up=True))
        self._set(State.LISTENING)

    def _finish_turn(self) -> None:
        self.wake.reset()
        self._set(State.IDLE)
        self.turn_done.set()

    async def _link(self) -> None:
        """Keep a connection to the brain and act on what it sends."""
        connect = self._connect
        if connect is None:
            import websockets

            connect = lambda: websockets.connect(self.cfg.brain_url, max_size=2**22)
        while True:
            try:
                async with connect() as ws:
                    await ws.send(encode(Msg.HELLO, id=self.cfg.id, token=self.cfg.token))
                    self._ws = ws
                    async for message in ws:
                        await self._on_message(message)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - any failure means: try again
                log.warning("brain connection lost (%s); retrying", str(e) or type(e).__name__)
            self._ws = None
            self._set(State.OFFLINE)
            await asyncio.sleep(RECONNECT_SECONDS)

    async def _on_message(self, message: str | bytes) -> None:
        if isinstance(message, bytes):
            if self.state is State.SPEAKING:
                self.audio.play(message, self._rate)
            return
        try:
            kind, data = decode(message)
        except ValueError:
            return
        if kind is Msg.READY:
            self.wake.reset()
            self._set(State.IDLE)
        elif kind is Msg.LISTENING_END:
            self._set(State.WAITING)
        elif kind is Msg.TRANSCRIPT:
            log.info("heard: %s", data.get("text") or "(nothing)")
        elif kind is Msg.SPEAK_START:
            self._rate = int(data.get("rate", 24000))
            self._set(State.SPEAKING)
        elif kind in (Msg.SPEAK_END, Msg.IDLE):
            if self.state is State.SPEAKING:
                # Also on idle: the brain sends it when a reply breaks off half-way,
                # and listening again before that has played would hear itself.
                await self.audio.drain()
                if kind is Msg.SPEAK_END and data.get("listen"):
                    await self._listen_for_answer()
                    return
            self._finish_turn()
        elif kind is Msg.ERROR:
            log.error("brain: %s", data.get("message"))
