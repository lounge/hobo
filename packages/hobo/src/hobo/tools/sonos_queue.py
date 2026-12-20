"""Filling a Sonos speaker's queue and starting what is in it: `Queueing`, which `Sonos`
is made of with the rest of the Sonos tools. Every command gets a ticket, so that work left
running (a long playlist queued for minutes) knows when it has been overtaken."""

from __future__ import annotations

import contextvars
import itertools
import logging
import random
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor

import requests

from .base import ToolError
from .spotify import Item

# Logged as the Sonos tools: this is part of what they do, and is shown under their name.
log = logging.getLogger("hobo.tools.sonos")

PLAY_CHECK_SECONDS = 3.0  # how long to wait for music to really start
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


def add_share_link(speaker, link: str) -> None:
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


def add_spotify_tracks(speaker, track_ids: list[str], service_type: int) -> None:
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


def _start_thread(work: Callable[[], None]) -> threading.Thread:
    """Run `work` in a thread of its own, in a copy of this one's context, as
    `asyncio.to_thread` runs `Sonos._call`'s: what was said (`utterance`), in which room
    (`here`) and to which bindle (`asker`) are then what they were when the music was asked
    for, should anything there come to read them. A plain thread starts with none set."""
    thread = threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True)
    thread.start()
    return thread


class Queueing:
    """The queue and playback machinery of `Sonos`. It uses what `Sonos.__init__` makes:
    `spotify`, which tracks are read from; `links`, the share links in the config;
    `_background`, False in tests, which then wait for what would otherwise run by itself;
    the tickets (`_tickets`, `_asked`, `_generation`), `_locks`, `_queued` and
    `_load_seconds`; and `_add_tracks` and `_add_link`, how tracks and links reach a
    speaker. And `Sonos._state`, a speaker's transport state."""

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

        _start_thread(later)
        return (f"OK: {what} starts in {where} as soon as the speaker has finished queueing "
                "the music asked for before, which can take up to two minutes.")

    def _play_favorite(self, speaker, found, where: str) -> str:
        """Play a Sonos favorite: a station as it is, an album or a playlist through the
        queue."""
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

    def _first_tracks(self, item: Item) -> Future:
        """Start fetching the tracks of `item` to queue, in a thread of its own. Gives
        them in parts (`SpotifyLibrary.tracks`), the first of them, and how long it took."""
        def fetch() -> tuple[Iterator[list[str]], list[str], float]:
            began = time.monotonic()
            parts = self.spotify.tracks(item, shuffle=item.kind == "playlist")
            return parts, next(parts, []), time.monotonic() - began

        pool = ThreadPoolExecutor(max_workers=1)
        try:
            return pool.submit(contextvars.copy_context().run, fetch)  # as _start_thread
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
            _start_thread(top_up)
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

        loader = _start_thread(guarded)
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
