"""The news: headlines read from feeds, and the text of the page a story links to
(`Info.get_news`, `Info.read_more`)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html.parser import HTMLParser

from .base import cap

TITLE_CHARS = 200  # a headline is a line, not an article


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
                title = cap(plain_text(text), TITLE_CHARS)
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
