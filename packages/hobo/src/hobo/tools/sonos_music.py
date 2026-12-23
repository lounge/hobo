"""Finding the music asked for, for `Sonos`: among the user's own first (Spotify playlists,
the share links in the config, the Sonos favorites), then on all of Spotify. Which genre or
name was said is read in `sonos_words`."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from .base import match_name, utterance
from .sonos_words import GENERIC_NAMES, KIND_IN_NAME, SPECIFIC_WORDS, genre_asked, pick_playlist
from .spotify import Item, SpotifyLibrary

log = logging.getLogger(__name__)

GENRE_RESULTS = 10  # playlists asked for: among five, none may be one of Spotify's own


class Finding:
    """What `Sonos` finds music with. It uses what `Sonos.__init__` makes, `spotify` (None
    without it) and `links`, the share links in the config; and `Sonos.favorites`, which the
    speakers list."""

    spotify: SpotifyLibrary | None
    links: dict[str, str]

    if TYPE_CHECKING:
        def favorites(self, refresh: bool = False) -> list: ...

    def _is_generic(self, name: str) -> bool:
        said = utterance.get()
        words = set(re.sub(r"[^a-zåäö ]", "", name.lower()).split()) - {"the", "some", "my", "a"}
        return bool(said) and words <= GENERIC_NAMES and not SPECIFIC_WORDS.search(said)

    def _without_kind(self, name: str) -> str:
        """`name` without the kind put in it (`KIND_IN_NAME`), unless it is the name of one
        of the user's own: a playlist may be called "Party Playlist". What is left is
        searched for on Spotify too, where "playlist music" finds somebody else's."""
        bare = " ".join(KIND_IN_NAME.sub(" ", name).split())
        if not bare or bare == name or match_name(name, self._saved_names(), str, fuzzy=False):
            return name
        return bare

    def _saved_names(self) -> list[str]:
        playlists = [p.title for p in self.spotify.playlists()] if self.spotify else []
        return [*playlists, *self.links, *(f.title for f in self.favorites())]

    def _find(self, name: str, kind: str | None):
        """What `name` refers to: the user's own music first, then all of Spotify.

        Returns a Spotify Item, the name of a configured link, a Sonos favorite,
        or None.
        """
        kind = {"song": "track"}.get(kind, kind)
        # What was said decides, whatever kind the model made of it. Its own "genre" only
        # says where to look once the name is none of the user's: it called "swiss jazz"
        # one, and the station of that name was passed over.
        known = genre_asked(name)
        genre = known or (name if kind == "genre" else None)
        if genre:
            kind = None
        skip_stations = bool(known and self.spotify
                             and not SPECIFIC_WORDS.search(utterance.get()))
        if self.spotify and kind in (None, "playlist"):
            found = match_name(name, self.spotify.playlists(), lambda p: p.title)
            if not found and kind == "playlist":  # perhaps created since Hobo started
                found = match_name(name, self.spotify.playlists(refresh=True), lambda p: p.title)
            if found:
                return found
        if kind in (None, "playlist", "album", "station"):
            if link_name := match_name(name, self.links, str):
                spotify_id = re.search(r"spotify.*[:/](playlist|album)[:/](\w+)",
                                       self.links[link_name])
                if self.spotify and spotify_id:
                    item_kind, item_id = spotify_id.groups()
                    return Item(item_kind, link_name, f"spotify:{item_kind}:{item_id}")
                return link_name
            # A genre is not looked for among the favorites: "jazz" would start a radio
            # station that only has the word in its name. Without Spotify they are all
            # there is, and "jazz radio" does ask for a station.
            fav = None if skip_stations else match_name(
                name, self.favorites(), lambda f: f.title)
            if not fav and not skip_stations:
                # It may have been added in the Sonos app since Hobo started.
                fav = match_name(name, self.favorites(refresh=True), lambda f: f.title)
            if fav:
                return fav
        if not self.spotify or kind == "station":
            return None
        if genre:
            found = pick_playlist(
                genre, self.spotify.search("playlist", genre, count=GENRE_RESULTS))
            if found:
                return found
        if found := self._by_artist(name, kind):
            return found
        # The kind is the LLM's reading of the request and is often a guess, so
        # it only decides where to look first. A playlist not the user's may be anyone's
        # on Spotify: that is looked for before a song or an album of the name.
        if (kind in ("artist", "album", "track", "playlist")
                and (results := self.spotify.search(kind, name))):
            return results[0]
        # An artist if the name is one, otherwise a song, an album, a public playlist.
        artists = self.spotify.search("artist", name)
        if artists and match_name(name, artists[:1], lambda a: a.title):
            return artists[0]
        for other in ("track", "album", "playlist"):
            if other != kind and (results := self.spotify.search(other, name)):
                return results[0]  # `kind` itself was searched above, and found nothing
        return None

    def _by_artist(self, name: str, kind: str | None) -> Item | None:
        """A song or an album named with whose it is: "Free Bird by Lynyrd Skynyrd", as a
        model passes it on whole. Searched for so, it found nothing, and the search went on
        to the playlists, where anyone's with those words would have played. At the last
        "by", for "Stand by Me by Ben E. King"; and only one by that artist, or "Stand by
        Me" alone would be a song called "Stand" by "Me"."""
        said = re.fullmatch(r"(.+)\s+by\s+(.+)", name, re.IGNORECASE)
        if not said or kind not in (None, "track", "album"):
            return None
        title, artist = said.groups()
        for each in [kind] if kind else ["track", "album"]:
            for query in (name, title):
                results = self.spotify.search(each, query)
                if mine := match_name(artist, results, lambda i: i.artist):
                    return mine
        return None
