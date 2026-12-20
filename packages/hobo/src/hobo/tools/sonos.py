"""Sonos control over the local network (SoCo).

SoCo is blocking, so every call runs in a worker thread. Transport commands
(play, pause, next) go to the group coordinator; volume is per speaker.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import random
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor

import requests

from .base import (
    Tool,
    ToolError,
    here,
    match_name,
    significant,
    squash,
    utterance,
    whole_number,
)
from .spotify import Item, SpotifyLibrary

log = logging.getLogger(__name__)

# How a speaker goes through its queue: action -> (what to set, to what, said when done).
MODES = {
    "shuffle": ("shuffle", True, "shuffle is on"),
    "shuffle_off": ("shuffle", False, "shuffle is off"),
    "repeat": ("repeat", True, "repeat is on"),
    "repeat_one": ("repeat", "ONE", "the song now playing repeats"),
    "repeat_off": ("repeat", False, "repeat is off"),
}
ACTIONS = ("play", "pause", "next", "previous", *MODES)
PLAY_CHECK_SECONDS = 3.0  # how long to wait for music to really start
# "Play music" names nothing in particular, even if a playlist happens to be
# called "musik". Only these words make it a request for a specific saved item.
GENERIC_NAMES = {"music", "musik", "something", "anything", "song", "songs", "tunes"}
SPECIFIC_WORDS = re.compile(
    r"\b(play ?lists?|stations?|albums?|artists?|bands?|radio|favou?rites?)\b", re.IGNORECASE
)
KINDS = ("playlist", "artist", "album", "song", "station", "genre")
# The kind, which a model passes on as part of the name: "start the playlist music" came as
# "playlist music", and "start to play list music", heard so, as "list music".
KIND_IN_NAME = re.compile(r"\bplay ?lists?\b|^\s*lists?\b", re.IGNORECASE)
# "Play some jazz" names no artist or song: it asks for a playlist of that kind of music.
# The model is not relied on to say so (its `kind` is often a guess, and "jazz" as an
# artist is the first band with the word in its name), so the common ones are known here.
GENRES = {
    "jazz", "blues", "trance", "rock", "pop", "techno", "house", "classical", "country",
    "reggae", "metal", "soul", "funk", "disco", "punk", "folk", "ambient", "hip hop", "hiphop",
    "rap", "r&b", "rnb", "indie", "latin", "electronic", "electronica", "edm", "dance", "lounge",
    "chill", "chillout", "acoustic", "instrumental", "swing", "bossa nova", "gospel", "ska",
    "grunge", "synthwave", "dubstep", "opera", "christmas", "classic rock", "hard rock",
    "punk rock", "heavy metal", "smooth jazz", "deep house", "drum and bass",
}
# Words around a genre that say nothing about which: "some jazz music", "a bit of blues".
GENRE_FILLERS = {"some", "a", "bit", "little", "of", "the", "any", "good", "music", "musik",
                 "songs", "tunes"}
# What `_together` keys a move by, beside what was said: no music's name.
MOVED = "\x00moved"
GENRE_RESULTS = 10  # playlists asked for: among five, none may be one of Spotify's own
# Said for a room, these mean every room.
EVERYWHERE = {"all", "all rooms", "all the rooms", "every room", "everywhere", "everyone",
              "whole home", "whole house", "the whole house", "home", "house"}
EVERYWHERE_SAID = re.compile(
    r"\b(all (of )?(the )?(rooms|speakers)|every (room|speaker)|everywhere|"
    r"(whole|entire) (house|home|apartment|flat))\b", re.IGNORECASE)
# The parts of a command with several things asked in it, and what tells a part that is
# about the lights: there "everywhere", or a room, is the lights', not the music's.
PARTS = re.compile(r"\b(?:and|then|but|also|plus)\b|[,.;:!?]", re.IGNORECASE)
LIGHTS_SAID = re.compile(r"\b(lights?|lamps?|lighting|dim|dimmed|dimmer|brighten|brighter|"
                         r"brightness)\b", re.IGNORECASE)
START_CHECK_SECONDS = 8.0  # how long a speaker may take to begin a queued track
START_ATTEMPTS = 3  # tracks tried before giving up on starting
QUEUE_BATCH = 8  # tracks added per request while topping up the queue
LOAD_WAIT_SECONDS = 2.5  # how long to wait for a playlist to queue before answering
LOAD_TIMEOUT_SECONDS = 120  # how long a very long playlist may take to queue
QUEUE_WAIT_SECONDS = 3.0  # how long new music waits for an earlier change to the queue
TOP_UP_PAUSE_SECONDS = 0.5  # between batches, to leave the speaker room for other commands
# Waits before a batch the speaker refused is tried again. Each is longer than SoCo
# keeps the rooms' grouping (5 s), so the check whether the speaker still leads is fresh.
QUEUE_RETRY_SECONDS = (10, 60, 180)
# How long after music is asked for in one room the same words may ask for it in another
# (`_together`): the model's calls for one command come within a few seconds.
TOGETHER_SECONDS = 15.0


def discover(timeout: float = 3.0) -> list:
    import soco

    found = soco.discover(timeout=timeout) or set()
    # Sorted, so that the rooms come in the same order each time. `discover` leaves out
    # the speakers nobody can name: the second of a stereo pair, the surrounds of a TV.
    return sorted(found, key=lambda s: s.player_name)


def _name_of(speaker) -> str:
    """The speaker's room. Asking can fail for one that is away, as asking it anything
    can: then the name it last gave, so that it does not hide the others when matched."""
    try:
        return speaker.player_name
    except Exception:  # noqa: BLE001 - SoCo raises many unrelated types
        return getattr(speaker, "_player_name", None) or str(speaker)


def _said(room: str | None) -> bool:
    """Whether the user said the room, and not only the model."""
    return bool(room) and squash(significant(room) or room) in squash(utterance.get())


def _said_of_the_lights(room: str | None) -> bool:
    """Whether the user said the room only in what they asked of the lights: "dim the
    living room to 20 percent and pause the music" says nothing of the living room's
    music."""
    if not _said(room):
        return False
    name = squash(significant(room) or room)
    return not any(name in squash(part) for part in PARTS.split(utterance.get())
                   if not LIGHTS_SAID.search(part))


def _rooms(group) -> list:
    """One speaker per room: surround speakers and the second of a stereo pair follow theirs."""
    return sorted((m for m in group.members if m.is_visible), key=lambda m: m.player_name)


def _where(group) -> str:
    return " and ".join(m.player_name for m in _rooms(group))


def _add_share_link(speaker, link: str) -> None:
    """Queue a Spotify (or Apple Music, Tidal, Deezer) link on the speaker.

    This plays through the account already linked in the Sonos app, entirely on
    the local network. Spotify's own web API cannot reliably target Sonos speakers.
    """
    from soco.plugins.sharelink import ShareLinkPlugin

    # A playlist of thousands of tracks takes the speaker longer to queue than
    # the library's default 20 s request timeout.
    ShareLinkPlugin(speaker).add_share_link_to_queue(link, timeout=LOAD_TIMEOUT_SECONDS)


def _follows(speaker) -> str | None:
    """The room `speaker` now plays along with, if it no longer leads its own."""
    try:
        leader = speaker.group.coordinator
    except Exception:  # noqa: BLE001 - out of reach for now: it may well still lead
        return None
    return None if leader.uid == speaker.uid else leader.player_name


def _drop_from_queue(speaker, first: int, count: int) -> None:
    """Remove `count` tracks from the queue, from position `first` (1 is the top)."""
    if count > 0:
        speaker.avTransport.RemoveTrackRangeFromQueue([
            ("InstanceID", 0), ("UpdateID", 0), ("StartingIndex", first), ("NumberOfTracks", count),
        ])


def _add_spotify_tracks(speaker, track_ids: list[str], service_type: int) -> None:
    """Append Spotify tracks to the speaker's queue in one request."""
    encoded = [t.replace(":", "%3a") for t in track_ids]
    metadata = [
        '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
        'xmlns:r="urn:schemas-rinconnetworks-com:metadata-1-0/" '
        'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/">'
        f'<item id="00032020{t}" parentID="-1" restricted="true"><dc:title></dc:title>'
        "<upnp:class>object.item.audioItem.musicTrack</upnp:class>"
        '<desc id="cdudn" nameSpace="urn:schemas-rinconnetworks-com:metadata-1-0/">'
        f"SA_RINCON{service_type}_X_#Svc{service_type}-0-Token</desc></item></DIDL-Lite>"
        for t in encoded
    ]
    speaker.avTransport.AddMultipleURIsToQueue([
        ("InstanceID", 0),
        ("UpdateID", 0),
        ("NumberOfURIs", len(encoded)),
        ("EnqueuedURIs", " ".join(encoded)),
        ("EnqueuedURIsMetaData", " ".join(metadata)),
        ("ContainerURI", ""),
        ("ContainerMetaData", ""),
        ("DesiredFirstTrackNumberEnqueued", 0),
        ("EnqueueAsNext", 0),
    ])


def _genre(name: str) -> str | None:
    """The genre `name` asks for, if that is all it names: "some jazz music" is "jazz".

    The whole name must be one: "jailhouse rock" is a song and "kid rock" an artist.
    """
    words = [w for w in re.sub(r"[^a-z0-9åäö& ]", " ", name.lower()).split()
             if w not in GENRE_FILLERS]
    genre = " ".join(words)
    return genre if genre in GENRES else None


def _pick_playlist(term: str, results: list[Item]) -> Item | None:
    """The playlist to play for a genre or mood: one of Spotify's own if there is one.

    Spotify's are kept up and hold what they say; anyone else's may be a few songs
    somebody liked. The first of Spotify's is not always about what was asked for
    (for "trance" it is one called "rave"), so one with the words in its title goes
    before the others.
    """
    wanted = set(term.lower().split())
    own = [p for p in results if p.artist == "Spotify"]
    for playlist in own:
        if wanted <= set(re.sub(r"[^\w&]", " ", playlist.title.lower()).split()):
            return playlist
    return next(iter(own or results), None)


class Sonos:
    """The Sonos tools offered to the LLM. `speakers` are soco.SoCo objects."""

    def __init__(self, speakers: list, favorites: list | None = None,
                 links: dict[str, str] | None = None, add_link=None,
                 spotify: SpotifyLibrary | None = None, add_tracks=None,
                 background: bool = True) -> None:
        self.speakers = speakers
        self._favorites = favorites
        self.spotify = spotify
        self._add_tracks = add_tracks or (
            lambda speaker, ids: _add_spotify_tracks(speaker, ids, self.spotify.service_type)
        )
        self._background = background  # False in tests: top up the queue before returning
        # Every command gets a ticket, so work left running knows when it has been overtaken.
        self._tickets = itertools.count(1)
        self._asked: dict[str, int] = {}  # speaker -> ticket of the latest command there
        self._generation: dict[str, int] = {}  # speaker -> ticket of the music it queues for
        self._locks: dict[str, threading.Lock] = {}  # speaker -> one queue change at a time
        # Spoken name -> streaming-service link (e.g. a Spotify playlist), from config.
        self.links = links or {}
        self._add_link = add_link or _add_share_link
        self._queued: dict[str, tuple[str, int]] = {}  # speaker -> (link, queue size)
        self._load_seconds: dict[str, float] = {}  # speaker -> how long its last load took
        # Speaker stopped by taking it out of the rooms it played with -> one of those, to
        # go back to when it is asked to play again (`_leave`, `_rejoin`).
        self._left: dict[str, object] = {}
        # (what was said, the music) -> when it was asked for, and where it started then
        # (`_together`).
        self._starts: dict[tuple[str, str], tuple[float, asyncio.Future]] = {}

    @classmethod
    async def connect(cls, links: dict[str, str] | None = None) -> Sonos:
        speakers = await asyncio.to_thread(discover)
        self = cls(speakers, links=links)
        if speakers:
            await asyncio.to_thread(self.favorites)
            self.spotify = await asyncio.to_thread(SpotifyLibrary.connect, speakers[0])
        return self

    def favorites(self, refresh: bool = False) -> list:
        if self._favorites is None or refresh:
            found = self.speakers[0].music_library.get_sonos_favorites()
            # Some favorites are only folders to browse (Sonos Radio's station
            # lists); they have nothing to play, so leave them out.
            self._favorites = [f for f in found if getattr(f.reference, "resources", None)]
        return self._favorites

    def _home(self):
        """The speaker in the room the user is in: that of the bindle they spoke to, if it
        has said which room that is and there is a speaker in it."""
        room = here.get()
        return match_name(room, self.speakers, _name_of) if room else None

    def _named(self, room: str | None) -> str | None:
        """The room the model gave, if the user named it for the music that is on. The
        one they are in, given without having been said, is no more than a guess that
        they mean the music there: it is dropped, and `_speaker` looks at where the music
        is. So is one they said only of the lights, which the model gives for "dim the
        living room and pause the music"."""
        if _said_of_the_lights(room):
            return None
        home, said = self._home(), squash(utterance.get())
        if (room and home and said
                and match_name(room, self.speakers, _name_of) is home
                and squash(home.player_name) not in said):
            return None
        return room

    def _speaker(self, room: str | None, start: bool = False, resume: bool = False):
        """The speaker in `room`, or with no room named the one that is meant.

        Music is started (`start`) in the room the user is in. Anything else is about
        music that is on: in their room if it is on there, else wherever it is, and
        failing that whatever was just paused, their room first again. To `resume` is
        about what was paused alone: "play" is not said of music that is playing in
        another room. Without a room of the user's, it goes by the music only.
        """
        if not self.speakers:
            raise ToolError("No Sonos speakers found on the network.")
        if not room:
            if len(self.speakers) == 1:
                return self.speakers[0]
            home = self._home()
            if home and start:
                return home
            states = self._states()
            mine = states.get(self._group_of(home), (None, None))[1] if home else None
            for wanted in ("PLAYING", "PAUSED_PLAYBACK")[bool(home and resume):]:
                if mine == wanted:
                    return home
                matching = [c for c, state in states.values() if state == wanted]
                if len(matching) == 1:
                    return matching[0]
                if matching:
                    break
            else:
                if home:  # no music anywhere: theirs is the room to say so of
                    return home
            raise ToolError(f"Which room? Sonos rooms: {self._names()}, or 'all'")
        found = match_name(room, self.speakers, _name_of)
        if not found:
            raise ToolError(f"No Sonos room called '{room}'. Sonos rooms: {self._names()}")
        return found

    def _names(self) -> str:
        return ", ".join(_name_of(s) for s in self.speakers)

    @staticmethod
    def _everywhere(room: str | None) -> bool:
        """Whether the music is meant in every room. What was said counts too: the
        model tends to leave "all rooms" out of the call, or to pick one room for it.

        But only where it is said of the music. "Lights everywhere and jazz in the
        kitchen" played jazz in every room: a part about the lights is not looked in,
        and a room the model gives that the user said is the one meant.
        """
        if room and " ".join(room.lower().split()) in EVERYWHERE:
            return True
        if _said(room):
            return False
        return any(EVERYWHERE_SAID.search(part) and not LIGHTS_SAID.search(part)
                   for part in PARTS.split(utterance.get()))

    def _coordinators(self) -> list:
        """One speaker for each set of rooms playing together, of those that answer."""
        found = {}
        for s in self.speakers:
            try:
                leader = s.group.coordinator
                found.setdefault(leader.uid, leader)
            except Exception as e:  # noqa: BLE001 - as in `_group_of`
                log.debug("%r does not answer: %s", s, e)
        return list(found.values())

    @staticmethod
    def _group_of(speaker) -> str | None:
        """Which set of rooms the speaker plays in, by its coordinator's uid. None for
        one that does not answer: unplugged, asleep, or gone from the network."""
        try:
            return speaker.group.coordinator.uid
        except Exception as e:  # noqa: BLE001 - SoCo raises many unrelated types
            log.debug("%r does not answer: %s", speaker, e)
            return None

    def _states(self) -> dict[str, tuple]:
        """What each set of rooms is doing: its coordinator and transport state, by the
        coordinator's uid. Those that do not answer are left out: one speaker that is
        away must not stop "pause the music" finding the music in all the others."""
        states: dict[str, tuple] = {}
        for s in self.speakers:
            uid = self._group_of(s)
            if uid is None or uid in states:
                continue
            try:
                states[uid] = (s.group.coordinator, self._state(s))
            except Exception as e:  # noqa: BLE001 - as in `_group_of`
                log.debug("%r does not answer: %s", s, e)
        return states

    @staticmethod
    def _state(speaker) -> str:
        return speaker.group.coordinator.get_current_transport_info()["current_transport_state"]

    async def sonos_control(self, action: str, room: str | None = None) -> str:
        if action == "stop":
            action = "pause"
        if action not in ACTIONS:
            raise ToolError(f"Unknown action '{action}'. Use one of: {', '.join(ACTIONS)}")

        if self._everywhere(room):
            if action == "play":
                raise ToolError("Say which room to start the music in, or what to play.")
            return await self._call(lambda: self._control_everywhere(action))

        def run() -> str:
            named = self._named(room)  # asks the speakers their names: not on the event loop
            speaker = self._speaker(named, resume=action == "play")
            if action in MODES and named:
                speaker = self._not_made_up(speaker)
            return self._control(action, speaker, alone=_said(named))

        return await self._call(run)

    def _control_everywhere(self, action: str) -> str:
        """`action` in every set of rooms that answers; pause only where music plays. One
        that fails is said beside those done: the rest are still done, and the model is
        not to think nothing was."""
        done, failed = [], []
        for leader in self._coordinators():
            try:
                if action != "pause" or self._state(leader) == "PLAYING":
                    done.append(self._control(action, leader).removeprefix("OK: "))
            except Exception as e:  # noqa: BLE001 - SoCo raises many unrelated types
                log.warning("%s in %s failed: %s", action, _name_of(leader), e)
                failed.append(f"{_name_of(leader)} ({e})")
        if failed and not done:
            raise ToolError(f"NOT done in any room: {'; '.join(failed)}", final=True)
        if failed:
            return f"Done only in part: {'; '.join(done)}. NOT done in {'; '.join(failed)}."
        # Said as done everywhere, or the model offers to go on to the other rooms.
        return f"OK: done in every room ({'; '.join(done)})" if done \
            else "OK: nothing was playing in any room"

    def _control(self, action: str, speaker, alone: bool = False) -> str:
        """`action` where `speaker` plays. `alone`: the user named its room, and pausing is
        for it, not for all the rooms it plays together with."""
        coordinator = speaker.group.coordinator
        where = _where(speaker.group)
        if action in MODES:  # says nothing about whether music is to play
            return self._set_mode(coordinator, action, where)
        # Music still being loaded there must not start over this command later. It
        # may keep filling the queue: "pause" is not "forget what was put on".
        self._asked[coordinator.uid] = next(self._tickets)
        if action == "pause":
            if alone and len(_rooms(speaker.group)) > 1:
                return self._leave(speaker)
            self._pause(coordinator)
            return f"OK: music paused in {where}"
        if action == "play" and (back := self._rejoin(speaker)):
            return back
        getattr(coordinator, action)()
        if action == "play":
            self._confirm_playing(coordinator, where)
        return f"OK: {action} in {where}"

    def _not_made_up(self, speaker):
        """The speaker to set shuffle or repeat on, given the one in the room the model named.

        Asked to "put the playlist in shuffle" the model names a room, any room,
        and shuffle is then said to be on where nothing plays. A silent room
        that was not said gives way to where the music is.
        """
        said = squash(utterance.get())
        if (not said or squash(speaker.player_name) in said
                or self._state(speaker) == "PLAYING"):
            return speaker
        try:
            return self._speaker(None)
        except ToolError:  # no music, or music in several places: go by the room given
            return speaker

    @staticmethod
    def _set_mode(coordinator, action: str, where: str) -> str:
        """Turn shuffle or repeat on or off. Each leaves the other as it is."""
        from soco.exceptions import SoCoUPnPException

        what, value, done = MODES[action]
        try:
            setattr(coordinator, what, value)
        except SoCoUPnPException as e:
            # Radio and TV are not played from the queue, and the speaker says no.
            raise ToolError(f"NOT done: the speaker in {where} refuses {what} for what is on "
                            "there now, as it does for radio and TV.", final=True) from e
        return f"OK: {done} in {where}"

    def _leave(self, speaker) -> str:
        """Stop the music in one of several rooms that play together. They play one
        stream, so a pause is for them all ("stop the music in the living room" stopped
        it everywhere): the room leaves them instead, as in the Sonos app, and they play
        on. If it led them, Sonos hands them to another of theirs."""
        others = [m for m in _rooms(speaker.group) if m is not speaker]
        speaker.unjoin()
        self._left[speaker.uid] = others[0]
        if speaker.get_current_transport_info()["current_transport_state"] == "PLAYING":
            self._pause(speaker)  # on its own now: this cannot reach the others
        return (f"OK: music stopped in {speaker.player_name}; it plays on in "
                f"{' and '.join(m.player_name for m in others)}")

    def _rejoin(self, speaker) -> str | None:
        """Put a room that `_leave` stopped back with the rooms it left, if they still
        play: on its own it has nothing to play on with."""
        other = self._left.pop(speaker.uid, None)
        if (other is None or len(_rooms(speaker.group)) > 1
                or self._state(other) != "PLAYING"):
            return None
        where = _where(other.group)
        speaker.join(other.group.coordinator)
        return f"OK: {speaker.player_name} plays along with {where} again"

    @staticmethod
    def _pause(coordinator) -> None:
        # Pause, not stop: a stopped Spotify session cannot be started again from here.
        try:
            coordinator.pause()
        except Exception:  # noqa: BLE001 - some sources (radio) cannot pause
            coordinator.stop()

    def _confirm_playing(self, coordinator, where: str) -> None:
        """Sonos accepts "play" even when nothing can play, so check that it started."""
        deadline = time.monotonic() + PLAY_CHECK_SECONDS
        while True:
            state = self._state(coordinator)
            if state == "PLAYING":
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(0.15)
        if state == "TRANSITIONING":
            return  # still buffering; it is on its way
        uri = coordinator.get_current_track_info().get("uri") or ""
        if not uri:
            reason = "nothing is queued there"
        elif "spotify" in uri and uri.startswith("x-sonos-vli"):
            reason = ("the music came from the Spotify app and that session has ended, "
                      "so it must be started again from Spotify")
        else:
            reason = "the speaker did not start"
        raise ToolError(f"Music did NOT start in {where}: {reason}.", final=True)

    async def sonos_volume(
        self, room: str | None = None, level: int | None = None, change: int | None = None
    ) -> str:
        level, change = whole_number(level, "level"), whole_number(change, "change")
        if level is None and change is None:
            raise ToolError("Give either level (0-100) or change (e.g. +10 or -10).")
        everywhere = self._everywhere(room)

        def set_on(s) -> str:
            new = level if level is not None else s.volume + change
            s.volume = max(0, min(100, new))
            return f"{s.player_name} volume {s.volume}"

        def run() -> str:
            if not everywhere:
                named = self._named(room)  # asks the speakers their names
                speaker = self._speaker(named)
                # No room named: apply to every speaker playing together.
                return "OK: " + ", ".join(
                    set_on(s) for s in ([speaker] if named else _rooms(speaker.group)))
            # Every room: one that does not answer is said, and the others still are set.
            done, away = [], []
            for s in self.speakers:
                try:
                    done.append(set_on(s))
                except Exception as e:  # noqa: BLE001 - SoCo raises many unrelated types
                    log.warning("could not set the volume in %s: %s", _name_of(s), e)
                    away.append(_name_of(s))
            if not done:
                raise ToolError("NOT done: no Sonos speaker answers.", final=True)
            return ("OK: " if not away else "Done only in part: ") + ", ".join(done) + (
                f"; {' and '.join(away)} did not answer" if away else "")

        return await self._call(run)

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

    async def sonos_play_music(
        self, name: str, kind: str | None = None, room: str | None = None
    ) -> str:
        # The saved names may be asked of Spotify and the speakers: not on the event loop.
        name = await asyncio.to_thread(self._without_kind, name)
        if self._is_generic(name):
            # Just "play music": carry on with what was on. Only if nothing can
            # resume, fall back to saved music with a matching name.
            try:
                return await self.sonos_control("play", room)
            except ToolError as e:
                if not e.final or not await asyncio.to_thread(
                        lambda: match_name(name, self._saved_names(), str)):
                    raise
        earlier, mine = self._together(name, room)
        first = await asyncio.shield(earlier) if earlier else None
        started: list[tuple] = []  # where it was started, and what: for `mine`

        def run() -> str:
            if first:
                speaker = self._speaker(room, start=True)
                return self._play_along(speaker, *first)
            # Looked for before the rooms are grouped for it: a search that finds
            # nothing is to leave every room as it was.
            found = self._find(name, kind)
            if found is None:
                known = ", ".join(self._saved_names()[:25]) or "none"
                raise ToolError(
                    f"Found nothing called '{name}', so nothing was started. "
                    f"The user's playlists and stations: {known}.",
                    final=True,
                )
            # Spotify's first tracks are fetched while the rooms are grouped for them. A room
            # that leaves rooms it leads, which play on, waits for Sonos to hand them its
            # music: one to ten seconds, measured. The fetch takes about one.
            tracks = self._first_tracks(found) if isinstance(found, Item) else None
            alone = ""
            if self._everywhere(room):
                speaker, away = self._group_everywhere()
                # The speaker may not report its new rooms yet.
                alone = "all rooms" + (f" but {' and '.join(away)}, which did not answer"
                                       if away else "")
                self._left.clear()
            else:
                speaker = self._speaker(room, start=True)
                self._left.pop(speaker.uid, None)  # it has music of its own now
                if _said(room) and len(_rooms(speaker.group)) > 1:
                    # A room the user names is the one meant, and it leaves the rooms it
                    # played with; they play on. Played to them all, "Metallica in the
                    # kitchen and Pink Floyd in the bedroom" left Pink Floyd in both. With
                    # no room said, the music the user hears is changed where it plays.
                    speaker.unjoin()
                    alone = speaker.player_name  # the speaker may still report its old rooms
                else:
                    speaker = speaker.group.coordinator
            where = alone or _where(speaker.group)
            started.append((speaker, found.label if isinstance(found, Item)
                            else found if isinstance(found, str) else found.title))
            if tracks:
                return self._play_item(speaker, found, where, tracks)
            if isinstance(found, str):
                return self._play_link(speaker, found, where)
            ref = found.reference
            lock, ticket = self._take_over(speaker)
            if type(ref).__name__ == "DidlAudioBroadcast":
                # A station does not play from the queue, so it need not wait out a long
                # playlist still being queued there.
                held = lock.acquire(timeout=QUEUE_WAIT_SECONDS)
                try:
                    self._check_current(speaker, ticket, found.title, where)
                    self._play_station(speaker, ref.get_uri(), found)
                    self._confirm_playing(speaker, where)
                finally:
                    if held:
                        lock.release()
                return f"OK: playing {found.title} in {where}"

            def start() -> tuple[str, None]:  # album or playlist: as in _play_item
                earlier = speaker.queue_size
                speaker.avTransport.AddURIToQueue([
                    ("InstanceID", 0),
                    ("EnqueuedURI", ref.get_uri()),
                    ("EnqueuedURIMetaData", found.resource_meta_data),
                    ("DesiredFirstTrackNumberEnqueued", 0),
                    ("EnqueueAsNext", 0),
                ])
                speaker.play_from_queue(earlier)
                self._confirm_playing(speaker, where)
                _drop_from_queue(speaker, 1, earlier)
                return f"OK: playing {found.title} in {where}", None

            return self._with_queue(speaker, lock, ticket, start, found.title, where)

        try:
            answer = await self._call(run)
        except BaseException:
            if mine and not mine.done():
                mine.set_result(None)  # the other rooms start it themselves, or fail as this
            raise
        if mine and not mine.done():
            mine.set_result(started[0] if started else None)
        return answer

    def _group_everywhere(self) -> tuple[object, list[str]]:
        """Every room in one set, which the others join the first that answers in, and the
        rooms that did not answer. An unplugged one must not keep the music from the rest:
        it kept it from every room."""
        leader, away = None, []
        for s in self.speakers:
            try:
                if leader is None:
                    leader = s.group.coordinator
                elif s.group.coordinator.uid != leader.uid:
                    s.join(leader)
            except Exception as e:  # noqa: BLE001 - SoCo raises many unrelated types
                log.warning("%s left out of all rooms: %s", _name_of(s), e)
                away.append(_name_of(s))
        if leader is None:
            raise ToolError("NOT started: no Sonos speaker answers.", final=True)
        return leader, away

    def _together(self, name: str, room: str | None
                  ) -> tuple[asyncio.Future | None, asyncio.Future | None]:
        """For music asked for in several rooms in one breath ("jazz in the kitchen and the
        living room"): what to wait for and play along with, or what to tell the rooms
        after this one.

        The model makes a call for each room. Started in each, the music played out of
        step, and a playlist in another order. So the first call for some music says, once
        it is done, where it started and what (or None if it did not), and the later calls
        for the same music, with the same words, join that room instead.

        Returns the first call's outcome to wait for, if this is a later one, and this
        call's own to give, if it is the first."""
        said = utterance.get()
        if not said or self._everywhere(room):
            return None, None  # everywhere is one call, which groups the rooms itself
        now = time.monotonic()
        self._starts = {k: v for k, v in self._starts.items()
                        if now - v[0] < TOGETHER_SECONDS}
        key = (said, _genre(name) or " ".join(name.lower().split()))
        if key in self._starts:
            return self._starts[key][1], None
        mine = asyncio.get_running_loop().create_future()
        self._starts[key] = (now, mine)
        return None, mine

    def _play_along(self, speaker, first, what: str) -> str:
        """Have `speaker` play `what`, which was started on `first` for the same words: it
        follows that room, and plays in step with it (`_together`)."""
        if speaker.uid == first.uid:  # the same room again: it plays there already
            return f"OK: playing {what} in {speaker.player_name}"
        self._left.pop(speaker.uid, None)  # it has music of its own now
        # `first` leads its rooms: it was started on as their coordinator, or on its own.
        # Not asked for its group, which SoCo may still give as it was before.
        self._join(speaker, first)
        return f"OK: playing {what} in {speaker.player_name} too, in step with {first.player_name}"

    def _join(self, speaker, leader) -> None:
        """Have `speaker` play what `leader`, which leads its rooms, plays.

        From here it plays what the others do, not its own queue. A playlist still being
        queued there stops: the speaker refuses more tracks once it follows another (UPnP
        800). A batch on its way is waited out first."""
        lock, _ = self._take_over(speaker)
        held = lock.acquire(timeout=QUEUE_WAIT_SECONDS)
        try:
            speaker.join(leader)
        finally:
            if held:
                lock.release()

    def _take_over(self, speaker) -> tuple[threading.Lock, int]:
        """Claim the speaker's queue for new music; hold the returned lock while changing it.

        An earlier request may still be filling the queue in the background. It
        gives up at its next step, and the lock waits out a batch already on
        its way to the speaker, which would otherwise land in the new queue. The
        ticket returned tells whether this request is still the latest there.
        """
        ticket = next(self._tickets)
        self._generation[speaker.uid] = self._asked[speaker.uid] = ticket
        self._queued.pop(speaker.uid, None)  # the queue is no longer what a link left there
        return self._locks.setdefault(speaker.uid, threading.Lock()), ticket

    def _check_current(self, speaker, ticket: int, what: str, where: str) -> None:
        if self._asked.get(speaker.uid) != ticket:
            raise ToolError(f"{what} was not started in {where}: something else was asked "
                            "for there since.", final=True)

    def _with_queue(self, speaker, lock: threading.Lock, ticket: int,
                    job: Callable[[], tuple[str, Callable[[], None] | None]],
                    what: str, where: str) -> str:
        """Run `job` holding the speaker's queue lock, unless something newer was asked for.

        `job` returns the answer and what to do once the lock is free again. A long
        playlist being queued holds the lock for minutes; rather than keep the user
        waiting, the job then runs by itself as soon as the speaker is free.
        """
        def run() -> str:
            try:
                self._check_current(speaker, ticket, what, where)
                answer, after = job()
            finally:
                lock.release()
            if after:
                after()
            return answer

        if lock.acquire(timeout=QUEUE_WAIT_SECONDS):
            return run()

        def later() -> None:
            lock.acquire()
            try:
                run()
            except ToolError as e:
                log.info("%s", e)
            except Exception:
                log.exception("could not start %s in %s", what, where)

        threading.Thread(target=later, daemon=True).start()
        return (f"OK: {what} starts in {where} as soon as the speaker has finished queueing "
                "the music asked for before, which can take up to two minutes.")

    def _find(self, name: str, kind: str | None):
        """What `name` refers to: the user's own music first, then all of Spotify.

        Returns a Spotify Item, the name of a configured link, a Sonos favorite,
        or None.
        """
        kind = {"song": "track"}.get(kind, kind)
        # What was said decides, whatever kind the model made of it. Its own "genre" only
        # says where to look once the name is none of the user's: it called "swiss jazz"
        # one, and the station of that name was passed over.
        known = _genre(name)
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
            found = _pick_playlist(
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

    def _first_tracks(self, item: Item) -> Future:
        """Start fetching the tracks of `item` to queue, in a thread of its own. Gives
        them in parts (`SpotifyLibrary.tracks`), the first of them, and how long it took."""
        def fetch() -> tuple[Iterator[list[str]], list[str], float]:
            began = time.monotonic()
            parts = self.spotify.tracks(item, shuffle=item.kind == "playlist")
            return parts, next(parts, []), time.monotonic() - began

        pool = ThreadPoolExecutor(max_workers=1)
        try:
            return pool.submit(fetch)
        finally:
            pool.shutdown(wait=False)  # its thread ends with the fetch

    def _play_item(self, speaker, item: Item, where: str, tracks: Future) -> str:
        """Start a Spotify item at once and fill the rest of the queue afterwards.

        Queueing a whole long playlist takes a speaker from twenty seconds to
        minutes, so one track is queued first. Only a part of a long playlist is
        even read before that (`tracks`, from `_first_tracks`): the rest is, and is
        queued, while the music plays.
        """
        began = time.monotonic()
        parts, ids, lookup = tracks.result()
        if not ids:
            raise ToolError(f"{item.title} has nothing that can be played.", final=True)
        lock, ticket = self._take_over(speaker)

        def start() -> tuple[str, Callable[[], None]]:  # holding the lock
            refused: list[str] = []
            earlier = speaker.queue_size
            for first in ids[:START_ATTEMPTS]:
                # The track is queued after what is there and jumped to, and the
                # earlier tracks are removed afterwards. The queue is never cleared
                # first: a speaker whose queue was cleared plays the song it had
                # before under the new song's name, and then refuses the next one
                # (measured with test tones and a microphone).
                position = speaker.queue_size
                self._add_tracks(speaker, [first])
                speaker.play_from_queue(position)
                if self._started(speaker):
                    break
                log.warning("%s refused to play %s", where, first)
                refused.append(first)
            else:
                # Leave the queue as it was.
                _drop_from_queue(speaker, earlier + 1, speaker.queue_size - earlier)
                raise ToolError(
                    f"Music did NOT start in {where}: the speaker refused {len(refused)} "
                    "tracks in a row.",
                    final=True,
                )
            _drop_from_queue(speaker, 1, position)
            try:  # the order queued is the order wanted
                speaker.play_mode = "NORMAL"
            except Exception:  # noqa: BLE001 - cosmetic; some sources refuse a play mode
                log.debug("could not reset play mode")
            # The time from when the rooms were ready: the lookup began while they were
            # grouped, and only what was left of it is in the time.
            log.info("%s: playing in %s after %.1fs (lookup %.1fs, %d refused)", item.title,
                     where, time.monotonic() - began, lookup, len(refused))
            rest = [t for t in ids if t != first and t not in refused]
            return (f"OK: playing {item.label} in {where}",
                    lambda: self._top_up(speaker, lock, ticket,
                                         itertools.chain([rest], parts), item.title))

        return self._with_queue(speaker, lock, ticket, start, item.label, where)

    def _top_up(self, speaker, lock: threading.Lock, ticket: int,
                parts: Iterable[list[str]], title: str) -> None:
        """Queue the rest of the tracks, in batches, until other music is put on there.

        `parts` may read the rest of a long playlist as it is gone through, so
        that too happens here, after the music has started. A playlist of
        thousands takes minutes, a few tracks at a time with a pause between.
        """
        def top_up() -> None:
            began, queued = time.monotonic(), 0
            try:
                for part in parts:
                    for i in range(0, len(part), QUEUE_BATCH):
                        if not self._add_batch(speaker, lock, ticket, part[i:i + QUEUE_BATCH],
                                               title, queued):
                            return
                        queued += len(part[i:i + QUEUE_BATCH])
                        if self._background:
                            time.sleep(TOP_UP_PAUSE_SECONDS)
                log.info("%s: %d more tracks queued after %.0fs", title, queued,
                         time.monotonic() - began)
            except Exception:
                log.exception("could not queue the rest of %s", title)

        # Only now that music is playing: filling the queue keeps the speaker busy.
        if self._background:
            threading.Thread(target=top_up, daemon=True).start()
        else:
            top_up()

    def _add_batch(self, speaker, lock: threading.Lock, ticket: int, ids: list[str],
                   title: str, queued: int) -> bool:
        """Queue one batch of a top-up; False when the rest is not to be queued.

        A speaker refuses a batch now and then (UPnP 800, "not a coordinator") with
        nothing changed that Hobo knows of, and one refusal lost the rest of a
        4000-track playlist. It is tried again a little later, and only given up on
        if it is still refused. A speaker that now follows another room is no longer
        playing its own queue: that refusal is the end of it, not a failure.
        """
        from soco.exceptions import SoCoException

        for wait in (*QUEUE_RETRY_SECONDS, None):
            with lock:  # not held while waiting: commands in the meantime need it
                if self._generation.get(speaker.uid) != ticket:
                    return False  # something else has been started since
                try:
                    self._add_tracks(speaker, ids)
                    return True
                except (SoCoException, requests.exceptions.RequestException) as e:
                    refused = e
            if leader := _follows(speaker):
                log.info("%s: no more queued, as %s now plays with %s", title,
                         speaker.player_name, leader)
                return False
            if wait is None:
                break
            log.info("%s: %s refused %d tracks (%s), trying again in %ds", title,
                     speaker.player_name, len(ids), refused, wait)
            if self._background:
                time.sleep(wait)
        log.warning("%s: stopped queueing after %d more tracks, as %s kept refusing them "
                    "(%s)", title, queued, speaker.player_name, refused)
        return False

    def _started(self, speaker) -> bool:
        """True once the speaker is really playing; False if it gave up or stalled."""
        asked = time.monotonic()
        while True:
            state = self._state(speaker)
            waited = time.monotonic() - asked
            if state == "PLAYING":
                return True
            # It reports STOPPED for a moment before it begins, so only believe
            # that after a short while.
            if waited >= START_CHECK_SECONDS or (state == "STOPPED" and waited >= 1.5):
                return False
            time.sleep(0.15)

    def _play_link(self, speaker, name: str, where: str) -> str:
        link = self.links[name]

        def start() -> None:
            shuffle = "/playlist/" in link or ":playlist:" in link
            if not speaker.queue_size:
                raise ToolError(f"{name} has nothing that can be played.", final=True)
            first = random.randrange(speaker.queue_size) if shuffle else 0
            speaker.play_from_queue(first)
            # Only after playback has switched to the queue: a speaker that was
            # last on radio or TV refuses a play mode.
            speaker.play_mode = "SHUFFLE_NOREPEAT" if shuffle else "NORMAL"

        # Sonos keeps the queue, so asking for the same music again needs no reload.
        size = speaker.queue_size
        still_queued = bool(size) and self._queued.get(speaker.uid) == (link, size)
        lock, ticket = self._take_over(speaker)
        if still_queued:
            self._queued[speaker.uid] = (link, size)

            def again() -> tuple[str, None]:
                start()
                self._confirm_playing(speaker, where)
                return f"OK: playing {name} in {where}", None

            return self._with_queue(speaker, lock, ticket, again, name, where)

        def load() -> None:
            began = time.monotonic()
            try:
                with lock:
                    if self._generation.get(speaker.uid) != ticket:
                        raise ToolError(f"{name} was not loaded in {where}: other music was "
                                        "asked for there first.", final=True)
                    speaker.clear_queue()
                    try:
                        self._add_link(speaker, link)
                    except requests.exceptions.Timeout:
                        # We stopped waiting, but the speaker keeps queueing.
                        deadline = time.monotonic() + LOAD_TIMEOUT_SECONDS
                        while speaker.queue_size == 0:
                            if time.monotonic() > deadline:
                                raise
                            time.sleep(1)
                    if self._generation.get(speaker.uid) == ticket:
                        self._queued[speaker.uid] = (link, speaker.queue_size)
                    # Minutes may have passed: a "stop" or other music since then wins.
                    # Started under the lock, so other music cannot slip in between.
                    self._check_current(speaker, ticket, name, where)
                    start()
                took = time.monotonic() - began
                self._load_seconds[speaker.uid] = took
                log.info("%s: %d tracks queued in %s and started after %.0fs",
                         name, speaker.queue_size, where, took)
            except ToolError as e:
                log.info("%s", e)
                raise
            except Exception:
                log.exception("loading %s failed", name)
                raise

        # A long playlist takes Sonos many seconds to queue. Wait a little, then
        # answer and let it finish by itself.
        failure: list[Exception] = []

        def guarded() -> None:
            try:
                load()
            except Exception as e:  # noqa: BLE001 - handed to the caller below
                failure.append(e)

        loader = threading.Thread(target=guarded, daemon=True)
        loader.start()
        loader.join(LOAD_WAIT_SECONDS)
        if failure:
            raise failure[0]
        if loader.is_alive():
            # Older speakers are several times slower at this than new ones.
            known = self._load_seconds.get(speaker.uid)
            wait = f"about {round(known, -1):.0f} seconds" if known else "up to two minutes"
            return (f"OK: {name} is loading in {where}. It is a long list and starts "
                    f"playing by itself in {wait}.")
        self._confirm_playing(speaker, where)
        return f"OK: playing {name} in {where}"

    @staticmethod
    def _play_station(speaker, uri: str, fav) -> None:
        try:
            speaker.play_uri(uri, fav.resource_meta_data)
        except Exception:
            # Favorites saved through the newer TuneIn service can carry an address
            # the speaker rejects. The classic TuneIn form of the same station works.
            station = re.match(r"x-sonosapi-stream:(s\d+)\?", uri)
            if not station:
                raise
            speaker.play_uri(f"x-sonosapi-stream:{station[1]}?sid=254&flags=32", "",
                             title=fav.title)

    async def sonos_group(self, room: str, with_room: str | None = None) -> str:
        def run() -> str:
            speaker = self._speaker(room)
            self._left.pop(speaker.uid, None)  # where it plays is said here and now
            if not with_room:
                speaker.unjoin()
                return f"OK: {speaker.player_name} now plays on its own"
            other = self._speaker(with_room)
            leader = other.group.coordinator
            if speaker.group.coordinator.uid == leader.uid:
                # Told to join the rooms it leads, a speaker is told to follow
                # itself and answers with an error (UPnP 402).
                return (f"OK: {speaker.player_name} and {other.player_name} already play "
                        f"together ({_where(speaker.group)})")
            if self._state(speaker) == "PLAYING" and self._state(other) != "PLAYING":
                # The music is what the rooms are to share. The model names them
                # in the order they were said ("connect the bedroom to the living
                # room"), and the room with the music would go silent with the other.
                speaker, other, leader = other, speaker, speaker.group.coordinator
            self._join(speaker, leader)
            return f"OK: {speaker.player_name} joined {other.player_name}"

        return await self._call(run)

    async def sonos_move_music(self, to_room: str = "", from_room: str | None = None) -> str:
        """Move the music that is on to `to_room`: it plays on there, in the same place in
        the same queue, and stops where it played. From `from_room` alone if the user named
        it, as one of several rooms the music plays in; else from all of them.

        The room it moves to joins the rooms that play first, and those it moves from leave
        after, so that it is never silent. The room that leads them leaves last, as Sonos
        then hands the music to another, which takes it 1 to 10 s: the answer waits for
        that, so that it says how it went."""
        # A room the model gave that the user did not say is its guess at where the music
        # is, which would leave the music playing in the others.
        if not _said(from_room):
            from_room = None
        # "To the kitchen and the bedroom" is a call for each room: the later ones join the
        # first, which the music has moved to by then (`_together`).
        earlier, mine = self._together(MOVED, to_room)
        first = await asyncio.shield(earlier) if earlier else None
        moved: list = []  # the room it moved to: for `mine`

        def run() -> str:
            target = self._destination(to_room)
            if first:
                if self._group_of(target) != self._group_of(first):
                    self._join(target, first.group.coordinator)
                return f"OK: the music plays in {_where(target.group)}"
            if from_room:
                source = self._speaker(from_room)
                sources = [source]
            else:
                source = self._speaker(None)  # the music on, in their room first
                sources = _rooms(source.group)
            leader = source.group.coordinator
            state = self._state(leader)
            if state not in ("PLAYING", "PAUSED_PLAYBACK"):
                raise ToolError(f"NOT done: no music is on in {_where(source.group)} to move.",
                                final=True)
            if self._group_of(target) != leader.uid:
                self._join(target, leader)
            # The rooms that follow first: each that leaves the leader is a handover.
            leaving = sorted((s for s in sources if s.uid != target.uid),
                             key=lambda s: s.uid == leader.uid)
            for speaker in leaving:
                self._left.pop(speaker.uid, None)  # where it plays is said here and now
                speaker.unjoin()
                if self._state(speaker) == "PLAYING":
                    self._pause(speaker)  # on its own now: this cannot reach the others
            self._left.pop(target.uid, None)
            moved.append(target)
            paused = " (paused, as it was)" if state == "PAUSED_PLAYBACK" else ""
            if not leaving:
                return f"OK: the music already plays in {_where(target.group)}{paused}"
            return (f"OK: the music moved from {' and '.join(s.player_name for s in leaving)}; "
                    f"it plays in {_where(target.group)}{paused}")

        try:
            return await self._call(run)
        finally:
            if mine and not mine.done():
                mine.set_result(moved[0] if moved else None)

    def _destination(self, room: str):
        """The room music is moved to: the one named, or with none the user's own."""
        if room and room.lower().strip() not in ("here", "this room"):
            return self._speaker(room)
        if home := self._home():
            return home
        raise ToolError(f"Which room should the music move to? Sonos rooms: {self._names()}")

    async def sonos_status(self, room: str | None = None) -> str:
        def run() -> str:
            speakers = [self._speaker(room)] if room else self.speakers
            parts = []
            for s in speakers:
                try:
                    state = self._state(s).lower().replace("_", " ")
                    text = f"{s.player_name}: {state}, volume {s.volume}"
                    if state == "playing":
                        track = s.group.coordinator.get_current_track_info()
                        title = " by ".join(
                            x for x in (track.get("title"), track.get("artist")) if x)
                        if title:
                            text += f", {title}"
                except Exception as e:
                    if room:
                        raise  # the one asked about: said as a failure
                    log.debug("%r does not answer: %s", s, e)  # not to hide the rest
                    text = f"{_name_of(s)}: not answering"
                parts.append(text)
            return "; ".join(parts)

        return await self._call(run)

    def playing(self) -> list[dict]:
        """What each room's speaker is doing now, for the dashboard. It asks every
        speaker, so it is for a thread, and not for every time the page is drawn."""
        rooms = []
        for s in self.speakers:
            if not getattr(s, "is_visible", True):
                continue  # a surround speaker, or the second of a pair
            room = {"room": s.player_name, "state": "", "volume": None, "title": "",
                    "artist": "", "with": []}
            try:
                room["state"] = self._state(s).lower().replace("_", " ")
                room["volume"] = s.volume
                room["with"] = [m.player_name for m in _rooms(s.group) if m is not s]
                if room["state"] == "playing":
                    # Apart, so the page can show the title over who it is by.
                    track = s.group.coordinator.get_current_track_info()
                    room["title"] = track.get("title") or ""
                    room["artist"] = track.get("artist") or ""
            except Exception as e:  # noqa: BLE001 - one that is away does not hide the rest
                log.debug("could not ask %s what it is playing: %s", s.player_name, e)
                room["state"] = "not answering"
            rooms.append(room)
        return rooms

    @staticmethod
    async def _call(fn) -> str:
        try:
            return await asyncio.to_thread(fn)
        except ToolError:
            raise
        except Exception as e:  # SoCo raises many unrelated types; report them all
            log.exception("Sonos call failed")
            raise ToolError(f"Sonos error: {e}") from e

    def describe(self) -> str:
        if not self.speakers:
            return "Sonos: no speakers found."
        # Favorites are deliberately not listed: the LLM passes on the name it
        # heard and the lookup happens here, so it cannot pick one by itself.
        lines = [f"Sonos rooms: {self._names()}"]
        if self.spotify:
            lines.append("Music: any of the user's playlists, and any artist, album, song "
                         "or genre on Spotify, can be played by name.")
        return "\n".join(lines)

    def tools(self) -> list[Tool]:
        room = {"type": "string",
                # 'all' works too but is only named in the "Which room?" error: said
                # here, the model sent it for a plain "turn it up".
                "description": "Only if the user named a room. Omit to use whatever is playing."}
        # Where the user is (`here`) is not said to the model for music: with no room
        # given, `_speaker` works out which is meant, from that and from where music is.
        return [
            Tool(
                "sonos_control",
                "Resume, pause or skip what is already on, or turn shuffle or repeat on or "
                "off (repeat_one repeats the song now playing). Use play for a bare 'play music', "
                "'start the music' or 'put the music back on', and pause for 'stop'. If the "
                "user names what to play, use sonos_play_music instead.",
                {
                    "type": "object",
                    "properties": {"action": {"type": "string", "enum": list(ACTIONS)},
                                   "room": room},
                    "required": ["action"],
                },
                self.sonos_control,
            ),
            Tool(
                "sonos_volume",
                "Set Sonos volume to a level, or change it relative to now.",
                {
                    "type": "object",
                    "properties": {
                        "room": room,
                        "level": {"type": "integer", "description": "Absolute volume 0-100"},
                        "change": {"type": "integer",
                                   "description": "Relative change, e.g. 10 or -10"},
                    },
                },
                self.sonos_volume,
            ),
            # "The music playlist" is for qwen3.5-35b-a3b. qwen3-8b lost commands with it,
            # and has the wording before it on feature/hobo-pc-qwen-8b.
            Tool(
                "sonos_play_music",
                "Start specific music by name: one of the user's playlists, or an artist, "
                "album, song, radio station or genre. Use whenever the user names what to play "
                "or says playlist, album, artist, song or station: 'start the playlist music' "
                "and 'the music playlist' are name='music', kind='playlist'. Pass the name as "
                "the user said it.",
                {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "The name the user said"},
                        "kind": {"type": "string", "enum": list(KINDS),
                                 "description": "Only if the user said which kind it is"},
                        "room": room,
                    },
                    "required": ["name"],
                },
                self.sonos_play_music,
            ),
            Tool(
                "sonos_group",
                "Make one Sonos room play the same as another, or ungroup it "
                "by leaving with_room out.",
                {
                    "type": "object",
                    "properties": {"room": {"type": "string"}, "with_room": {"type": "string"}},
                    "required": ["room"],
                },
                self.sonos_group,
            ),
            Tool(
                "sonos_move_music",
                "Move the music that is on to another room: it plays on there and stops "
                "where it played. Give from_room only if the user names the room it leaves.",
                {
                    "type": "object",
                    "properties": {"to_room": {"type": "string"},
                                   "from_room": {"type": "string"}},
                    "required": ["to_room"],
                },
                self.sonos_move_music,
            ),
            Tool(
                "sonos_status",
                "Report what is playing and the volume, for one room or all.",
                {"type": "object", "properties": {"room": room}},
                self.sonos_status,
            ),
        ]
