"""Replies spoken through a Sonos speaker instead of the bindle's own.

A Sonos speaker is not sent sound: it is given an address and fetches it. So Hobo serves
each reply over HTTP on the local network (`ClipServer`) and asks the speaker to play it
as an "audio clip" (`SonosVoice`). A clip plays over whatever is on in the room: the
speaker turns the music down for it and up again after, and the queue is left alone.

The reply is served while it is still being made, one sentence after another, so that
the speaker can start on the first one as the bindle's own speaker would.

`python -m hobo.clips ROOM` says a few sentences in a room and prints how long each step
took, to try a speaker without the rest of Hobo.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import socket
import struct
import time
from collections.abc import Callable

from aiohttp import web

from .tools.base import match_name

log = logging.getLogger(__name__)

# How long a speaker may take to fetch a reply, beyond the time the reply lasts.
FETCH_SECONDS = 6.0
# A speaker starts playing a little after it starts fetching. The bindle listens again
# when the reply is over, and must not hear the end of it.
PLAYED_SPARE_SECONDS = 0.6


def _wav_header(rate: int) -> bytes:
    """For 16-bit mono of a length not known yet, which is given as the longest there is."""
    endless = 0xFFFFFFFF
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", endless, b"WAVE", b"fmt ", 16, 1, 1,
                       rate, rate * 2, 2, 16, b"data", endless)


class Clip:
    """One reply, on its way to a speaker."""

    def __init__(self, url: str, rate: int, forget: Callable[[], None]) -> None:
        self.url, self.rate = url, rate
        self._forget = forget
        self._pcm = bytearray()
        self._ended = self._closed = False
        self._more = asyncio.Event()  # something for those serving it to look at
        self._sent = 0  # how much of it a speaker has been sent
        self.all_sent = asyncio.Event()
        # When what has been sent will have been played, by a speaker that plays it as
        # it arrives. None until the speaker has come for it.
        self.plays_until: float | None = None

    @property
    def seconds(self) -> float:
        return len(self._pcm) / 2 / self.rate

    def write(self, pcm: bytes) -> None:
        self._pcm += pcm
        self._more.set()

    def end(self) -> None:
        """Nothing more will be written."""
        self._ended = True
        self._more.set()

    def close(self) -> None:
        """Stop serving it, also to a speaker that is half-way through."""
        self._closed = True
        self._more.set()
        self._forget()

    async def chunks(self):
        """The audio from its start, as it is written, until it has ended or is closed."""
        at = 0
        while not self._closed:
            if at < len(self._pcm):
                chunk = bytes(self._pcm[at:])
                at += len(chunk)
                yield chunk
                self._note_sent(at)
            elif self._ended:
                self._note_sent(at)  # all of it, even if that was nothing
                return
            else:
                self._more.clear()
                await self._more.wait()

    def _note_sent(self, at: int) -> None:
        # A speaker may fetch the start twice (once to see what it is); only what goes
        # out for the first time adds to the playing time.
        if at > self._sent:
            now = time.monotonic()
            new = (at - self._sent) / 2 / self.rate
            self.plays_until = max(self.plays_until or now, now) + new
            self._sent = at
        if self._ended and self._sent >= len(self._pcm):
            self.all_sent.set()


class ClipServer:
    """Serves clips to the speakers. Each has an address that cannot be guessed and
    that is gone when the reply is over: anyone on the network could ask otherwise."""

    def __init__(self, host: str, port: int) -> None:
        self.host, self.port = host, port
        self._clips: dict[str, Clip] = {}
        self._runner: web.AppRunner | None = None
        self._starting = asyncio.Lock()

    async def start(self) -> None:
        async with self._starting:
            if self._runner:
                return
            app = web.Application()
            app.router.add_get("/clip/{name}", self._serve)
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            try:
                await web.TCPSite(runner, self.host, self.port).start()
            except BaseException:
                await runner.cleanup()
                raise
            self.port = runner.addresses[0][1]  # the one it got, if any would do
            self._runner = runner
            log.info("serving replies to Sonos speakers at http://%s:%d", self.host, self.port)

    async def close(self) -> None:
        for clip in list(self._clips.values()):
            clip.close()
        if self._runner:
            await self._runner.cleanup()
            self._runner = None

    def open(self, rate: int) -> Clip:
        name = f"{secrets.token_urlsafe(16)}.wav"
        clip = Clip(f"http://{self.host}:{self.port}/clip/{name}", rate,
                    lambda: self._clips.pop(name, None))
        self._clips[name] = clip
        return clip

    async def _serve(self, request: web.Request) -> web.StreamResponse:
        clip = self._clips.get(request.match_info["name"])
        if clip is None:
            raise web.HTTPNotFound()
        response = web.StreamResponse(headers={"Content-Type": "audio/wav",
                                               "Cache-Control": "no-store"})
        await response.prepare(request)
        if request.method == "HEAD":
            return response
        try:
            await response.write(_wav_header(clip.rate))
            async for chunk in clip.chunks():
                await response.write(chunk)
            await response.write_eof()
        except ConnectionError:
            log.debug("the speaker stopped fetching the reply")
        return response


class Saying:
    """A reply being spoken in a room."""

    def __init__(self, room: RoomVoice, clip: Clip, clip_id: str | None) -> None:
        self._room, self._clip, self._id = room, clip, clip_id

    def write(self, pcm: bytes) -> None:
        self._clip.write(pcm)

    async def finish(self) -> None:
        """Nothing more to say. Returns when the room has heard all of it."""
        clip = self._clip
        clip.end()
        try:
            async with asyncio.timeout(clip.seconds + FETCH_SECONDS):
                await clip.all_sent.wait()
        except TimeoutError:
            log.warning("%s did not fetch the reply from %s (is a firewall in the way?)",
                        self._room.name, clip.url.rsplit("/clip/", 1)[0])
            self.cut()
            return
        try:
            left = (clip.plays_until or 0.0) - time.monotonic()
            await asyncio.sleep(max(left, 0.0) + PLAYED_SPARE_SECONDS)
        finally:
            clip.close()

    def cut(self) -> None:
        """Fall silent at once. Returns at once too: the speaker is told in the background,
        since this is called from a turn that is being abandoned."""
        self._clip.close()  # no more of it, to a speaker still fetching
        if self._id:
            self._room.cancel(self._id)  # and not the seconds of it the speaker holds


class RoomVoice:
    """One Sonos room to speak in. `sock` is a sonos_websocket.SonosWebsocket."""

    def __init__(self, name: str, sock, server: ClipServer) -> None:
        self.name = name
        self._socket, self._server = sock, server
        # The socket takes one command at a time: the answer is whatever comes next.
        self._one = asyncio.Lock()
        self._cancelling: set[asyncio.Task] = set()

    async def begin(self, rate: int) -> Saying:
        """Start a reply there. Raises if the speaker will not have it."""
        clip = self._server.open(rate)
        try:
            async with self._one:
                response, data = await self._socket.play_clip(clip.url)
            if not response.get("success"):
                raise RuntimeError(f"the speaker refused the clip: {data or response}")
        except BaseException:  # also a turn abandoned just now: nobody is left to end it
            clip.close()
            raise
        return Saying(self, clip, (data or {}).get("id"))

    def cancel(self, clip_id: str) -> None:
        task = asyncio.create_task(self._cancel(clip_id))
        self._cancelling.add(task)
        task.add_done_callback(self._cancelling.discard)

    async def _cancel(self, clip_id: str) -> None:
        try:
            async with self._one:
                await self._socket.cancel_clip(clip_id)
        except Exception as e:  # noqa: BLE001 - it ends by itself, only later
            log.warning("could not stop the reply in %s: %s", self.name, e)

    async def close(self) -> None:
        for task in list(self._cancelling):
            task.cancel()
        await self._socket.close()


def _lan_address(speaker_address: str) -> str:
    """This machine's address as that speaker sees it."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((speaker_address, 1400))  # nothing is sent: it only picks the route
        return s.getsockname()[0]


def _sonos_socket(speaker):
    from sonos_websocket import SonosWebsocket

    return SonosWebsocket(speaker.ip_address)


class SonosVoice:
    """The Sonos rooms that replies can be spoken in. `speakers` are soco.SoCo objects."""

    def __init__(self, speakers: list, port: int, server: ClipServer | None = None,
                 connect: Callable = _sonos_socket) -> None:
        self.speakers = speakers
        self._port, self._server = port, server
        self._connect = connect
        self._rooms: dict[str, RoomVoice] = {}  # speaker uid -> its voice
        self._opening = asyncio.Lock()

    async def room(self, name: str) -> RoomVoice | None:
        """The voice of the room called `name`; None, with a warning, if replies cannot
        be spoken there."""
        speaker = match_name(name, self.speakers, lambda s: s.player_name)
        if not speaker:
            log.warning("no Sonos room called %r (rooms: %s)", name,
                        ", ".join(s.player_name for s in self.speakers))
            return None
        async with self._opening:
            if speaker.uid in self._rooms:
                return self._rooms[speaker.uid]
            sock = None
            try:
                if self._server is None:
                    # Only now: the port is not opened on the network unless it is used.
                    self._server = ClipServer(_lan_address(speaker.ip_address), self._port)
                await self._server.start()
                sock = self._connect(speaker)
                await sock.get_player_id()  # raises if the speaker cannot play clips
            except Exception as e:  # noqa: BLE001 - the bindle's own speaker, then
                log.warning("replies cannot be spoken in %s: %s", speaker.player_name,
                            str(e) or type(e).__name__)
                if sock:
                    await sock.close()
                return None
            voice = self._rooms[speaker.uid] = RoomVoice(speaker.player_name, sock,
                                                          self._server)
            return voice

    async def close(self) -> None:
        for voice in self._rooms.values():
            await voice.close()
        if self._server:
            await self._server.close()


async def _try(room: str, text: str) -> None:
    from .config import load_config
    from .tools.sonos import discover
    from .tts import KokoroTTS, Sentences

    cfg = load_config()
    voices = SonosVoice(await asyncio.to_thread(discover), cfg.server.audio_port)
    try:
        voice = await voices.room(room)
        if voice is None:
            raise SystemExit(1)
        tts = await asyncio.to_thread(KokoroTTS, cfg.tts)
        began = time.monotonic()
        since = lambda: f"{time.monotonic() - began:5.1f}s"
        saying = await voice.begin(tts.sample_rate)
        print(since(), "the speaker took the clip")
        splitter = Sentences()
        for sentence in splitter.feed(text) + splitter.flush():
            saying.write(await asyncio.to_thread(tts.synthesize, sentence))
            print(since(), "made:", sentence)
            await asyncio.sleep(1.5)  # as a model that is still writing would
        await saying.finish()
        print(since(), "should be quiet now")
    finally:
        await voices.close()


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format="%(name)s %(message)s")
    if len(sys.argv) < 2:
        sys.exit("usage: python -m hobo.clips ROOM [TEXT]")
    asyncio.run(_try(sys.argv[1], " ".join(sys.argv[2:]) or (
        "This is Hobo, speaking in this room. This second sentence was made after the "
        "first had begun. And this is the last one.")))
