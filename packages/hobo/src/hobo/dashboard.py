"""A web page that shows what Hobo is doing: the bindles connected, what was last heard
and answered and how long it took, the timers, the home and the log.

It only shows. Nothing can be said or changed through it, so a page that got a browser
to ask for it could do no harm, and could not read the answer either: see `_guard`.
It tells what is said in the home, though. It is served to this machine alone, or,
with `[server] dashboard_host`, to other machines over HTTPS (`tls.py`), which see what
it shows once they have given Hobo's token.

The page is built from `packages/hobo/dashboard/` (React and shadcn/ui, see the README
there) into `dashboard_dist/` beside this file, which is in git: Hobo serves what is
there and needs no Node to run.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import time
from collections import deque
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

from .logins import COOKIE_DAYS, Logins
from .tls import local_name
from .tokens import Trying, same_token, slowly

if TYPE_CHECKING:
    import ssl
    from collections.abc import Callable, Iterable

    from .devices import Home
    from .pipeline import Engine
    from .timers import Timer

log = logging.getLogger(__name__)

BUILT = Path(__file__).with_name("dashboard_dist")
KEPT_LINES = 200  # of the log
# The most of a line of the log kept, in characters: a long reply fits. A line may hold
# what someone not let in sent, as long as a picture: 200 of them kept 800 MB.
MOST_SAID = 4000
# How old what the speakers are playing may be before they are asked again. The lights
# cost nothing to show: their systems tell of every change. A speaker has to be asked.
MUSIC_EVERY_S = 5
# How often what is shown is made anew while a page's stream (`/events`) is open, for
# each to be sent what changed, and how long a stream may be quiet: a line then tells the
# page Hobo is still there.
EVENTS_EVERY_S = 0.25
QUIET_S = 10
# How long a page may take to take in one message before it is let go of: longer than
# it waits on a silent stream before it opens another (`SILENT_MS` in state.ts, 25 s), or
# a page on a poor line would be sent everything again and again. A phone gone from the
# Wi-Fi without a word would otherwise keep its connection, and what was written to it,
# until TCP gives up on it, which can take many minutes.
STUCK_S = 30
# How often the bindles with a token of their own are read again: from secrets.toml, which
# is not worth reading at every look a page's stream takes.
KNOWN_EVERY_S = 5
# The only names a browser on this machine reaches the dashboard by.
LOCAL = {"127.0.0.1", "localhost", "[::1]"}
# What a browser on another machine is given once it has given Hobo's token, to show
# with every request after: an id of its own (`Logins`), of no more use once it is
# forgotten (`hobo-logins`) or the token is changed. As long as a browser keeps a cookie.
# `__Host-`: a browser takes it only over HTTPS and from this name itself, so a page on
# another machine of the home cannot set one of its own for Hobo's.
COOKIE = "__Host-hobo"
# The most a request may send: the token, in a line of JSON.
MOST_SENT = 4096
# How long the token may take to arrive. A line of JSON takes a moment; one sent more
# slowly than this is given up on (aiohttp would wait for ever).
SENDING_S = 5.0
# What anyone may have without the token: the page, which then asks for it, and
# the certificate to trust Hobo by.
OPEN = {"/", "/login", "/hobo-ca.crt"}
# The page's script, style and fonts are files of its own, and it fetches from nowhere
# else. Styles may also be inline: the components set some on the elements themselves.
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
          "font-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
          "form-action 'none'; frame-ancestors 'none'")


HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": POLICY}
# The files the page is made of, kept by the browser for a year and not asked for again:
# each is named by what is in it (`index-BI4TlaBH.js`, as Vite names them), so a new build
# is new names in a new index.html, which is never kept. With `no-store` they were all
# fetched again at every load, some 924 kB, on a phone too.
KEPT_ASSET = "max-age=31536000, immutable"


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
        if len(said) > MOST_SAID:
            said = said[:MOST_SAID] + "..."
        # Numbered, so that a page that has the lines up to one is sent those after.
        self._count += 1
        self.lines.append({"n": self._count, "at": record.created,
                           "level": record.levelname.lower(), "from": record.name,
                           "said": said})


def _loopback(address: str | None) -> bool:
    try:
        return address is not None and ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def _label(timer: Timer) -> str:
    """What a timer is called beside its icon, which says what kind it is: a named alarm or
    timer by its name alone ("wake up", "pasta"), a reminder by what it reminds of ("call
    mom"). "Pasta timer" and "reminder: call mom" said it twice. The model is still told
    them so (`Timer.title`): it has no icon."""
    if timer.kind == "reminder":
        return timer.reminder or "reminder"
    if timer.kind in ("alarm", "timer") and timer.called():
        return timer.called()
    return timer.title()


def _this_machine(request: web.Request) -> bool:
    """Asked for by this machine, by one of its own names. A page anywhere can make a
    browser ask 127.0.0.1 for something, and is kept from reading the answer only as
    long as the browser takes it for another site's. A name of the page's own that is
    pointed here (DNS rebinding) gets round that, and is turned away by this. The name
    alone would not do once the dashboard is served beyond this machine: another one
    can send any.

    So whatever reaches it from this machine sees it all. A program here that passes on
    what others ask (a reverse proxy, an SSH tunnel) lets them in as this machine: reach
    the dashboard from elsewhere with `dashboard_host` and the token instead."""
    host = request.host.rsplit(":", 1)[0] if not request.host.endswith("]") else request.host
    return host in LOCAL and _loopback(request.remote)


def _from_its_own_page(request: web.Request) -> bool:
    """Whether a request is one the dashboard's own page may have sent, and not a page of
    another site open in a browser at home: posting guesses of the token, it would tell a
    right one by its being answered at once.

    A form of another site can send the token as text, and its script can send anything a
    form can without the browser asking Hobo first; JSON it cannot. And a browser says
    where a request comes from: by `Sec-Fetch-Site`, or by `Origin` if it is older.
    A request with neither comes from no browser. The page's name cannot be another
    site's pointed here (DNS rebinding): beyond this machine it is served over HTTPS, by a
    certificate for Hobo's names alone."""
    if request.content_type != "application/json":
        return False
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None:
        return site == "same-origin"
    origin = request.headers.get("Origin")
    return origin is None or origin == f"{request.scheme}://{request.host}"


class Dashboard:
    """Serves the page and what it shows: all of it at `/state`, and at `/events` as a
    stream the page keeps open, down which goes each part when it changes. Any free
    port if `port` is 0."""

    def __init__(self, engine: Engine, home: Home, port: int, pretend: bool = False,
                 host: str = "127.0.0.1", tls: ssl.SSLContext | None = None,
                 authority: bytes | None = None,
                 known: Callable[[], Iterable[str]] = tuple,
                 logins: Logins | None = None) -> None:
        """Served to this machine alone, or with `tls` to others too, who give the token
        and may fetch `authority`, the certificate to trust Hobo by. `known`: the bindles
        with a token of their own, which are shown when they are not connected. `logins`:
        the browsers on other machines let in by the token; with none, none is."""
        self.engine, self.home, self.port, self.pretend = engine, home, port, pretend
        self.known, self._known, self._known_at = known, [], 0.0
        self.host, self.tls, self.authority = host, tls, authority
        self.logins = logins
        # The addresses a token given by is being looked at, or a wrong one answered: one
        # at a time from each. One at a time in all, a page anywhere that sent wrong ones
        # kept the owner's own browser out.
        self._trying = Trying()
        self.recent = Recent()
        self.started = time.time()
        self._runner: web.AppRunner | None = None
        self._music: list[dict] = []  # what each speaker was doing when last asked
        self._music_at = 0.0
        self._asking: asyncio.Task | None = None
        self._streams: set[asyncio.Task] = set()  # the pages being sent to
        # What `_produce` makes for them all: each part as JSON with the tick it last
        # changed at, and the log's lines as JSON by their numbers. Empty while it is not
        # running, and until it has made them once.
        self._producer: asyncio.Task | None = None
        # Never counted from 0 again: a stream that outlives one run of `_produce` (it was
        # being written to as that ended) is to be sent all of the next.
        self._tick = 0
        self._shown: dict[str, tuple[int, str]] = {}
        self._lines: deque[tuple[int, str]] = deque(maxlen=KEPT_LINES)
        self._ticked = asyncio.Event()  # set once the next tick is made
        # The turns as last made into JSON, and by which latest turn (`_turns_text`).
        self._turns_as: tuple[dict | None, int, str] | None = None

    async def start(self) -> None:
        app = web.Application(middlewares=[self._guard], client_max_size=MOST_SENT)
        app.router.add_get("/", self._page)
        app.router.add_get("/assets/{name}", self._asset)
        app.router.add_get("/login", self._may_see)
        app.router.add_post("/login", self._login)
        app.router.add_get("/hobo-ca.crt", self._authority)
        app.router.add_get("/state", self._state)
        app.router.add_get("/events", self._events)
        app.router.add_get("/conversation/{bindle}", self._conversation)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, self.host, self.port, ssl_context=self.tls).start()
        except BaseException:
            await runner.cleanup()
            raise
        self.port = runner.addresses[0][1]
        self._runner = runner
        logging.getLogger().addHandler(self.recent)
        if self.tls:
            name = self.host if self.host not in ("0.0.0.0", "::") else local_name()
            log.info("dashboard at https://%s:%d", name, self.port)
        else:
            log.info("dashboard at http://127.0.0.1:%d", self.port)

    async def close(self) -> None:
        logging.getLogger().removeHandler(self.recent)
        if self._asking:
            self._asking.cancel()
        if self._producer:
            self._producer.cancel()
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

    def _away(self) -> list[dict]:
        """The bindles with a token of their own that are not connected, each with what
        its lights show as far as Hobo can tell, offline, and the last hello as it that was
        turned away for a wrong token since it was last let in, if any: from where and
        when (`TurnedAway`). Shown as the bindle turned away, red, it said a board had a
        wrong token whenever anyone on the network sent a hello with its name. A board
        that refused Hobo's certificate is only offline here: it never said who it was."""
        if time.monotonic() >= self._known_at:
            self._known = sorted(self.known())
            self._known_at = time.monotonic() + KNOWN_EVERY_S
        e = self.engine
        return [{"name": n, "light": "offline",
                 "refused": asdict(hello) if (hello := e.turned_away.get(n)) else None}
                for n in self._known if n not in e.sessions]

    def _chat(self) -> dict | None:
        """The Telegram chat, shown beside the bindles: whether it is answering, what keeps
        it from Telegram if anything does, and its conversation's figures. None without
        [telegram]. Its turns are among the bindles' (`Chat.record`)."""
        chat = self.engine.chat
        if chat is None:
            return None
        return {"name": chat.name, "doing": "thinking" if chat.busy() else "idle",
                "trouble": chat.trouble,
                "talk": self.engine.assistant_for(chat.name).status()}

    def _parts(self) -> dict:
        """All that is shown but the log and the time, each under its name: what the
        streams send one by one as they change."""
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
            "away": self._away(),
            "chat": self._chat(),
            "turns": list(e.turns)[::-1],  # the latest first
            # Each by its kind, and set by how long (counted down) or for a time of day
            # (`length` 0), and when it comes back: an alarm looked like any timer. And
            # what it does then, the command it runs or the words it says: a model can
            # fill in a command no one asked for.
            "timers": [{"label": _label(t),
                        "kind": t.kind, "again": t.again(),
                        "length": t.length, "due": t.due, "bindle": t.bindle,
                        "command": t.command,
                        "says": "" if t.kind == "command" else t.announcement()}
                       for t in sorted(timers, key=lambda t: t.due)],
            # The coming week as last read, not asked for here: this is made every quarter
            # of a second while a page is open. None without [icloud].
            "calendar": self.home.calendar.shown() if self.home.calendar else None,
            "home": {"description": self.home.description, "notes": self.home.notes,
                     "tools": [t.name for t in self.home.tools], "rooms": self.rooms()},
        }

    async def _conversation(self, request: web.Request) -> web.Response:
        """What the model holds of one bindle's conversation, or the Telegram chat's, and
        the prompt before it. Asked for when someone opens it: it is long, and not for
        every page."""
        name, e = request.match_info["bindle"], self.engine
        if session := e.sessions.get(name):
            assistant = session.assistant
        elif e.chat is not None and name == e.chat.name:
            assistant = e.assistant_for(name)
        else:
            raise web.HTTPNotFound(text="No such bindle is connected.")
        return web.json_response(assistant.transcript())

    async def _produce(self) -> None:
        """Makes what is shown once a tick for all the pages' streams, and only while
        there is one (`_streams`), which each send from. Made by each stream for itself,
        it was made as many times over as there were pages, on the loop the voice runs on:
        some 0.2 to 0.6 ms a tick each with the pretend home and 50 turns, most of it the
        turns made into JSON."""
        try:
            while self._streams:
                self._make()
                ticked, self._ticked = self._ticked, asyncio.Event()
                ticked.set()
                await asyncio.sleep(EVENTS_EVERY_S)
        except Exception:
            # Every stream ends, as one did when it failed to make it for itself; the pages
            # open theirs again, which starts this anew. Said once, not for each page.
            log.exception("dashboard: what it shows could not be made")
        finally:
            # Not kept with no page to send it to: by the next one it would be old.
            self._shown.clear()
            self._lines.clear()
            # Any stream still waiting wakes to find this ended (`_events`).
            self._ticked.set()
            self._ticked = asyncio.Event()

    def _make(self) -> None:
        """One tick of `_produce`: each part made into JSON, and marked with this tick if
        it is not what it was; and the lines the log has gained."""
        self._tick += 1
        for name, part in self._parts().items():
            text = self._turns_text(part) if name == "turns" else json.dumps(part)
            if (was := self._shown.get(name)) is None or was[1] != text:
                self._shown[name] = (self._tick, text)
        # Copied whole first, in one step: the speakers' threads log too, and a deque
        # added to while it is gone through stops that with an error.
        last = self._lines[-1][0] if self._lines else 0
        self._lines.extend((entry["n"], json.dumps(entry)) for entry in list(self.recent.lines)
                           if entry["n"] > last)

    def _turns_text(self, turns: list[dict]) -> str:
        """The turns, the latest first, as JSON: made again only once another turn has
        been added. Made at every tick, they were two thirds of its cost (0.09 of 0.13 ms,
        with the pretend home and 50 turns), and change only as a turn ends. A turn is not
        changed once it is kept, and turns are only added, the oldest falling off once
        there are enough: so with the same latest turn, held here, and as many, they are
        as they were."""
        latest = turns[0] if turns else None
        if self._turns_as is None or self._turns_as[0] is not latest \
                or self._turns_as[1] != len(turns):
            self._turns_as = (latest, len(turns), json.dumps(turns))
        return self._turns_as[2]

    def _news(self, seen: int, line: int) -> tuple[list[str], int, int]:
        """What is new to a page sent the parts as they were at tick `seen` (all of them
        if 0) and the log up to line `line`: the message's fields as JSON, as `json.dumps`
        writes them, and the tick and line it is then up to."""
        fields = [f"{json.dumps(name)}: {text}" for name, (changed, text) in self._shown.items()
                  if changed > seen]
        # The log the first time even if it has no lines: all is sent.
        if not seen or (self._lines and self._lines[-1][0] > line):
            lines = [text for n, text in self._lines if n > line]
            fields.append(f'"log": [{", ".join(lines)}]')
            line = self._lines[-1][0] if self._lines else line
        return fields, self._tick, line

    async def _events(self, request: web.Request) -> web.StreamResponse:
        """What `/state` holds, as server-sent events for as long as the page stays:
        first all of it, then each part when it is no longer what was sent, and the
        lines the log has gained. Every message carries the time, for the page to count
        timers down by Hobo's clock. A page that asked every second was sent the whole
        log every second.

        Sent from what `_produce` makes for all pages. A page slower than the ticks (a
        phone on a poor line) is sent, once it has taken in the message before, what
        changed since: not each tick it missed, and nothing is kept for it but how far it
        is. It has a stream of its own, and holds up no other; one that takes in nothing
        for `STUCK_S` is let go of. A part that changed and changed back meanwhile may be
        sent again as it was."""
        response = web.StreamResponse(headers={**HEADERS, "Content-Type": "text/event-stream"})
        await response.prepare(request)
        me = asyncio.current_task()
        self._streams.add(me)
        if self._producer is None or self._producer.done():
            self._producer = asyncio.get_running_loop().create_task(self._produce())
        seen, line, said_at = 0, 0, 0.0  # the tick it was sent up to, and the line of the log
        try:
            # Until the page is gone, which is otherwise only found out by writing
            # to it: a quiet home would keep a closed page's stream for a while.
            while request.transport is not None and not request.transport.is_closing():
                # Taken before writing: if ticks are made meanwhile, it is set, and the page
                # is sent the last of them at once.
                ticked = self._ticked
                if self._shown:  # made since `_produce` started
                    fields, seen, line = self._news(seen, line)
                    if fields or time.monotonic() - said_at > QUIET_S:
                        fields.append(f'"now": {json.dumps(time.time())}')
                        message = "{" + ", ".join(fields) + "}"
                        async with asyncio.timeout(STUCK_S):
                            await response.write(f"data: {message}\n\n".encode())
                        said_at = time.monotonic()
                await ticked.wait()
                if self._producer.done():
                    break  # it failed, and said so
        except TimeoutError:
            # With what was written to it, which it would otherwise keep until TCP gave up.
            log.info("dashboard: a page at %s took in nothing for %g s and is let go of",
                     request.remote, STUCK_S)
            if request.transport is not None:
                request.transport.abort()
        except (ConnectionError, asyncio.CancelledError):
            pass  # the page was closed, or Hobo is stopping
        finally:
            self._streams.discard(me)
        return response

    @web.middleware
    async def _guard(self, request: web.Request, handler):
        """This machine sees all; served beyond it, a browser that has given the token
        does too, and any other the page alone, which asks for the token. Every answer
        has `HEADERS`, a refusal too: it is a page of Hobo's as much as any. Only how long
        it may be kept is the handler's to say, where it says (`_asset`)."""
        try:
            if not self._may(request):
                if not self.tls:
                    raise web.HTTPForbidden(text="The dashboard is only for this machine.")
                if request.path not in OPEN and not request.path.startswith("/assets/"):
                    raise web.HTTPUnauthorized(text="Hobo's token is needed to see this.")
            response = await handler(request)
        except web.HTTPException as refused:
            refused.headers.update(HEADERS)  # a file not found is not kept: no-store
            raise
        if not response.prepared:  # the stream sent its own with its first line
            kept = response.headers.get("Cache-Control")
            response.headers.update(HEADERS)
            if kept:
                response.headers["Cache-Control"] = kept
        return response

    def _may(self, request: web.Request) -> bool:
        if _this_machine(request):
            return True
        return bool(self.tls and self.logins) and self.logins.lets_in(
            request.cookies.get(COOKIE, ""), self.engine.cfg.server.token)

    async def _may_see(self, request: web.Request) -> web.Response:
        """Whether this browser may see what the dashboard shows, or must give the token."""
        if not self._may(request):
            raise web.HTTPUnauthorized(text="Hobo's token is needed to see this.")
        return web.Response(status=204)

    @staticmethod
    async def _given(request: web.Request) -> object:
        """The token a request gives, read in at most `SENDING_S`."""
        try:
            async with asyncio.timeout(SENDING_S):
                return (await request.json())["token"]
        except TimeoutError:
            raise web.HTTPRequestTimeout(text="The token took too long to send.") from None
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest(text='Expected {"token": "..."}.') from None

    async def _check_token(self, given: object, address: str = "") -> None:
        """Raises unless `given` is Hobo's token; slowly, if it is another, and said in
        the log with the `address` it came from."""
        if not same_token(given, self.engine.cfg.server.token):
            log.warning("dashboard: a wrong token, from %s", address or "an unknown address")
            await slowly()
            raise web.HTTPUnauthorized(text="That is not Hobo's token.")

    async def _login(self, request: web.Request) -> web.Response:
        """Takes Hobo's token from a browser on another machine, from the dashboard's own
        page alone (`_from_its_own_page`), and gives it the cookie that lets it see the
        rest. Changes nothing of Hobo's."""
        if not self.tls:
            raise web.HTTPNotFound  # this machine sees it without
        if not _from_its_own_page(request):
            raise web.HTTPForbidden(text="Hobo takes its token from its own page alone.")
        # Read before the turn is taken: one that sent its length and never the token
        # kept every other browser out for as long as it stayed connected.
        given = await self._given(request)
        address = request.remote or ""
        if address in self._trying:
            raise web.HTTPTooManyRequests(text="Another token is being tried: try again in a "
                                               "moment.")
        async with self._trying.held(address):
            await self._check_token(given, address)
        cookie = self.logins.add(self.engine.cfg.server.token, address,
                                 request.headers.get("User-Agent", ""))
        response = web.Response(status=204)
        # Never sent but over HTTPS, nor with a request another site's page makes, and
        # not for the page's script to read.
        response.set_cookie(COOKIE, cookie, max_age=COOKIE_DAYS * 86400, path="/",
                            secure=True, httponly=True, samesite="Strict")
        return response

    async def _authority(self, request: web.Request) -> web.Response:
        """The certificate a phone or computer is to trust Hobo by, to install."""
        if not self.authority:
            raise web.HTTPNotFound
        return web.Response(body=self.authority, content_type="application/x-x509-ca-cert",
                            headers={"Content-Disposition": 'attachment; filename="hobo-ca.crt"'})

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
        return web.FileResponse(path, headers={"Cache-Control": KEPT_ASSET})

    async def _state(self, request: web.Request) -> web.Response:
        return web.json_response(self.state())
