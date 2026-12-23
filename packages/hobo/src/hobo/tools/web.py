"""Fetching from the web. Redirects followed by hand, for what must look at each address
before it is asked: iCloud's calendar, which is sent the password at each, over HTTPS alone
(`ICloud._ask`), and what is fetched from the internet, from public addresses alone
(`http_get`, for the weather, the news and Wikipedia). Each had a loop of its own for it."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin, urlsplit

REDIRECTS = (301, 302, 303, 307, 308)
USER_AGENT = "hobo/0.1"
TIMEOUT_S = 5  # the longest wait for the next part of an answer
FETCH_SECONDS = 10  # the longest one fetch may take, however the answer trickles in
MAX_BYTES = 5_000_000  # a feed or a news page is far smaller; a bigger answer is refused
MAX_REDIRECTS = 5


class TooManyRedirects(Exception):
    """More redirects than were to be followed."""


def follow(url: str, ask: Callable[[str], Any], check: Callable[[str], None],
           most: int) -> tuple[str, Any]:
    """`ask(url)`, and again at the address each redirect leads to, `most` at most: each
    address given to `check` before it is asked, which raises for one not to be. Returns
    the address that answered and its answer, which may be a redirect with no `location`.
    Raises TooManyRedirects, and what `check` and `ask` raise."""
    for _ in range(most + 1):
        check(url)
        answer = ask(url)
        if answer.status_code not in REDIRECTS or "location" not in answer.headers:
            return url, answer
        answer.close()  # with stream=True, the connection is held until it is
        url = urljoin(url, answer.headers["location"])
    raise TooManyRedirects(f"more than {most} redirects")


class FetchError(Exception):
    """An answer that was refused: from this network, too big or too slow."""


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])  # an IPv6 address may name its link
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def _check_public(url: str) -> None:
    """Refuse an address on this network or this machine.

    Feeds and the pages they link to are written by others: a link or a redirect to the
    router, the Hue bridge or the LLM server must not make Hobo fetch from it.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError(f"not a web address: {url}")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    for *_, sockaddr in socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM):
        if not _is_public(sockaddr[0]):
            raise FetchError(f"{parts.hostname} is not on the internet")


def _public_only(session) -> None:
    """Have `session` refuse to talk to an address that is not on the internet, once it
    has connected to it.

    `_check_public` looks the name up, and the fetch looks it up again: a name that
    answers with an address on the internet the first time and the router's the second
    (DNS rebinding) got through. The address the socket is connected to is the one that
    counts. Through a proxy that is the proxy's, and the proxy looks the name up: then
    `_check_public` is what there is."""
    from requests.adapters import HTTPAdapter
    from urllib3.connection import HTTPConnection, HTTPSConnection
    from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

    def checked(connection: type) -> type:
        class Checked(connection):
            def _new_conn(self):
                sock = super()._new_conn()
                if not _is_public(sock.getpeername()[0]):
                    sock.close()
                    raise FetchError(f"{self.host} is not on the internet")
                return sock

        return Checked

    class Http(HTTPConnectionPool):
        ConnectionCls = checked(HTTPConnection)

    class Https(HTTPSConnectionPool):
        ConnectionCls = checked(HTTPSConnection)

    class Adapter(HTTPAdapter):
        def init_poolmanager(self, *args, **kwargs) -> None:
            super().init_poolmanager(*args, **kwargs)
            self.poolmanager.pool_classes_by_scheme = {"http": Http, "https": Https}

    for scheme in ("http://", "https://"):
        session.mount(scheme, Adapter())


def _read(response, deadline: float) -> bytes:
    """The body, stopped at MAX_BYTES or at the deadline, whichever comes first."""
    if int(response.headers.get("content-length") or 0) > MAX_BYTES:
        raise FetchError("the answer is too large")
    if response.headers.get("content-encoding", "identity").lower() not in ("identity", ""):
        # Asked for as it is: unpacking could make a small answer huge, and slowly.
        raise FetchError("the answer came compressed")
    body = bytearray()
    # read1 returns what has arrived, so a slow trickle still meets the deadline.
    while chunk := response.raw.read1(65536, decode_content=False):
        body += chunk
        if len(body) > MAX_BYTES:
            raise FetchError("the answer is too large")
        if time.monotonic() > deadline:
            raise FetchError("the answer is too slow")
    return bytes(body)


async def http_get(url: str, params: dict | None = None) -> bytes:
    """The body as bytes: a feed names its own encoding, which a guess could get wrong."""
    import requests

    deadline = time.monotonic() + FETCH_SECONDS

    def public(address: str) -> None:  # each hop is checked like the first
        if time.monotonic() > deadline:
            raise FetchError("the answer is too slow")
        _check_public(address)

    def get() -> bytes:
        # The query in the first address alone: a redirect says all of where it leads.
        first = requests.Request("GET", url, params=params).prepare().url or url
        with requests.Session() as session:
            _public_only(session)
            try:
                _, answer = follow(first, lambda address: session.get(
                    address, timeout=TIMEOUT_S, stream=True, allow_redirects=False,
                    headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}),
                    public, most=MAX_REDIRECTS)
            except TooManyRedirects:
                raise FetchError("too many redirects") from None
            with answer:
                answer.raise_for_status()
                return _read(answer, deadline)

    # The thread also stops by itself, at its next read after the deadline.
    return await asyncio.wait_for(asyncio.to_thread(get), FETCH_SECONDS)
