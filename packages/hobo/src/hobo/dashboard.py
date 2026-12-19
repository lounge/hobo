"""A web page that shows what Hobo is doing: the bindles connected, what was last heard
and answered and how long it took, the timers, the home and the log.

It only shows. Nothing can be said or changed through it, so a page that got a browser
to ask for it could do no harm, and could not read the answer either: see `_local`.
It tells what is said in the home, though, so it is served to this machine alone.

The page is built from `packages/hobo/dashboard/` (React and shadcn/ui, see the README
there) into `dashboard_dist/` beside this file, which is in git: Hobo serves what is
there and needs no Node to run.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from .devices import Home
    from .pipeline import Engine

log = logging.getLogger(__name__)

BUILT = Path(__file__).with_name("dashboard_dist")
KEPT_LINES = 200  # of the log
# How old what the speakers are playing may be before they are asked again. The lights
# cost nothing to show: their systems tell of every change. A speaker has to be asked.
MUSIC_EVERY_S = 5
# How often an open page's stream (`/events`) is looked over for something new to
# send, and how long it may be quiet: a line then tells the page Hobo is still there.
EVENTS_EVERY_S = 0.25
QUIET_S = 10
# The only names a browser on this machine reaches the dashboard by.
LOCAL = {"127.0.0.1", "localhost", "[::1]"}
# The page's script, style and fonts are files of its own, and it fetches from nowhere
# else. Styles may also be inline: the components set some on the elements themselves.
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
          "font-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
          "form-action 'none'; frame-ancestors 'none'")


HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": POLICY}


class Recent(logging.Handler):
    """Keeps the last lines of the log, as the terminal shows them."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: deque[dict] = deque(maxlen=KEPT_LINES)
        self._count = 0

    def emit(self, record: logging.LogRecord) -> None:
        try:
            said = record.getMessage()
        except Exception:  # noqa: BLE001 - a line that cannot be made is not worth a crash
            said = str(record.msg)
        # Numbered, so that a page that has the lines up to one is sent those after.
        self._count += 1
        self.lines.append({"n": self._count, "at": record.created,
                           "level": record.levelname.lower(), "from": record.name,
                           "said": said})


@web.middleware
async def _local(request: web.Request, handler):
    """Refuse a request that is not for this machine by name. A page anywhere can make
    a browser ask 127.0.0.1 for something, and is kept from reading the answer only as
    long as the browser takes it for another site's. A name of the page's own that is
    pointed here (DNS rebinding) gets round that, and is turned away by this."""
    host = request.host.rsplit(":", 1)[0] if not request.host.endswith("]") else request.host
    if host not in LOCAL:
        raise web.HTTPForbidden(text="The dashboard is only for this machine.")
    response = await handler(request)
    if not response.prepared:  # the stream sent its own with its first line
        response.headers.update(HEADERS)
    return response


class Dashboard:
    """Serves the page and what it shows: all of it at `/state`, and at `/events` as a
    stream the page keeps open, down which goes each part when it changes. Any free
    port if `port` is 0."""

    def __init__(self, engine: Engine, home: Home, port: int, pretend: bool = False) -> None:
        self.engine, self.home, self.port, self.pretend = engine, home, port, pretend
        self.recent = Recent()
        self.started = time.time()
        self._runner: web.AppRunner | None = None
        self._music: list[dict] = []  # what each speaker was doing when last asked
        self._music_at = 0.0
        self._asking: asyncio.Task | None = None
        self._streams: set[asyncio.Task] = set()  # the pages being sent to

    async def start(self) -> None:
        app = web.Application(middlewares=[_local])
        app.router.add_get("/", self._page)
        app.router.add_get("/assets/{name}", self._asset)
        app.router.add_get("/state", self._state)
        app.router.add_get("/events", self._events)
        app.router.add_get("/conversation/{bindle}", self._conversation)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", self.port).start()
        except BaseException:
            await runner.cleanup()
            raise
        self.port = runner.addresses[0][1]
        self._runner = runner
        logging.getLogger().addHandler(self.recent)
        log.info("dashboard at http://127.0.0.1:%d", self.port)

    async def close(self) -> None:
        logging.getLogger().removeHandler(self.recent)
        if self._asking:
            self._asking.cancel()
        # A stream never ends by itself, and the server would wait for it.
        for stream in list(self._streams):
            stream.cancel()
        if self._runner:
            await self._runner.cleanup()
            self._runner = None

    def _ask_speakers(self) -> None:
        """Have the speakers asked what they are playing, if that was a while ago and
        they are not being asked already. Only while a page is open, since only a
        page's asking leads here; what is shown meanwhile is what was last heard."""
        music = self.home.music
        if (music is None or time.monotonic() - self._music_at < MUSIC_EVERY_S
                or (self._asking and not self._asking.done())):
            return

        async def ask() -> None:
            try:
                self._music = await asyncio.to_thread(music.playing)
            except Exception as e:  # noqa: BLE001 - shown as it last was
                log.debug("could not ask the speakers: %s", e)
            self._music_at = time.monotonic()

        self._music_at = time.monotonic()  # not again until this one has had its time
        try:
            self._asking = asyncio.get_running_loop().create_task(ask())
        except RuntimeError:  # asked outside the loop: nothing to run it
            pass

    def rooms(self) -> list[dict]:
        """Each room with its lights as they are now and what its speaker is doing.
        A room of lights and a speaker that share a name are one room."""
        rooms: dict[str, dict] = {}

        def room(name: str) -> dict:
            return rooms.setdefault(name.casefold().strip(),
                                    {"name": name, "lights": [], "music": None})

        lights = self.home.lights
        for target in lights.targets() if lights else []:
            if target.kind == "room":
                room(target.name)["lights"] += [
                    {"name": s.name, "on": s.on, "brightness": s.brightness}
                    for s in lights.states(target)]
        for speaker in self._music:
            room(speaker["room"])["music"] = speaker
        return list(rooms.values())

    def state(self) -> dict:
        return {"now": time.time(), **self._parts(), "log": list(self.recent.lines)}

    def _parts(self) -> dict:
        """All that is shown but the log and the time, each under its name: what a
        stream sends one by one as they change."""
        e = self.engine
        self._ask_speakers()
        timers = e.timers.timers if e.timers else []
        return {
            "started": self.started,
            "pretend": self.pretend,
            # Not the token or a key: nothing here that should not be on a screen.
            "llm": {"model": e.cfg.llm.model, "url": e.cfg.llm.base_url,
                    "context": e.cfg.llm.context, "vision": e.cfg.vision.model,
                    "thinks": e.thinking.thinks},
            "bindles": [s.status() for s in e.sessions.values()],
            "turns": list(e.turns)[::-1],  # the latest first
            # Each by its kind, and set by how long (counted down) or for a time of day
            # (`length` 0), and when it comes back: an alarm looked like any timer. And
            # what it does then, the command it runs or the words it says: a model can
            # fill in a command no one asked for.
            # A named alarm by its name alone, "wake up": the icon says it is an alarm.
            "timers": [{"label": t.name if t.kind == "alarm" and t.name else t.title(),
                        "kind": t.kind, "again": t.again(),
                        "length": t.length, "due": t.due, "bindle": t.bindle,
                        "command": t.command,
                        "says": "" if t.kind == "command" else t.announcement()}
                       for t in sorted(timers, key=lambda t: t.due)],
            "home": {"description": self.home.description, "notes": self.home.notes,
                     "tools": [t.name for t in self.home.tools], "rooms": self.rooms()},
        }

    async def _conversation(self, request: web.Request) -> web.Response:
        """What the model holds of one bindle's conversation, and the prompt before
        it. Asked for when someone opens it: it is long, and not for every page."""
        session = self.engine.sessions.get(request.match_info["bindle"])
        if session is None:
            raise web.HTTPNotFound(text="No such bindle is connected.")
        return web.json_response(session.assistant.transcript())

    async def _events(self, request: web.Request) -> web.StreamResponse:
        """What `/state` holds, as server-sent events for as long as the page stays:
        first all of it, then each part when it is no longer what was sent, and the
        lines the log has gained. Every message carries the time, for the page to count
        timers down by Hobo's clock. A page that asked every second was sent the whole
        log every second."""
        response = web.StreamResponse(headers={**HEADERS, "Content-Type": "text/event-stream"})
        await response.prepare(request)
        me = asyncio.current_task()
        self._streams.add(me)
        sent: dict[str, str] = {}  # each part as it was last sent
        line, said_at, first = 0, 0.0, True  # `line`: the number of the last one sent
        try:
            # Until the page is gone, which is otherwise only found out by writing
            # to it: a quiet home would keep a closed page's stream for a while.
            while request.transport is not None and not request.transport.is_closing():
                news: dict = {}
                for name, part in self._parts().items():
                    now = json.dumps(part)
                    if sent.get(name) != now:
                        sent[name], news[name] = now, part
                lines = [entry for entry in self.recent.lines if entry["n"] > line]
                if lines or first:  # the first time even if there are none: all is sent
                    news["log"] = lines
                    line = lines[-1]["n"] if lines else line
                first = False
                if news or time.monotonic() - said_at > QUIET_S:
                    news["now"] = time.time()
                    await response.write(f"data: {json.dumps(news)}\n\n".encode())
                    said_at = time.monotonic()
                await asyncio.sleep(EVENTS_EVERY_S)
        except (ConnectionError, asyncio.CancelledError):
            pass  # the page was closed, or Hobo is stopping
        finally:
            self._streams.discard(me)
        return response

    async def _page(self, request: web.Request) -> web.Response:
        # Read each time: it is small, and a new build shows at the next reload.
        try:
            page = (BUILT / "index.html").read_text(encoding="utf-8")
        except FileNotFoundError:
            raise web.HTTPInternalServerError(
                text="The dashboard's page has not been built: see "
                     "packages/hobo/dashboard/README.md.") from None
        return web.Response(text=page, content_type="text/html")

    async def _asset(self, request: web.Request) -> web.StreamResponse:
        """One of the files the page is made of, and no other file: a name can arrive
        with a slash written as `%2f` in it, and `../server.py` is not for a browser."""
        assets = (BUILT / "assets").resolve()
        path = (assets / request.match_info["name"]).resolve()
        if path.parent != assets or not path.is_file():
            raise web.HTTPNotFound
        return web.FileResponse(path)

    async def _state(self, request: web.Request) -> web.Response:
        return web.json_response(self.state())
