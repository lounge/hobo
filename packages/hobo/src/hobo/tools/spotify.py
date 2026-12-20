"""Spotify's catalogue and the user's playlists, read through Sonos.

Sonos speakers have their own link to the user's Spotify account, the one the
Sonos app browses with. This uses the same link, so no Spotify developer app is
needed, and what it finds can be queued on the speakers directly.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Iterator
from dataclasses import dataclass

from ..config import config_dir

log = logging.getLogger(__name__)

PAGE = 100  # most entries the service returns per request
SHUFFLE_PAGES = 2  # random pages of a long playlist read before the music starts


@dataclass(frozen=True)
class Item:
    kind: str  # "playlist" | "album" | "artist" | "track"
    title: str
    id: str  # e.g. spotify:playlist:..., spotify:track:...
    artist: str = ""
    playable: bool = True  # Spotify marks some tracks unavailable (region, removed)

    @property
    def label(self) -> str:
        if self.kind == "artist":
            return f"top tracks by {self.title}"
        by = f" by {self.artist}" if self.artist and self.kind in ("album", "track") else ""
        return f"the {'song' if self.kind == 'track' else self.kind} {self.title}{by}"


TOKENS_FILE = "sonos_tokens.json"  # written by `hobo-spotify-setup`


def spotify_service(speaker):
    """The Spotify service as linked to this Sonos system.

    Needs a one-time approval (`hobo-spotify-setup`); the token is kept in the
    config directory.
    """
    from soco.music_services import MusicService
    from soco.music_services.token_store import JsonFileTokenStore

    store = JsonFileTokenStore(str(config_dir() / TOKENS_FILE))
    return MusicService("Spotify", token_store=store, device=speaker)


class SpotifyLibrary:
    def __init__(self, service) -> None:
        self._ms = service
        self._playlists: list[Item] | None = None
        # Sonos names a service's account "type" as id * 256 + 7.
        self.service_type = int(service.service_id) * 256 + 7

    @classmethod
    def connect(cls, speaker) -> SpotifyLibrary | None:
        """None when Hobo has not been linked to Spotify yet."""
        if not (config_dir() / TOKENS_FILE).exists():
            return None
        try:
            library = cls(spotify_service(speaker))
            library.playlists()
        except Exception as e:  # noqa: BLE001 - any failure means: carry on without it
            log.warning("Spotify is not available (%s). Run `uv run hobo-spotify-setup`.", e)
            return None
        return library

    @staticmethod
    def _entries(result: dict) -> list[dict]:
        """Everything in a result, of any kind."""
        out = []
        for key in ("mediaCollection", "mediaMetadata"):
            entries = result.get(key) or []
            out += [entries] if isinstance(entries, dict) else entries  # one is not in a list
        return out

    @classmethod
    def _items(cls, result: dict) -> list[Item]:
        """What in a result can be played: not a podcast's episode, nor a folder."""
        out = []
        for m in cls._entries(result):
            if m.get("itemType") in ("playlist", "album", "artist", "track"):
                track = m.get("trackMetadata") or {}
                out.append(Item(
                    m["itemType"], m.get("title", ""), m["id"],
                    m.get("artist") or track.get("artist", ""),
                    str(track.get("canPlay", "true")).lower() != "false",
                ))
        return out

    def _browse(self, id: str, index: int = 0,
                count: int = PAGE) -> tuple[int, int, list[Item]]:
        """How many there are in all, how many this page read, and what in it can be
        played. The next page starts after what was read, not after what was kept: a
        playlist with an episode in it was read again from before it, twice over."""
        result = self._ms.soap_client.call(
            "getMetadata", [("id", id), ("index", index), ("count", count), ("recursive", 0)]
        )["getMetadataResult"]
        return int(result.get("total") or 0), len(self._entries(result)), self._items(result)

    def playlists(self, refresh: bool = False) -> list[Item]:
        """The user's own and followed playlists."""
        if self._playlists is None or refresh:
            items: list[Item] = []
            start = 0
            while True:
                total, read, page = self._browse("playlists", start)
                items += page
                start += read
                if not read or start >= total:
                    break
            self._playlists = items
        return self._playlists

    def search(self, kind: str, query: str, count: int = 5) -> list[Item]:
        """Best matches in all of Spotify for an artist, album, track or playlist.

        A playlist's `artist` is whose it is: "Spotify" for Spotify's own.
        """
        result = self._ms.soap_client.call(
            "search", [("id", kind), ("term", query), ("index", 0), ("count", count)]
        )["searchResult"]
        return [item for item in self._items(result) if item.playable]

    def tracks(self, item: Item, shuffle: bool) -> Iterator[list[str]]:
        """Track ids to queue for an item, in parts: all of them, in random order if `shuffle`.

        The first part costs a request or two, so music can start on it. The
        rest of a long playlist or album is only read when the next part is
        asked for, which the caller does once the music plays.
        """
        if item.kind == "track":
            yield [item.id]
            return
        container = item.id.replace("spotify:artist:", "spotify:artistTopTracks:")

        def playable(start: int, count: int = PAGE) -> tuple[int, int, list[str]]:
            total, read, page = self._browse(container, start, count)
            return total, read, [t.id for t in page if t.kind == "track" and t.playable]

        if not shuffle:
            start = 0
            while True:
                total, read, ids = playable(start)
                if ids:
                    yield ids
                start += read
                if not read or start >= total:
                    return
        total, _, _ = playable(0, 1)
        # A playlist can hold thousands of tracks, and reading it all would keep
        # the user waiting. Music starts on a few random stretches of it.
        starts = list(range(0, max(total, 1), PAGE))
        random.shuffle(starts)

        def mixed(pages: list[int]) -> list[str]:
            ids = [t for start in pages for t in playable(start)[2]]
            random.shuffle(ids)
            return ids

        if first := mixed(starts[:SHUFFLE_PAGES]):
            yield first
        # The rest is mixed as a whole, so that it is not one stretch of the
        # playlist after another.
        if rest := mixed(starts[SHUFFLE_PAGES:]):
            yield rest
