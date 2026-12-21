"""Answers from outside the home: weather, news, Wikipedia and sums.

Everything a tool returns here is read by the LLM and then spoken, so results
are short and written in words: "4 degrees", never "4°C".
"""

from __future__ import annotations

import ast
import asyncio
import ipaddress
import json
import logging
import math
import operator
import re
import socket
import time
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

from ..config import WeatherConfig
from ..day_words import tomorrow
from .base import DAYS, Tool, ToolError, asker, match_name, turn_number

log = logging.getLogger(__name__)

Fetch = Callable[[str, dict | None], Awaitable[bytes]]

USER_AGENT = "hobo/0.1"
TIMEOUT_S = 5  # the longest wait for the next part of an answer
FETCH_SECONDS = 10  # the longest one fetch may take, however the answer trickles in
MAX_BYTES = 5_000_000  # a feed or a news page is far smaller; a bigger answer is refused
MAX_REDIRECTS = 5
TITLE_CHARS = 200  # a headline is a line, not an article

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
WIKIPEDIA_URL = "https://en.wikipedia.org/w/api.php"
# Wikipedia's API says it could not answer (too busy, too many asking) with an answer of its
# own, which had been taken for one with nothing found: asked once more after this.
WIKIPEDIA_AGAIN_S = 1.0
WIKIPEDIA_PAGE = "https://en.wikipedia.org/wiki/"  # and the title, for a link to send

SHORT = 600  # characters of an answer that is spoken more or less as it is
LONG = 4000  # characters of an article the LLM is to summarise
HEADLINES = 6  # read out in one go, shared between the feeds
FEED_TTL_S = 600  # headlines keep their numbers this long, for "the second one"
MATCHES = 3  # Wikipedia pages offered for one question
PAGES_KEPT = 2 * MATCHES  # looked-up pages that can still be read more of

# A weekday by its name: asked to count the days to Saturday, a small model says "tomorrow".
WHEN = ("now", "today", "tomorrow", "week", *DAYS)
HERE = ("", "home", "here", "at home", "my home", "outside")  # places that mean no place

# Open-Meteo's weather codes (WMO 4677), in words.
SKY = {
    0: "clear sky", 1: "mostly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "light freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain",
    66: "light freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "heavy showers",
    85: "light snow showers", 86: "snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail",
}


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

    def get() -> bytes:
        address, query = url, params
        with requests.Session() as session:
            _public_only(session)
            for _ in range(MAX_REDIRECTS + 1):
                if time.monotonic() > deadline:
                    raise FetchError("the answer is too slow")
                _check_public(address)
                with session.get(address, params=query, timeout=TIMEOUT_S, stream=True,
                                 allow_redirects=False,
                                 headers={"User-Agent": USER_AGENT,
                                          "Accept-Encoding": "identity"}) as r:
                    if r.is_redirect:  # each hop is checked like the first
                        address, query = urljoin(r.url, r.headers["location"]), None
                        continue
                    r.raise_for_status()
                    return _read(r, deadline)
        raise FetchError("too many redirects")

    # The thread also stops by itself, at its next read after the deadline.
    return await asyncio.wait_for(asyncio.to_thread(get), FETCH_SECONDS)


def _wikipedia(title: str) -> str:
    return WIKIPEDIA_PAGE + quote(title.replace(" ", "_"))


def _cap(text: str, limit: int) -> str:
    """Cut at the end of a sentence, so the LLM is not handed half of one."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind(".\n"))
    return cut[: end + 1] if end > limit // 2 else cut.rstrip() + "..."


# --- weather -----------------------------------------------------------------


def _degrees(value: float) -> str:
    n = round(value)
    return f"minus {-n}" if n < 0 else str(n)


def _wind(value: float) -> str:
    return f"wind {round(value)} metres per second"


def _day(daily: dict, i: int) -> str:
    low, high = daily["temperature_2m_min"][i], daily["temperature_2m_max"][i]
    text = (f"{SKY.get(daily['weather_code'][i], 'unsettled')}, "
            f"{_degrees(low)} to {_degrees(high)} degrees")
    wet = daily["precipitation_sum"][i] or 0
    if wet >= 0.5:
        mm = max(1, round(wet))
        text += f", {mm} millimetre{'' if mm == 1 else 's'} of precipitation"
    return text


def describe_weather(forecast: dict, when: str, asked: datetime | None = None) -> str:
    """One of Open-Meteo's forecasts as a sentence or, for the week, a line per day, asked
    for at `asked` by the clock at home."""
    current, daily = forecast["current"], forecast["daily"]
    now = (f"{_degrees(current['temperature_2m'])} degrees, "
           f"{SKY.get(current['weather_code'], 'unsettled')}, {_wind(current['wind_speed_10m'])}")
    if when == "now":
        return f"Right now: {now}."
    if when == "today":
        return f"Right now: {now}. Today as a whole: {_day(daily, 0)}."
    days = [date.fromisoformat(day) for day in daily["time"]]
    # Today by its name too: left as "Today", a model retelling the week calls it some weekday.
    names = [f"Today, {days[0]:%A}", *(f"{day:%A}" for day in days[1:])]
    if when == "week":
        return "\n".join(f"{name}: {_day(daily, i)}." for i, name in enumerate(names))
    # The forecast is seven days long, so every weekday is in it once. Tomorrow by the
    # day at home, where it was asked: in the small hours the day about to begin, and a
    # place far ahead of home may already be in it.
    coming = tomorrow(asked or datetime.now())
    i = (days.index(coming) if coming in days else 1) if when == "tomorrow" else (
        [day.weekday() for day in days].index(DAYS.index(when)))
    name = "Tomorrow" if when == "tomorrow" else names[i]
    return f"{name}: {_day(daily, i)}, {_wind(daily['wind_speed_10m_max'][i])} at most."


# --- news --------------------------------------------------------------------


@dataclass(frozen=True)
class Story:
    title: str
    source: str
    link: str = ""
    summary: str = ""


class _Text(HTMLParser):
    """The paragraphs of a page, and which of them sit inside its <article>."""

    # Their text is not the article's: menus, captions, scripts.
    SKIP = frozenset({"script", "style", "noscript", "figure", "figcaption", "nav", "header",
                      "footer", "aside", "form", "button"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.everything: list[str] = []  # all text, for a snippet with no paragraphs
        self.paragraphs: list[str] = []
        self.in_article: list[str] = []
        self._skip = self._article = 0
        self._open: list[str] | None = None

    def _close_paragraph(self) -> None:
        if self._open is not None:
            text = " ".join("".join(self._open).split())
            if text:
                self.paragraphs.append(text)
                if self._article:
                    self.in_article.append(text)
        self._open = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "article":
            self._article += 1
        elif tag == "p":
            self._close_paragraph()  # a <p> may be left unclosed
            self._open = []

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag == "article":
            self._close_paragraph()
            self._article = max(0, self._article - 1)
        elif tag == "p":
            self._close_paragraph()

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        self.everything.append(data)
        if self._open is not None:
            self._open.append(data)

    def close(self) -> None:
        super().close()
        self._close_paragraph()


def _parsed(html: str) -> _Text:
    parser = _Text()
    parser.feed(html)
    parser.close()
    return parser


def plain_text(html: str) -> str:
    """A feed's summary without its markup."""
    return " ".join(" ".join(_parsed(html).everything).split())


def article_text(html: str) -> str:
    """The running text of a news page, as well as it can be told from the rest."""
    page = _parsed(html)
    inside = [p for p in page.in_article if len(p) >= 40]
    # Short paragraphs are bylines, dates and buttons more often than prose.
    if sum(map(len, inside)) < 200:
        inside = [p for p in page.paragraphs if len(p) >= 40]
    return "\n".join(inside)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_feed(body: bytes, source: str) -> list[Story]:
    """The stories of an RSS or Atom feed, newest first as the feed lists them."""
    stories = []
    for entry in ET.fromstring(body).iter():
        if _local(entry.tag) not in ("item", "entry"):
            continue
        title = link = summary = ""
        for child in entry:
            name, text = _local(child.tag), (child.text or "").strip()
            if name == "title":
                title = _cap(plain_text(text), TITLE_CHARS)
            elif name == "link":
                # RSS has the address as text; Atom as an attribute, one link per purpose.
                if text:
                    link = text
                elif child.get("rel", "alternate") == "alternate":
                    link = child.get("href", "")
            elif name in ("description", "summary") or (name == "content" and not summary):
                summary = plain_text(text)
        if title:
            stories.append(Story(title, source, link, summary))
    return stories


# --- sums --------------------------------------------------------------------

_OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
    ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos,
}
_EXAMPLE = "Use numbers with + - * / ** and brackets, for example 0.15 * 240."
# Every number on the way to an answer stays within this, so none is costly to work out
# (each fits in a few hundred bits) and none is too long to say.
LARGEST = 1e100
MOST_PLACES = 15  # what round() may round to, either side of the decimal point


def _round(value: float, places: float | None = None) -> float:
    if places is None:
        return round(value)
    # round(1, -10**9) would first work out 10 to the power of a billion.
    if not isinstance(places, int) or abs(places) > MOST_PLACES:
        raise ToolError(f"Round to a whole number of places, at most {MOST_PLACES}.")
    return round(value, places)


_FUNCTIONS = {"sqrt": math.sqrt, "round": _round, "abs": abs}


def _checked(value: float) -> float:
    """A number that can be said, or a refusal."""
    if isinstance(value, complex):  # (-8) ** (1/3)
        raise ToolError("That has no answer in ordinary numbers. For the root of a negative "
                        "number, take the root of the positive number and make it negative.")
    if isinstance(value, float) and math.isnan(value) or abs(value) > LARGEST:
        raise ToolError("The result is too large.", final=True)
    return value


def _value(node: ast.AST) -> float:
    """Work out one part of a sum. Anything but arithmetic is refused, not run."""
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return _checked(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        left, right = _value(node.left), _value(node.right)
        # A power's size is known before it is worked out: its number of digits.
        if (isinstance(node.op, ast.Pow) and left
                and right * math.log10(abs(left)) > math.log10(LARGEST)):
            raise ToolError("That power is too large to work out.", final=True)
        return _checked(_OPERATORS[type(node.op)](left, right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPERATORS:
        return _checked(_OPERATORS[type(node.op)](_value(node.operand)))
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCTIONS and not node.keywords):
        return _checked(_FUNCTIONS[node.func.id](*(_value(a) for a in node.args)))
    raise ToolError(f"Not a sum that can be worked out. {_EXAMPLE}")


def _as_python(expression: str) -> str:
    """The ways a sum gets written that are not Python's."""
    s = expression.replace("×", "*").replace("÷", "/").replace("^", "**").replace("−", "-")
    s = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s)  # 1,000
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%\s*of\b", r"(\1/100)*", s, flags=re.IGNORECASE)  # 15% of 240
    return re.sub(r"(\d+(?:\.\d+)?)\s*%(?!\s*[\d(])", r"(\1/100)", s)  # a percentage at the end


def work_out(expression: str) -> str:
    if len(expression) > 200:
        raise ToolError("That is too long to work out.", final=True)
    try:
        value = _value(ast.parse(_as_python(expression).strip(), mode="eval").body)
    except ToolError:
        raise
    except ZeroDivisionError:
        raise ToolError("That divides by zero.", final=True) from None
    except OverflowError:
        raise ToolError("The result is too large.", final=True) from None
    except Exception:  # noqa: BLE001 - a syntax error, sqrt(-1), too deep: all the same here
        raise ToolError(f"Not a sum that can be worked out. {_EXAMPLE}") from None
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        value = int(value)
    if isinstance(value, float):
        tiny_or_huge = abs(value) >= 1e15 or 0 < abs(value) < 1e-6
        return f"{value:.6g}" if tiny_or_huge else f"{value:.6f}".rstrip("0").rstrip(".")
    return str(value)


# --- the tools ---------------------------------------------------------------

_ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth")
# Words that can come with a position and still mean only the position: "the second one".
_POINTING = frozenset({"the", "one", "story", "headline", "article", "item", "news", "about",
                       "more", "tell", "me", "on", "that"})


class Info:
    """What was last served is kept here, shared by all bindles like the home itself."""

    def __init__(self, weather: WeatherConfig | None = None, feeds: dict[str, str] | None = None,
                 *, fetch: Fetch = http_get, clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = datetime.now) -> None:
        self.weather = weather or WeatherConfig()
        self.feeds = feeds or {}
        self._fetch, self._clock, self._now = fetch, clock, now
        self._stories: list[Story] = []  # the headlines as last numbered
        self._stories_at: float | None = None
        self._pages: list[str] = []  # titles of looked-up pages, newest last
        # The address of the page or the article each bindle had read last, with the turn
        # (`turn_number`) it was read in: for "send that to my phone" in the turn after.
        self._read: dict[str, tuple[int, str]] = {}

    def _note_read(self, link: str) -> None:
        self._read[asker.get()] = (turn_number.get(), link)

    def read_last(self) -> str:
        """The address of what this bindle's last turn read about, or "" if it read none."""
        when, link = self._read.get(asker.get(), (0, ""))
        return link if when and when == turn_number.get() - 1 else ""

    async def _get(self, what: str, url: str, params: dict | None = None) -> bytes:
        try:
            return await self._fetch(url, params)
        except Exception as e:  # noqa: BLE001 - whatever went wrong, the LLM hears the same
            log.warning("could not fetch %s: %s", url, e)
            # Final, and said outright: with no answer to give, the model must not make one up.
            raise ToolError(f"Could not reach {what}. Say so; do not answer from memory.",
                            final=True) from None

    async def _json(self, what: str, url: str, params: dict) -> dict:
        try:
            return json.loads(await self._get(what, url, params))
        except ValueError:
            raise ToolError(f"Got no usable answer from {what}.", final=True) from None

    async def get_weather(self, when: str | None = "today", place: str | None = "") -> str:
        # A model may send null for "left out", and a number for a place with one in it.
        when, place = when or "today", str(place or "")
        if when not in WHEN:
            raise ToolError(f"Unknown 'when': {when}. Use one of: {', '.join(WHEN)}")
        latitude, longitude, where = self.weather.latitude, self.weather.longitude, ""
        if place.strip().lower() not in HERE:
            found = (await self._json("the weather service", GEOCODING_URL, {
                "name": place.strip(), "count": 1, "language": "en", "format": "json",
            })).get("results")
            if not found:
                raise ToolError(f"No place called '{place}' was found.", final=True)
            latitude, longitude = found[0]["latitude"], found[0]["longitude"]
            where = ", ".join(p for p in (found[0].get("name"), found[0].get("country")) if p)
        forecast = await self._json("the weather service", FORECAST_URL, {
            "latitude": latitude, "longitude": longitude,
            "current": "temperature_2m,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
                     "wind_speed_10m_max",
            "wind_speed_unit": "ms", "timezone": "auto", "forecast_days": 7,
        })
        try:
            text = describe_weather(forecast, when, self._now())
        except (KeyError, IndexError, TypeError, ValueError):
            raise ToolError("Got no usable answer from the weather service.", final=True) from None
        return f"In {where}. {text}" if where else text

    async def _load_stories(self) -> list[Story]:
        fresh = self._stories_at is not None and self._clock() - self._stories_at < FEED_TTL_S
        if fresh:
            return self._stories
        bodies = await asyncio.gather(
            *(self._fetch(url, None) for url in self.feeds.values()), return_exceptions=True
        )
        per_feed: list[list[Story]] = []
        for (source, url), body in zip(self.feeds.items(), bodies):
            try:
                if isinstance(body, BaseException):
                    raise body
                # In a thread: a feed of a few megabytes would hold up every bindle.
                per_feed.append(await asyncio.to_thread(parse_feed, body, source))
            except Exception as e:  # noqa: BLE001 - the other feeds still count
                log.warning("could not read the feed %s (%s): %s", source, url, e)
        # A turn each, so one busy feed does not fill the list.
        stories = [feed[i] for i in range(HEADLINES) for feed in per_feed if i < len(feed)]
        if not stories:
            raise ToolError("Could not reach any of the news feeds.", final=True)
        self._stories, self._stories_at = stories[:HEADLINES], self._clock()
        return self._stories

    async def get_news(self) -> str:
        stories = await self._load_stories()
        return "\n".join(f"{n}. {s.title.rstrip('.')}, from {s.source}."
                         for n, s in enumerate(stories, 1))

    async def look_up(self, query: str) -> str:
        # A few pages, not the top one: for a question in plain words ("who is the
        # king of Sweden") Wikipedia's search often puts the right page second.
        params = {
            "action": "query", "format": "json", "generator": "search", "gsrsearch": query,
            "gsrlimit": MATCHES, "prop": "extracts", "exintro": 1, "explaintext": 1,
            "exsentences": 2, "exlimit": MATCHES, "redirects": 1,
        }
        answer = await self._json("Wikipedia", WIKIPEDIA_URL, params)
        if "error" in answer:
            await asyncio.sleep(WIKIPEDIA_AGAIN_S)
            answer = await self._json("Wikipedia", WIKIPEDIA_URL, params)
        if "error" in answer:
            error = answer["error"] if isinstance(answer["error"], dict) else {}
            log.warning("Wikipedia did not answer %r: %s", query, answer["error"])
            raise ToolError(f"Wikipedia did not answer ({error.get('code') or 'an error'}). Say "
                            "so; do not answer from memory.", final=True)
        pages = answer.get("query", {}).get("pages", {})
        found = [p for p in sorted(pages.values(), key=lambda p: p.get("index", 0))
                 if p.get("extract", "").strip()]
        if not found:
            # What it sent, for when it had something after all.
            log.info("Wikipedia has nothing on %r: %s", query, json.dumps(answer)[:500])
            raise ToolError(f"Wikipedia has nothing on '{query}'. Say so; do not answer from "
                            "memory.", final=True)
        titles = [p["title"] for p in found]
        self._note_read(_wikipedia(titles[0]))
        # The best match last, where `read_more` looks first.
        kept = [t for t in self._pages if t not in titles]
        self._pages = [*kept, *reversed(titles)][-PAGES_KEPT:]
        return "\n".join(_cap(f"{p['title']}: {' '.join(p['extract'].split())}", SHORT // 2)
                         for p in found)

    def _find(self, item: str) -> Story | str:
        """What `item` points at: a headline by number or title, or a looked-up page."""
        if not self._stories and not self._pages:
            raise ToolError("Nothing to read more of yet. Get the news or look something up first.")
        # A position only when that is all that was said: a headline can hold a number too.
        said = item.strip().lower()
        words = set(re.findall(r"\w+", said))
        # Alone ("2", "number 2") or as the headline was listed ("2. Title, from Source").
        number = (re.fullmatch(r"(?:number|headline|story|#)?\s*(\d+)\.?", said)
                  or re.match(r"(\d+)[.:)]\s", said))
        # An ordinal only with words that point ("the second one"): "second ferry line" is
        # a headline's title.
        position = int(number[1]) if number else next(
            (n for n, word in enumerate(_ORDINALS, 1) if word in words
             and words - {word} <= _POINTING), None)
        if position is not None and 1 <= position <= len(self._stories):
            return self._stories[position - 1]
        # The newest page first: it is the one the conversation is about.
        choices: list[Story | str] = [*self._stories, *reversed(self._pages)]
        found = match_name(item, choices, lambda c: c if isinstance(c, str) else c.title)
        if found is None:
            known = "; ".join(c if isinstance(c, str) else c.title for c in choices)
            raise ToolError(f"Nothing like '{item}' has been mentioned. There is: {known}")
        return found

    async def read_more(self, item: str) -> str:
        found = self._find(str(item))  # "the headline's number" may come as a number: 2
        if isinstance(found, str):
            pages = (await self._json("Wikipedia", WIKIPEDIA_URL, {
                "action": "query", "format": "json", "titles": found, "prop": "extracts",
                "explaintext": 1, "exlimit": 1, "redirects": 1,
            })).get("query", {}).get("pages", {})
            text = next(iter(pages.values()), {}).get("extract", "").strip()
            if not text:
                raise ToolError(f"Wikipedia has no more on '{found}'.", final=True)
            self._note_read(_wikipedia(found))
            return _cap(f"{found}:\n{text}", LONG)
        text = ""
        if found.link.startswith(("http://", "https://")):
            try:
                page = await self._fetch(found.link, None)
                # In a thread: a page of a few megabytes would hold up every bindle.
                text = await asyncio.to_thread(article_text, page.decode("utf-8", "replace"))
            except Exception as e:  # noqa: BLE001 - the feed's own summary may still do
                log.warning("could not fetch %s: %s", found.link, e)
        text = text if len(text) >= 200 else found.summary
        if not text:
            raise ToolError("Could not read that article.", final=True)
        if found.link.startswith(("http://", "https://")):
            self._note_read(found.link)
        return _cap(f"{found.title} ({found.source}):\n{text}", LONG)

    async def calculate(self, expression: str) -> str:
        return f"{expression.strip()} = {work_out(expression)}"

    def tools(self) -> list[Tool]:
        tools = []
        if self.weather.configured:
            tools.append(Tool(
                "get_weather",
                # The hint is here and not in the system prompt: there it cost a music command.
                "The weather now, or the forecast for a day or the week ahead. "
                "Say it in words: 'minus 3 degrees', never '-3°C'.",
                {
                    "type": "object",
                    "properties": {
                        "when": {"type": "string", "enum": list(WHEN)},
                        "place": {"type": "string",
                                  "description": "A town. Leave out for the weather at home"},
                    },
                },
                self.get_weather,
            ))
        if self.feeds:
            tools.append(Tool(
                "get_news",
                "Today's news headlines, in order. Say them as plain sentences.",
                {"type": "object", "properties": {}},
                self.get_news,
            ))
        return [
            *tools,
            Tool(
                "look_up",
                "Look up a person, place, thing or event on Wikipedia. It gives the closest "
                "pages: answer from the one that fits.",
                {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
                self.look_up,
            ),
            Tool(
                "read_more",
                "The full text behind a headline or a looked-up page, for 'tell me more'. "
                "Summarise it in a few sentences.",
                {
                    "type": "object",
                    "properties": {"item": {
                        "type": "string",
                        "description": "The headline's number or title, or the page's title",
                    }},
                    "required": ["item"],
                },
                self.read_more,
            ),
            Tool(
                "calculate",
                "Work out arithmetic. Always use it for sums, percentages and conversions.",
                {
                    "type": "object",
                    "properties": {"expression": {
                        "type": "string", "description": "For example 0.15 * 240",
                    }},
                    "required": ["expression"],
                },
                self.calculate,
            ),
        ]
