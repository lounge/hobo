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
# Return to idle if the brain goes quiet mid-turn. While a reply plays this counts from
# the last thing the brain sent, so a long reply that keeps coming is not cut short.
STUCK_SECONDS = 30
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
        self.ready = asyncio.Event()  # the brain has accepted the satellite at least once
        self.turn_done = asyncio.Event()
        self.woke = False  # the wake word has been heard at least once
        self.trouble: str | None = None  # why the last turn went wrong, if it did
        self.last_error: str | None = None  # the brain's last error message
        # How the turn is going, from the wake word on, for `trouble`.
        self._replied = False
        self._error: str | None = None
        self._heard = ""

    def _set(self, state: State) -> None:
        if state is not self.state:
            log.info("%s", state.value)
        self.state, self._since = state, time.monotonic()

    async def run(self) -> None:
        link = asyncio.create_task(self._link())
        try:
            # Nothing heard before the brain is there could be sent, and a recording
            # played in place of the microphone must not be used up waiting for it.
            await self.ready.wait()
            await self._microphone()
        finally:
            link.cancel()

    async def _microphone(self) -> None:
        async for frame in self.audio.frames():
            if self.state is State.IDLE:
                if self.wake.detect(frame):
                    self._start_turn()
                    await self._send(encode(Msg.WAKE))
            elif self.state is State.LISTENING:
                await self._send(frame)
            if (self.state in (State.LISTENING, State.WAITING)
                    and time.monotonic() - self._since > STUCK_SECONDS):
                log.warning("no answer from the brain; giving up on this turn")
                self._finish_turn("the brain did not answer")

    async def _send(self, message: str | bytes) -> None:
        try:
            await self._ws.send(message)
        except Exception:  # noqa: BLE001 - the link task notices and reconnects
            log.debug("send failed")

    def _start_turn(self) -> None:
        self.woke = True
        self._replied, self._error, self._heard = False, None, ""
        self._set(State.LISTENING)

    async def _end_reply(self, listen: bool, trouble: str | None = None) -> None:
        """Let the reply play out, then listen for the answer or for the wake word. The
        microphone counts only once the speaker is quiet, or it would hear the reply."""
        await self.audio.drain()
        if listen:
            await asyncio.sleep(SETTLE_SECONDS)
            # Announced before the state changes, so no audio can reach the brain first.
            await self._send(encode(Msg.WAKE, follow_up=True))
            self._set(State.LISTENING)
        else:
            self._finish_turn(trouble)

    def _finish_turn(self, trouble: str | None = None) -> None:
        self.wake.reset()
        self._set(State.IDLE)
        self._turn_over(trouble)

    def _turn_over(self, trouble: str | None) -> None:
        """Note how the turn went. With a recording for a microphone, the satellite stops
        after one turn and says what went wrong."""
        if trouble is None and self._error:
            trouble = f"the brain failed: {self._error}"
        if trouble is None and not self._replied:
            trouble = (f"the brain heard {self._heard!r}, which it did not take as a command"
                       if self._heard else "the brain heard no command")
        self.trouble = trouble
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
                    while True:
                        await self._on_message(await self._receive(ws))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - any failure means: try again
                log.warning("brain connection lost (%s); retrying", str(e) or type(e).__name__)
            self._ws = None
            await self._lost()
            await asyncio.sleep(RECONNECT_SECONDS)

    async def _receive(self, ws) -> str | bytes:
        """The brain's next message. A reply that stops coming is given up on, as a
        command is when the brain goes quiet before replying."""
        while True:
            if self.state is not State.SPEAKING:
                return await ws.recv()
            try:
                async with asyncio.timeout(STUCK_SECONDS):
                    return await ws.recv()  # cancelling recv() loses no message
            except TimeoutError:
                log.warning("the brain stopped half-way through its reply; giving up on it")
                await self._end_reply(
                    listen=False, trouble="the brain stopped half-way through its reply")

    async def _lost(self) -> None:
        """The connection has gone, perhaps in the middle of a turn."""
        mid_turn = self.state in (State.LISTENING, State.WAITING, State.SPEAKING)
        self._set(State.OFFLINE)
        # What had arrived of a reply is still playing, and the wake word must not be
        # listened for over it once the brain is back.
        try:
            await self.audio.drain()
        except Exception:  # reconnecting matters more than the speaker
            log.exception("could not wait for the speaker")
        if mid_turn:
            self._turn_over("the connection to the brain was lost")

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
            self.ready.set()
        elif kind is Msg.LISTENING_END:
            if self.state is State.LISTENING:  # not once the command has been given up on
                self._set(State.WAITING)
        elif kind is Msg.TRANSCRIPT:
            self._heard = data.get("text") or ""
            log.info("heard: %s", self._heard or "(nothing)")
        elif kind is Msg.SPEAK_START:
            if self.state is State.LISTENING:
                # The brain stops answering an earlier command when told of a new one,
                # but what it had sent by then still arrives. Playing it would stop the
                # new command from being heard.
                log.debug("ignoring the rest of an earlier reply")
                return
            self._rate = int(data.get("rate", 24000))
            self._set(State.SPEAKING)
        elif kind in (Msg.SPEAK_END, Msg.IDLE):
            if self.state is State.SPEAKING:
                # Also on idle: the brain sends it when a reply breaks off half-way,
                # and listening again before that has played would hear itself.
                if kind is Msg.SPEAK_END:
                    self._replied = True
                await self._end_reply(listen=kind is Msg.SPEAK_END and bool(data.get("listen")))
            elif self.state is State.WAITING or (
                    kind is Msg.IDLE and self.state is State.LISTENING):
                # Idle while listening means nothing was said. The end of a reply while
                # listening is what is left of an earlier one, as above.
                self._finish_turn()
        elif kind is Msg.ERROR:
            self._error = self.last_error = str(data.get("message"))
            log.error("brain: %s", data.get("message"))
