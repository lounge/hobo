"""A web page that shows what Hobo is doing: the bindles connected, what was last heard
and answered and how long it took, the timers, the home and the log.

It only shows. Nothing can be said or changed through it, so a page that got a browser
to ask for it could do no harm, and could not read the answer either: see `_local`.
It tells what is said in the home, though, so it is served to this machine alone.
"""

from __future__ import annotations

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

PAGE = Path(__file__).with_name("dashboard.html")
KEPT_LINES = 200  # of the log
# The only names a browser on this machine reaches the dashboard by.
LOCAL = {"127.0.0.1", "localhost", "[::1]"}
# The page is one file with its style and script in it, and fetches from nowhere else.
POLICY = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
          "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Recent(logging.Handler):
    """Keeps the last lines of the log, as the terminal shows them."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: deque[dict] = deque(maxlen=KEPT_LINES)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            said = record.getMessage()
        except Exception:  # noqa: BLE001 - a line that cannot be made is not worth a crash
            said = str(record.msg)
        self.lines.append({"at": record.created, "level": record.levelname.lower(),
                           "from": record.name, "said": said})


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
    response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                             "Content-Security-Policy": POLICY})
    return response


class Dashboard:
    """Serves the page and, at `/state`, what it shows, which the page asks for anew
    every second. Any free port if `port` is 0."""

    def __init__(self, engine: Engine, home: Home, port: int, pretend: bool = False) -> None:
        self.engine, self.home, self.port, self.pretend = engine, home, port, pretend
        self.recent = Recent()
        self.started = time.time()
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        app = web.Application(middlewares=[_local])
        app.router.add_get("/", self._page)
        app.router.add_get("/state", self._state)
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
        if self._runner:
            await self._runner.cleanup()
            self._runner = None

    def state(self) -> dict:
        e = self.engine
        timers = e.timers.timers if e.timers else []
        return {
            "now": time.time(),
            "started": self.started,
            "pretend": self.pretend,
            # Not the token or a key: nothing here that should not be on a screen.
            "llm": {"model": e.cfg.llm.model, "url": e.cfg.llm.base_url,
                    "context": e.cfg.llm.context, "vision": e.cfg.vision.model},
            "bindles": [s.status() for s in e.sessions.values()],
            "turns": list(e.turns)[::-1],  # the latest first
            "timers": [{"label": t.label(), "due": t.due, "bindle": t.bindle}
                       for t in sorted(timers, key=lambda t: t.due)],
            "home": {"description": self.home.description, "notes": self.home.notes,
                     "tools": [t.name for t in self.home.tools]},
            "log": list(self.recent.lines),
        }

    async def _page(self, request: web.Request) -> web.Response:
        # Read each time: it is small, and a change to it shows at the next reload.
        return web.Response(text=PAGE.read_text(encoding="utf-8"), content_type="text/html")

    async def _state(self, request: web.Request) -> web.Response:
        return web.json_response(self.state())
