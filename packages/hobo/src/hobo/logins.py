"""The browsers on other machines let into the dashboard, each by a cookie of its own.

A browser that gives Hobo's token at `/login` is given a random id for its cookie. Hobo
keeps not the id but HMAC(id, token), with when and from where it came
(`config/logins.json`, for its owner alone): neither the file nor a cookie taken from a
browser gives the token away, and a new token lets none of them in. `hobo-logins` lists
them and forgets one or all, which Hobo notices while it runs. The cookie had been
HMAC(token, a constant): the same for every browser, so none could be shut out alone,
and a short token could be found from one by trying.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .config import config_dir, write_private

log = logging.getLogger(__name__)

LOGINS_FILE = "logins.json"
# As long as a browser keeps a cookie at most, and so how long a login is kept.
COOKIE_DAYS = 400
# Kept at most, the oldest forgotten first: each login with the token adds one.
MOST = 100
# How stale when a login was last used may be in the file: not written at each request.
SEEN_EVERY_S = 24 * 3600
BROWSER_MOST = 200  # characters kept of what a browser says it is


@dataclass
class Login:
    key: str  # HMAC(the cookie, the token): which cookie, with which token
    since: float  # when it was given (time.time())
    seen: float  # when it was last used, to a day
    address: str  # where it came from then
    browser: str  # its User-Agent, as far as kept


def _key(cookie: str, token: str) -> str:
    return hmac.new(cookie.encode("utf-8", "surrogatepass"),
                    token.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()


class Logins:
    """The logins in `path`, read anew whenever it changes: by `hobo-logins`, while Hobo
    runs, a browser forgotten is let in no more at its next request."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or config_dir() / LOGINS_FILE
        self._logins: list[Login] = []
        self._read_as: tuple[int, int] | None = None  # the file's time and size when read

    def add(self, token: str, address: str = "", browser: str = "") -> str:
        """Let a browser in that gave `token`: the cookie it is to be given."""
        cookie = secrets.token_urlsafe(32)
        now = time.time()
        logins = self.listed() + [Login(_key(cookie, token), now, now, address,
                                        browser[:BROWSER_MOST])]
        self._save(logins[-MOST:])
        log.info("dashboard: a browser let in, from %s", address or "an unknown address")
        return cookie

    def lets_in(self, cookie: str, token: str) -> bool:
        """Whether `cookie` was given for `token`, and has not been forgotten since."""
        if not (cookie and token):
            return False
        key = _key(cookie, token)
        logins = self.listed()
        for login in logins:
            if hmac.compare_digest(login.key, key):
                if time.time() - login.seen >= SEEN_EVERY_S:
                    login.seen = time.time()
                    self._save(logins)
                return True
        return False

    def listed(self) -> list[Login]:
        """The logins kept, oldest first, past `COOKIE_DAYS` left out."""
        self._read()
        cut = time.time() - COOKIE_DAYS * 86400
        return [Login(**asdict(login)) for login in self._logins if login.since >= cut]

    def forget(self, which: list[int] | None = None) -> int:
        """Forget the logins numbered `which` (from 1, as `listed` gives them), or all:
        how many were forgotten."""
        logins = self.listed()
        kept = [] if which is None else [
            login for n, login in enumerate(logins, 1) if n not in which]
        self._save(kept)
        return len(logins) - len(kept)

    def _read(self) -> None:
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            self._logins, self._read_as = [], None
            return
        as_now = (stat.st_mtime_ns, stat.st_size)
        if as_now == self._read_as:
            return
        try:
            self._logins = [Login(**entry) for entry in
                            json.loads(self.path.read_text(encoding="utf-8"))["logins"]]
        except (OSError, ValueError, KeyError, TypeError) as e:
            # None let in, rather than whoever a damaged file might let in: a browser
            # gives the token again.
            log.warning("%s cannot be read (%s): no browser on another machine is let in "
                        "until it is given the token again", self.path, e)
            self._logins = []
        self._read_as = as_now

    def _save(self, logins: list[Login]) -> None:
        write_private(self.path, json.dumps({"logins": [asdict(x) for x in logins]},
                                            indent=1) + "\n")
        self._logins, self._read_as = logins, None  # read again: the file's time is new
