"""Sonos control over the local network (SoCo).

SoCo is blocking, so every call runs in a worker thread. Transport commands
(play, pause, next) go to the group coordinator; volume is per speaker.

Here are the tools and which room is meant. What was said is read for them in
`sonos_words`, the music asked for is found in `sonos_music`, and the queue is filled and
started in `sonos_queue`.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import math
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any

import requests

from ..words import squash
from .base import (
    Tool,
    ToolError,
    asker,
    here,
    match_name,
    turn_number,
    utterance,
    whole_number,
)
from .sonos_music import Finding
from .sonos_queue import Queueing, add_share_link, add_spotify_tracks
from .sonos_words import (
    everywhere,
    genre_asked,
    room_said,
    said_of_the_lights,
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
KINDS = ("playlist", "artist", "album", "song", "station", "genre")
# What `_together` keys a move by, beside what was said: no music's name.
MOVED = "\x00moved"
# How long after music is asked for in one room the same words may ask for it in another
# (`_together`): the model's calls for one command come within a few seconds.
TOGETHER_SECONDS = 15.0
# What a speaker plays that Sonos sends no title for, by the start of the track's URI: the
# TV's sound into a soundbar, which takes over even from music, and a line-in. Named here,
# or the dashboard had "No title" playing in the room.
NAMED_SOURCES = {"x-sonos-htastream:": "TV", "x-rincon-stream:": "Line-in"}
# How soon after the speakers were looked for they may be looked for again for a room
# asked for that no speaker known is in, or a speaker that did not answer (`look_again`). A
# room with no speaker at all is asked for too, and one unplugged does not answer, and each
# look holds the command up until a speaker answers, or for the 3 s `discover` waits if
# none does.
LOOK_ASKED_EVERY_S = 30.0
# What SoCo raises, through requests, for a speaker that does not answer: unplugged, or at
# another address now, its lease renewed or the router started again.
UNANSWERED = (requests.exceptions.ConnectionError, requests.exceptions.Timeout,
              ConnectionError, TimeoutError)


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


def _rooms(group) -> list:
    """One speaker per room: surround speakers and the second of a stereo pair follow theirs."""
    return sorted((m for m in group.members if m.is_visible), key=lambda m: m.player_name)


def _where(group) -> str:
    return " and ".join(m.player_name for m in _rooms(group))


def _what_plays(track: dict) -> tuple[str, str]:
    """The title of the track playing and who it is by, from `get_current_track_info`;
    the TV or a line-in by that name (`NAMED_SOURCES`)."""
    uri = track.get("uri") or ""
    for prefix, name in NAMED_SOURCES.items():
        if uri.startswith(prefix):
            return name, ""
    return track.get("title") or "", track.get("artist") or ""


class NoSuchRoom(ToolError):
    """No speaker known is in the room asked for, or none is known at all: one may have
    come since the speakers were last looked for (`Sonos._call`)."""


class NotAnswering(ToolError):
    """A speaker did not answer: it may be at another address now (`Sonos._call`)."""


class SomeAway(NotAnswering):
    """The same, of one among others, which can be done without if it is not found: raised
    before anything is done to them (`Sonos._without`)."""


class Sonos(Finding, Queueing):
    """The Sonos tools offered to the LLM. `speakers` are soco.SoCo objects."""

    def __init__(self, speakers: list, favorites: list | None = None,
                 links: dict[str, str] | None = None, add_link=None,
                 spotify: SpotifyLibrary | None = None, add_tracks=None,
                 background: bool = True,
                 find_speakers: Callable[[], list] | None = None) -> None:
        self.speakers = speakers
        # How the speakers are looked for again (`look_again`), and when they last were:
        # on the network for the real home (`connect`), and else nowhere, so that no
        # pretend home or test finds the real speakers.
        self._find_speakers = find_speakers or list
        self._looked_at = -math.inf
        self._looking = asyncio.Lock()  # one look at a time
        # Told, on the event loop, once the speakers have been looked for again and some
        # found: the home then offers the model their rooms as they are now.
        self.found: Callable[[], Awaitable[None]] | None = None
        self._favorites = favorites
        self.spotify = spotify
        self._add_tracks = add_tracks or (
            lambda speaker, ids: add_spotify_tracks(speaker, ids, self.spotify.service_type)
        )
        self._background = background  # False in tests: top up the queue before returning
        # Every command gets a ticket, so work left running knows when it has been overtaken.
        self._tickets = itertools.count(1)
        self._asked: dict[str, int] = {}  # speaker -> ticket of the latest command there
        self._generation: dict[str, int] = {}  # speaker -> ticket of the music it queues for
        self._locks: dict[str, threading.Lock] = {}  # speaker -> one queue change at a time
        # Spoken name -> streaming-service link (e.g. a Spotify playlist), from config.
        self.links = links or {}
        self._add_link = add_link or add_share_link
        self._queued: dict[str, tuple[str, int]] = {}  # speaker -> (link, queue size)
        self._load_seconds: dict[str, float] = {}  # speaker -> how long its last load took
        # Speaker stopped by taking it out of the rooms it played with -> one of those, to
        # go back to when it is asked to play again (`_leave`, `_rejoin`). By their uids:
        # the speaker kept would ask the address it had then.
        self._left: dict[str, str] = {}
        # (what was said, the music) -> when it was asked for, and where it started then
        # (`_together`).
        self._starts: dict[tuple[str, str], tuple[float, asyncio.Future]] = {}

    @classmethod
    async def connect(cls, links: dict[str, str] | None = None) -> Sonos:
        speakers = await asyncio.to_thread(discover)
        self = cls(speakers, links=links, find_speakers=discover)
        if speakers:
            await asyncio.to_thread(self._start)
        return self

    def _start(self) -> None:
        """What is asked of the first speakers found: the favorites, and Spotify through
        them. Blocking, as SoCo is."""
        self.favorites(refresh=True)
        if self.spotify is None:
            self.spotify = SpotifyLibrary.connect(self.speakers[0])

    async def look_again(self, asked: bool = False, known: list | None = None) -> bool:
        """Look for the speakers again: those that answer are the ones there are now, any
        plugged in or woken since among them, each at the address it has now. If none
        answers, those known are kept: a multicast missed is no proof that they are gone.
        True if the speakers are other than they were.

        `asked`: for a room that no speaker known is in, or a speaker that did not answer,
        and so not within LOOK_ASKED_EVERY_S of the last look. `known`: the speakers as they
        were when it was missed. Another look may have found others since: of two rooms
        paused in one breath, each at a new address, the second was not looked for, as the
        first just had been, and failed."""
        async with self._looking:
            if known is not None and self.speakers != known:
                return True
            if asked and self._looked_lately():
                return False
            return await self._look()

    def _looked_lately(self) -> bool:
        return time.monotonic() - self._looked_at < LOOK_ASKED_EVERY_S

    async def _look(self) -> bool:
        self._looked_at = time.monotonic()
        try:
            found = await asyncio.to_thread(self._find_speakers)
        except Exception as e:  # noqa: BLE001 - e.g. no network yet: looked for again later
            log.debug("could not look for Sonos speakers: %s", e)
            return False
        if not found:
            return False
        before, self.speakers = self.speakers, found
        if not before:
            await asyncio.to_thread(self._start)
        if self.found:
            await self.found()
        return found != before

    def favorites(self, refresh: bool = False) -> list:
        if self._favorites is None or refresh:
            # Any speaker lists them: asked of the first alone, one unplugged or asleep
            # failed every request for music not found among them yet, also on Spotify.
            for speaker in self.speakers:
                try:
                    found = speaker.music_library.get_sonos_favorites()
                    break
                except Exception as e:  # noqa: BLE001 - SoCo raises many unrelated types
                    log.debug("%s does not list the favorites: %s", _name_of(speaker), e)
            else:
                log.warning("no Sonos speaker answers; the favorites are as they were")
                return self._favorites or []
            # Some favorites are only folders to browse (Sonos Radio's station
            # lists); they have nothing to play, so leave them out.
            self._favorites = [f for f in found if getattr(f.reference, "resources", None)]
        return self._favorites

    def _home(self):
        """The speaker in the room the user is in: that of the bindle they spoke to, if it
        has said which room that is and there is a speaker in it."""
        room = here.get()
        return match_name(room, self.speakers, _name_of, rooms=True) if room else None

    def _named(self, room: str | None) -> str | None:
        """The room the model gave, if the user named it for the music that is on. The
        one they are in, given without having been said, is no more than a guess that
        they mean the music there: it is dropped, and `_speaker` looks at where the music
        is. So is one they said only of the lights, which the model gives for "dim the
        living room and pause the music"."""
        if said_of_the_lights(room):
            return None
        home, said = self._home(), squash(utterance.get())
        if (room and home and said
                and match_name(room, self.speakers, _name_of, rooms=True) is home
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
            raise NoSuchRoom("No Sonos speakers found on the network.")
        if not room:
            if len(self.speakers) == 1:
                return self.speakers[0]
            home = self._home()
            if home and start:
                return home
            states, away = self._states()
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
                self._without(away)  # the music may be on there
                if home:  # no music anywhere: theirs is the room to say so of
                    return home
            raise ToolError(f"Which room? Sonos rooms: {self._names()}, or 'all'")
        found = match_name(room, self.speakers, _name_of, rooms=True)
        if not found:
            raise NoSuchRoom(f"No Sonos room called '{room}'. Sonos rooms: {self._names()}")
        return found

    def _names(self) -> str:
        return ", ".join(_name_of(s) for s in self.speakers)

    @staticmethod
    def _ask_each[T](speakers: list, ask: Callable[[Any], T]
                     ) -> tuple[list[tuple[Any, T]], list[str]]:
        """What `ask` gives for each speaker that answers, and the names of those that do
        not. The one way every speaker is asked, so that one that is away neither keeps the
        rest from being asked nor goes unsaid: "pause the music everywhere" was done "in
        every room" with one that did not answer playing on."""
        answers, away = [], []
        for s in speakers:
            try:
                answers.append((s, ask(s)))
            except Exception as e:  # noqa: BLE001 - SoCo raises many unrelated types
                log.debug("%r does not answer: %s", s, e)
                away.append(_name_of(s))
        return answers, away

    def _without(self, away: list[str]) -> None:
        """Go on without the speakers in `away`, unless they have not been looked for lately:
        then they are, and the command is run again (`_call`). So to be called before the
        command does anything."""
        if away and not self._looked_lately():
            raise SomeAway(f"Sonos error: {' and '.join(away)} did not answer")

    def _every_room(self, missed: list[str]) -> list:
        """The speakers that answer, for a command for them all. Into `missed`, which the
        command keeps from one run to the next, go the names of those that do not, also of
        one that a look then left out."""
        # Its volume too, which is asked of the speaker itself: its group, SoCo may give from
        # memory.
        answers, away = self._ask_each(self.speakers, lambda s: (s.group.coordinator, s.volume))
        here = [s for s, _ in answers]
        names = {_name_of(s) for s in here}
        missed[:] = [name for name in dict.fromkeys([*missed, *away]) if name not in names]
        self._without(away)
        return here

    @staticmethod
    def _group_of(speaker) -> str | None:
        """Which set of rooms the speaker plays in, by its coordinator's uid. None for
        one that does not answer: unplugged, asleep, or gone from the network."""
        try:
            return speaker.group.coordinator.uid
        except Exception as e:  # noqa: BLE001 - SoCo raises many unrelated types
            log.debug("%r does not answer: %s", speaker, e)
            return None

    def _states(self) -> tuple[dict[str, tuple], list[str]]:
        """What each set of rooms is doing: its coordinator and transport state, by the
        coordinator's uid. And the names of those that do not answer, which are left out:
        one speaker that is away must not stop "pause the music" finding the music in all
        the others."""
        states: dict[str, tuple] = {}

        def ask(s) -> None:
            leader = s.group.coordinator
            if leader.uid not in states:
                states[leader.uid] = (leader, self._state(s))

        _, away = self._ask_each(self.speakers, ask)
        return states, away

    @staticmethod
    def _state(speaker) -> str:
        return speaker.group.coordinator.get_current_transport_info()["current_transport_state"]

    async def sonos_control(self, action: str, room: str | None = None) -> str:
        if action == "stop":
            action = "pause"
        if action not in ACTIONS:
            raise ToolError(f"Unknown action '{action}'. Use one of: {', '.join(ACTIONS)}")

        if everywhere(room):
            if action == "play":
                raise ToolError("Say which room to start the music in, or what to play.")
            missed: list[str] = []
            return await self._call(lambda: self._control_everywhere(action, missed))

        def run() -> str:
            named = self._named(room)  # asks the speakers their names: not on the event loop
            speaker = self._speaker(named, resume=action == "play")
            if action in MODES and named:
                speaker = self._not_made_up(speaker)
            return self._control(action, speaker, alone=room_said(named))

        return await self._call(run)

    def _control_everywhere(self, action: str, missed: list[str]) -> str:
        """`action` in every set of rooms that answers; pause only where music plays. One
        that fails, or does not answer (`missed`), is said beside those done: the rest are
        still done, and the model is not to think nothing was."""
        answers, away = self._ask_each(self._every_room(missed), lambda s: s.group.coordinator)
        failed = [f"{name} (did not answer)" for name in [*missed, *away]]
        leaders = {leader.uid: leader for _, leader in answers}
        done, unanswered = [], len(failed)
        for leader in leaders.values():
            try:
                if action != "pause" or self._state(leader) == "PLAYING":
                    done.append(self._control(action, leader).removeprefix("OK: "))
            except Exception as e:  # noqa: BLE001 - SoCo raises many unrelated types
                log.warning("%s in %s failed: %s", action, _name_of(leader), e)
                failed.append(f"{_name_of(leader)} ({e})")
        if failed and not done:
            if leaders and len(failed) == unanswered:
                return ("Nothing was playing in the rooms that answer. NOT done in "
                        f"{'; '.join(failed)}.")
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
        self._left[speaker.uid] = others[0].uid
        if speaker.get_current_transport_info()["current_transport_state"] == "PLAYING":
            self._pause(speaker)  # on its own now: this cannot reach the others
        return (f"OK: music stopped in {speaker.player_name}; it plays on in "
                f"{' and '.join(m.player_name for m in others)}")

    def _rejoin(self, speaker) -> str | None:
        """Put a room that `_leave` stopped back with the rooms it left, if they still
        play: on its own it has nothing to play on with."""
        left = self._left.pop(speaker.uid, None)
        other = next((s for s in self.speakers if s.uid == left), None) if left else None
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

    async def sonos_volume(
        self, room: str | None = None, level: int | None = None, change: int | None = None
    ) -> str:
        level, change = whole_number(level, "level"), whole_number(change, "change")
        if level is None and change is None:
            raise ToolError("Give either level (0-100) or change (e.g. +10 or -10).")
        all_rooms = everywhere(room)

        missed: list[str] = []
        wanted: dict[str, int] = {}  # by uid, for a run after a speaker was looked for

        def set_on(s) -> str:
            # What it is to be, worked out once: run again, "turn it up by 10" was 20 in the
            # rooms done before the one that did not answer.
            if s.uid not in wanted:
                wanted[s.uid] = max(0, min(100, level if level is not None
                                           else s.volume + change))
            s.volume = wanted[s.uid]
            return f"{s.player_name} volume {s.volume}"

        def run() -> str:
            if not all_rooms:
                named = self._named(room)  # asks the speakers their names
                speaker = self._speaker(named)
                # No room named: apply to every speaker playing together.
                return "OK: " + ", ".join(
                    set_on(s) for s in ([speaker] if named else _rooms(speaker.group)))
            # Every room: one that does not answer is said, and the others still are set.
            answers, away = self._ask_each(self._every_room(missed), set_on)
            done, away = [said for _, said in answers], [*missed, *away]
            if not done:
                raise ToolError("NOT done: no Sonos speaker answers.", final=True)
            return ("OK: " if not away else "Done only in part: ") + ", ".join(done) + (
                f"; {' and '.join(away)} did not answer" if away else "")

        return await self._call(run)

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
        missed: list[str] = []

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
            if everywhere(room):
                speaker, away = self._group_everywhere(missed)
                # The speaker may not report its new rooms yet.
                alone = "all rooms" + (f" but {' and '.join(away)}, which did not answer"
                                       if away else "")
                self._left.clear()
            else:
                speaker = self._speaker(room, start=True)
                self._left.pop(speaker.uid, None)  # it has music of its own now
                if room_said(room) and len(_rooms(speaker.group)) > 1:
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
            return self._play_favorite(speaker, found, where)

        try:
            answer = await self._call(run)
        except BaseException:
            if mine and not mine.done():
                mine.set_result(None)  # the other rooms start it themselves, or fail as this
            raise
        if mine and not mine.done():
            mine.set_result(started[0] if started else None)
        return answer

    def _group_everywhere(self, missed: list[str]) -> tuple[Any, list[str]]:
        """Every room in one set, which the others join the first that answers in, and the
        rooms that did not answer. An unplugged one must not keep the music from the rest:
        it kept it from every room."""
        leader: Any = None

        def join(s) -> None:
            nonlocal leader
            if leader is None:
                leader = s.group.coordinator
            elif s.group.coordinator.uid != leader.uid:
                s.join(leader)

        _, away = self._ask_each(self._every_room(missed), join)
        if leader is None:
            raise ToolError("NOT started: no Sonos speaker answers.", final=True)
        return leader, [*missed, *away]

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
        call's own to give, if it is the first.

        By the turn, its bindle's and its number, and not by the words alone: "play some
        jazz", "stop", "play some jazz" again was answered "OK: playing" from the first, and
        nothing played."""
        said = utterance.get()
        if not said or everywhere(room):
            return None, None  # everywhere is one call, which groups the rooms itself
        now = time.monotonic()
        self._starts = {k: v for k, v in self._starts.items()
                        if now - v[0] < TOGETHER_SECONDS}
        key = (asker.get(), turn_number.get(), said,
               genre_asked(name) or " ".join(name.lower().split()))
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
        if not room_said(from_room):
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
            # The room the user is in, put in by the model, is a guess (`_named`): "what's
            # playing?" said only of that room, where nothing was.
            named = self._named(room)  # asks the speakers their names: not on the event loop
            speakers = [self._speaker(named)] if named else self.speakers
            if not named:
                self._without(self._ask_each(speakers, self._state)[1])
            parts = []
            for s in speakers:
                try:
                    state = self._state(s).lower().replace("_", " ")
                    text = f"{s.player_name}: {state}, volume {s.volume}"
                    if state == "playing":
                        track = s.group.coordinator.get_current_track_info()
                        title = " by ".join(x for x in _what_plays(track) if x)
                        if title:
                            text += f", {title}"
                except Exception as e:
                    if named:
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
            # Its name, and whether it is a room, are asked of it too, and SoCo asks the
            # network for them when it has not lately: one away hid every room's music.
            room = {"room": _name_of(s), "state": "", "volume": None, "title": "",
                    "artist": "", "with": []}
            try:
                if not getattr(s, "is_visible", True):
                    continue  # a surround speaker, or the second of a pair
                room["state"] = self._state(s).lower().replace("_", " ")
                room["volume"] = s.volume
                room["with"] = [m.player_name for m in _rooms(s.group) if m is not s]
                if room["state"] == "playing":
                    # Apart, so the page can show the title over who it is by.
                    track = s.group.coordinator.get_current_track_info()
                    room["title"], room["artist"] = _what_plays(track)
            except Exception as e:  # noqa: BLE001 - one that is away does not hide the rest
                log.debug("could not ask %s what it is playing: %s", room["room"], e)
                room["state"] = "not answering"
            rooms.append(room)
        return rooms

    async def _call(self, fn) -> str:
        """Run `fn`, which asks the speakers, in a thread. For a room that no speaker known
        is in, or a speaker that did not answer, the speakers are looked for, and `fn` is run
        again if they have changed, or can be done without (`SomeAway`). It raises the first
        and the last before it has done anything to them, and `NotAnswering` at the first
        thing asked of that speaker, which may have done it all the same if it was only slow
        to say so; what `fn` asked of the others before is asked again as it was, of the
        rooms they are in now. One whose address had changed failed every command until the
        speakers were next looked for, up to `devices.SONOS_AGAIN_S` later."""
        known = self.speakers
        try:
            return await self._in_thread(fn)
        except (NoSuchRoom, NotAnswering) as e:
            changed = await self.look_again(asked=True, known=known)
            if not changed and not isinstance(e, SomeAway):
                raise
        return await self._in_thread(fn)

    @staticmethod
    async def _in_thread(fn) -> str:
        try:
            return await asyncio.to_thread(fn)
        except ToolError:
            raise
        except UNANSWERED as e:
            log.warning("a Sonos speaker did not answer: %s", e)
            raise NotAnswering(f"Sonos error: {e}") from e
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
                acts=True,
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
                acts=True,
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
                acts=True,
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
                acts=True,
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
                acts=True,
            ),
            Tool(
                "sonos_status",
                "Report what is playing and the volume, for one room or all.",
                {"type": "object", "properties": {"room": room}},
                self.sonos_status,
            ),
        ]
