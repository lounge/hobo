"""Spotify's catalogue and the user's playlists, read through Sonos.

Sonos speakers have their own link to the user's Spotify account, the one the
Sonos app browses with. This uses the same link, so no Spotify developer app is
needed, and what it finds can be queued on the speakers directly.
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass

from ..config import config_dir

log = logging.getLogger(__name__)

PAGE = 100  # most entries the service returns per request
SHUFFLE_PAGES = 2  # random pages sampled from a long playlist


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


TOKENS_FILE = "sonos_tokens.json"  # written by `brain-spotify-link`


def spotify_service(speaker):
    """The Spotify service as linked to this Sonos system.

    Needs a one-time approval (`brain-spotify-link`); the token is kept in the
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
        """None when the brain has not been linked to Spotify yet."""
        if not (config_dir() / TOKENS_FILE).exists():
            return None
        try:
            library = cls(spotify_service(speaker))
            library.playlists()
        except Exception as e:  # noqa: BLE001 - any failure means: carry on without it
            log.warning("Spotify is not available (%s). Run `uv run brain-spotify-link`.", e)
            return None
        return library

    @staticmethod
    def _items(result: dict) -> list[Item]:
        out = []
        for key in ("mediaCollection", "mediaMetadata"):
            entries = result.get(key) or []
            if isinstance(entries, dict):  # a single result is not wrapped in a list
                entries = [entries]
            for m in entries:
                if m.get("itemType") in ("playlist", "album", "artist", "track"):
                    track = m.get("trackMetadata") or {}
                    out.append(Item(
                        m["itemType"], m.get("title", ""), m["id"],
                        m.get("artist") or track.get("artist", ""),
                        str(track.get("canPlay", "true")).lower() != "false",
                    ))
        return out

    def _browse(self, id: str, index: int = 0, count: int = PAGE) -> tuple[int, list[Item]]:
        result = self._ms.soap_client.call(
            "getMetadata", [("id", id), ("index", index), ("count", count), ("recursive", 0)]
        )["getMetadataResult"]
        return int(result.get("total") or 0), self._items(result)

    def playlists(self, refresh: bool = False) -> list[Item]:
        """The user's own and followed playlists."""
        if self._playlists is None or refresh:
            items: list[Item] = []
            while True:
                total, page = self._browse("playlists", len(items))
                items += page
                if not page or len(items) >= total:
                    break
            self._playlists = items
        return self._playlists

    def search(self, kind: str, query: str) -> list[Item]:
        """Best matches in all of Spotify for an artist, album, track or playlist."""
        result = self._ms.soap_client.call(
            "search", [("id", kind), ("term", query), ("index", 0), ("count", 5)]
        )["searchResult"]
        return [item for item in self._items(result) if item.playable]

    def tracks(self, item: Item, limit: int, shuffle: bool) -> list[str]:
        """Track ids to queue for an item: at most `limit`, random ones if `shuffle`."""
        if item.kind == "track":
            return [item.id]
        container = item.id.replace("spotify:artist:", "spotify:artistTopTracks:")
        if not shuffle:
            _, page = self._browse(container, 0, min(limit, PAGE))
            return [t.id for t in page if t.kind == "track" and t.playable][:limit]
        total, _ = self._browse(container, 0, 1)
        # A playlist can hold thousands of tracks. Look at a few random stretches
        # of it rather than reading it all.
        starts = list(range(0, max(total, 1), PAGE))
        ids: list[str] = []
        for start in random.sample(starts, min(SHUFFLE_PAGES, len(starts))):
            ids += [t.id for t in self._browse(container, start)[1]
                    if t.kind == "track" and t.playable]
        random.shuffle(ids)
        return ids[:limit]
