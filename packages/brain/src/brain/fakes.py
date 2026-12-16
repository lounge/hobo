"""Stand-ins for Hue and Sonos that record what was asked of them.

Used by the tests, by `brain-cli --dry-run`, and by `brain-eval` so models can
be compared without touching the real home.
"""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import ClassVar

from .tools.base import match_name
from .tools.lights import LightState, Scene, Target
from .tools.sonos import Sonos
from .tools.spotify import Item

ROOMS = {
    "Living Room": ["Floor Lamp", "Sofa Light"],
    "Kitchen": ["Counter Strip", "Ceiling"],
    "Bedroom": ["Bedside Left", "Bedside Right"],
    "Office": ["Desk Lamp"],
    "Hallway": ["Hallway Spot"],
}
SCENES = {"Living Room": ["Relax", "Movie", "Bright"], "Bedroom": ["Nightlight", "Relax"],
          "Kitchen": ["Cooking"]}


class FakeHue:
    def __init__(self) -> None:
        self.log: list[tuple] = []

    def targets(self) -> list[Target]:
        out = [Target("all", "home", "g-home")]
        for room, lights in ROOMS.items():
            out.append(Target(room, "room", f"g-{room}"))
            out += [Target(name, "light", f"l-{name}", room) for name in lights]
        out.append(Target("Downstairs", "zone", "g-Downstairs"))
        return out

    def scenes(self) -> list[Scene]:
        return [Scene(n, room, f"s-{room}-{n}") for room, names in SCENES.items() for n in names]

    def states(self, target: Target) -> list[LightState]:
        if target.kind == "light":
            names = [target.name]
        elif target.kind == "room":
            names = ROOMS[target.name]
        else:  # the home, and the one zone, which here is every room
            names = [name for lights in ROOMS.values() for name in lights]
        return [LightState(n, True, 60) for n in names]

    async def set_state(self, target: Target, **state) -> None:
        self.log.append(("set_state", target.name, state))

    async def recall_scene(self, scene: Scene) -> None:
        self.log.append(("recall_scene", scene.group, scene.name))

    def snapshot(self, target: Target) -> list:
        return [target.name]

    async def restore(self, snapshot: list) -> None:
        self.log.append(("restore", snapshot[0]))


class FakeSpeaker:
    def __init__(self, name: str, log: list, state: str = "STOPPED") -> None:
        self.player_name, self.uid, self.log = name, name, log
        self._volume, self.state = 20, state
        self.can_resume, self.can_pause, self.track_uri = True, True, "x-file:song"
        self.rejected_uris: set[str] = set()
        self.queue_size, self.play_mode = 3, "NORMAL"  # speakers usually hold an old queue
        self.refuse = 0  # how many coming play_from_queue calls fail to start
        self.position = 0  # queue index last played from
        self.is_visible = True
        self.favorites: list = []  # what the Sonos app would list
        self.music_library = SimpleNamespace(get_sonos_favorites=lambda: self.favorites)
        self.avTransport = SimpleNamespace(RemoveTrackRangeFromQueue=self._drop)
        self.group = SimpleNamespace(coordinator=self, members=[self])

    @property
    def volume(self) -> int:
        return self._volume

    @volume.setter
    def volume(self, v: int) -> None:
        self._volume = v
        self.log.append(("volume", self.player_name, v))

    def get_current_transport_info(self) -> dict:
        return {"current_transport_state": self.state}

    def get_current_track_info(self) -> dict:
        return {"title": "Blue in Green", "artist": "Miles Davis", "uri": self.track_uri}

    def play_uri(self, uri, meta, title="") -> None:
        if uri in self.rejected_uris:
            raise RuntimeError("UPnP Error 402")
        self.log.append(("play_uri", self.player_name, uri))
        self.state = "PLAYING"

    def clear_queue(self) -> None:
        self.log.append(("clear_queue", self.player_name))
        self.queue_size = 0

    def _drop(self, args: list) -> None:
        first, count = dict(args)["StartingIndex"], dict(args)["NumberOfTracks"]
        self.log.append(("drop", self.player_name, first, count))
        self.queue_size -= count

    def play_from_queue(self, index: int) -> None:
        self.log.append(("play_from_queue", self.player_name))
        self.position = index
        if self.refuse > 0:  # as when a speaker reports "not encoded correctly"
            self.refuse -= 1
            self.state = "STOPPED"
        else:
            self.state = "PLAYING"

    def join(self, other) -> None:
        self.log.append(("join", self.player_name, other.player_name))

    def unjoin(self) -> None:
        self.log.append(("unjoin", self.player_name))

    def play(self) -> None:
        self.log.append(("play", self.player_name))
        if self.can_resume:
            self.state = "PLAYING"

    def pause(self) -> None:
        if not self.can_pause:
            raise RuntimeError("pause not allowed")
        self.log.append(("pause", self.player_name))
        self.state = "PAUSED_PLAYBACK"

    def stop(self) -> None:
        self.log.append(("stop", self.player_name))
        self.state = "STOPPED"

    def __getattr__(self, action: str):
        if action in ("next", "previous"):
            return lambda: self.log.append((action, self.player_name))
        raise AttributeError(action)


class DidlAudioBroadcast:
    """Named like SoCo's radio-station class, which is what the Sonos tool checks."""


def fake_favorite(title: str, uri: str = ""):
    ref = DidlAudioBroadcast()
    ref.resources = ["stream"]
    ref.get_uri = lambda: uri or f"x-radio:{title}"
    return SimpleNamespace(title=title, reference=ref, resource_meta_data="")


def fake_speakers(log: list) -> list[FakeSpeaker]:
    return [FakeSpeaker("Bedroom", log), FakeSpeaker("Kitchen", log, "PLAYING"),
            FakeSpeaker("TV Room", log)]


def fake_sonos(log: list, favorites: Sequence[str] = (), **kwargs) -> Sonos:
    """The Sonos tools over pretend speakers, with everything they do recorded in `log`."""
    saved = [fake_favorite(title) for title in favorites]
    speakers = fake_speakers(log)
    for speaker in speakers:
        speaker.favorites = saved

    def add_tracks(speaker, ids: list[str]) -> None:
        log.append(("queue", speaker.player_name, ids[0], len(ids)))
        speaker.queue_size += len(ids)

    kwargs.setdefault("add_tracks", add_tracks)
    return Sonos(speakers, saved, background=False, **kwargs)


FAVORITES = ["Radio Swiss Jazz", "Morning Coffee", "Discover Weekly"]


class FakeSpotify:
    """A small pretend Spotify: a few playlists of the user's and a tiny catalogue."""

    PLAYLISTS = ("musik", "Jobb", "Bluegrass", "Hip Hop")
    CATALOGUE: ClassVar[dict] = {
        "artist": [("Sleep Token", "")],
        "album": [("Take Me Back To Eden", "Sleep Token")],
        "track": [("Free Bird", "Lynyrd Skynyrd")],
        "playlist": [("Jazz Classics", "")],
    }

    def playlists(self, refresh: bool = False) -> list[Item]:
        return [Item("playlist", t, f"spotify:playlist:{t}") for t in self.PLAYLISTS]

    def search(self, kind: str, query: str) -> list[Item]:
        items = [Item(kind, title, f"spotify:{kind}:{title}", artist)
                 for title, artist in self.CATALOGUE.get(kind, [])]
        found = match_name(query, items, lambda i: i.title)
        return [found] if found else []

    def tracks(self, item: Item, limit: int, shuffle: bool) -> list[str]:
        return [item.id] if item.kind == "track" else [f"{item.id}#{n}" for n in range(1, 6)]
