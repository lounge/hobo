"""The pretend home: stand-ins for the lights, the speakers, Spotify, the internet,
the camera, the timers, the calendar and the phone, that record what was asked of them.

Used by the tests, by `hobo-cli --dry-run`, and by `hobo-eval` so models can
be compared without touching the real home.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import ClassVar

from .tools.base import match_name
from .tools.lights import LightState, Scene, Target
from .tools.sonos import Sonos
from .tools.spotify import Item

# The speaker's play modes, as (shuffle, repeat).
PLAY_MODES = {"NORMAL": (False, False), "SHUFFLE_NOREPEAT": (True, False), "SHUFFLE": (True, True),
              "REPEAT_ALL": (False, True), "SHUFFLE_REPEAT_ONE": (True, "ONE"),
              "REPEAT_ONE": (False, "ONE")}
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
    """A Hue bridge with the rooms, lights and scenes above, or others for a test."""

    def __init__(self, rooms: dict[str, list[str]] | None = None,
                 scenes: dict[str, list[str]] | None = None) -> None:
        self.rooms, self._scenes = rooms or ROOMS, scenes or SCENES
        self.log: list[tuple] = []
        self.changed: list[Target] = []  # in full, as the log has only names

    def targets(self) -> list[Target]:
        out = [Target("all", "home", "g-home")]
        for room, lights in self.rooms.items():
            out.append(Target(room, "room", f"g-{room}"))
            out += [Target(name, "light", f"l-{room}-{name}", room) for name in lights]
        out.append(Target("Downstairs", "zone", "g-Downstairs"))
        return out

    def scenes(self) -> list[Scene]:
        return [Scene(n, room, f"s-{room}-{n}") for room, names in self._scenes.items()
                for n in names]

    def states(self, target: Target) -> list[LightState]:
        if target.kind == "light":
            names = [target.name]
        elif target.kind == "room":
            names = self.rooms[target.name]
        else:  # the home, and the one zone, which here is every room
            names = [name for lights in self.rooms.values() for name in lights]
        return [LightState(n, True, 60) for n in names]

    async def set_state(self, target: Target, **state) -> None:
        self.log.append(("set_state", target.name, state))
        self.changed.append(target)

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
        self.fixed_order = False  # as on radio or TV: no play mode can be set
        self.position = 0  # queue index last played from
        self.is_visible = True
        self.favorites: list = []  # what the Sonos app would list
        self.music_library = SimpleNamespace(get_sonos_favorites=lambda: self.favorites)
        self.avTransport = SimpleNamespace(RemoveTrackRangeFromQueue=self._drop,
                                           AddURIToQueue=self._add_uri)
        self.group = SimpleNamespace(coordinator=self, members=[self])

    @property
    def volume(self) -> int:
        return self._volume

    @volume.setter
    def volume(self, v: int) -> None:
        self._volume = v
        self.log.append(("volume", self.player_name, v))

    # Shuffle and repeat are one setting of the speaker's, as on a real one.
    @property
    def shuffle(self) -> bool:
        return PLAY_MODES[self.play_mode][0]

    @shuffle.setter
    def shuffle(self, on: bool) -> None:
        self._set_mode("shuffle", on, (on, self.repeat))

    @property
    def repeat(self) -> bool | str:
        return PLAY_MODES[self.play_mode][1]

    @repeat.setter
    def repeat(self, repeat: bool | str) -> None:
        self._set_mode("repeat", repeat, (self.shuffle, repeat))

    def _set_mode(self, what: str, value: bool | str, meaning: tuple) -> None:
        if self.fixed_order:
            from soco.exceptions import SoCoUPnPException

            raise SoCoUPnPException("UPnP Error 712 received: Play mode not supported",
                                    "712", "")
        self.log.append((what, self.player_name, value))
        self.play_mode = {mode: name for name, mode in PLAY_MODES.items()}[meaning]

    def get_current_transport_info(self) -> dict:
        return {"current_transport_state": self.state}

    def get_current_track_info(self) -> dict:
        if self.track_uri.startswith(("x-sonos-htastream:", "x-rincon-stream:")):
            # The TV or a line-in: a real speaker sends no title for either.
            return {"title": "", "artist": "", "uri": self.track_uri}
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

    def _add_uri(self, args: list) -> None:  # a saved album or playlist: ten tracks here
        self.log.append(("add_uri", self.player_name, dict(args)["EnqueuedURI"]))
        self.queue_size += 10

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
        # As a real one: it leaves the rooms it played with, and plays what the others do.
        leader = other.group.coordinator
        if leader is self:  # told to follow itself, a real one says no
            raise RuntimeError("UPnP Error 402 received: Invalid Args")
        if self in leader.group.members:
            return
        self._part()
        leader.group.members = [*leader.group.members, self]
        self.group, self.state = leader.group, leader.state

    def unjoin(self) -> None:
        self.log.append(("unjoin", self.player_name))
        self._part()

    def _part(self) -> None:
        # As a real one: it is quiet on its own, and the rooms it played with play on,
        # led by another of theirs if it led them.
        rest = [m for m in self.group.members if m is not self]
        if rest:
            if self.group.coordinator is self:
                self.group.coordinator, rest[0].state = rest[0], self.state
            self.group.members = rest
            self.group = SimpleNamespace(coordinator=self, members=[self])
            self.state = "STOPPED"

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


class DidlPlaylistContainer:
    """Named like SoCo's class for a saved playlist: played from the queue."""


def fake_favorite(title: str, uri: str = "", station: bool = True):
    ref = DidlAudioBroadcast() if station else DidlPlaylistContainer()
    ref.resources = ["stream"]
    ref.get_uri = lambda: uri or f"x-{'radio' if station else 'playlist'}:{title}"
    return SimpleNamespace(title=title, reference=ref, resource_meta_data="")


def fake_speakers(log: list) -> list[FakeSpeaker]:
    return [FakeSpeaker("Bedroom", log), FakeSpeaker("Kitchen", log, "PLAYING"),
            FakeSpeaker("Living Room", log)]


class FakeDiscovery:
    """SoCo's `discover` on a pretend network: the speakers that answer now, by name, as it
    gives them. Change `answering` for one plugged in, woken, unplugged, or given another
    address (another speaker of the same name, as SoCo makes one for each address)."""

    def __init__(self, answering: Sequence = ()) -> None:
        self.answering = list(answering)
        self.looks = 0

    def __call__(self) -> list:
        self.looks += 1
        return sorted(self.answering, key=lambda s: s.player_name)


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
    kwargs.setdefault("background", False)
    return Sonos(speakers, saved, **kwargs)


FAVORITES = ["Radio Swiss Jazz", "Morning Coffee", "Discover Weekly"]


class FakeSpotify:
    """A small pretend Spotify: a few playlists of the user's and a tiny catalogue."""

    PLAYLISTS = ("musik", "Jobb", "Bluegrass", "Hip Hop")
    CATALOGUE: ClassVar[dict] = {
        "artist": [("Sleep Token", "")],
        "album": [("Take Me Back To Eden", "Sleep Token")],
        "track": [("Free Bird", "Lynyrd Skynyrd")],
        # Whose each is, as the real search tells: someone else's comes before Spotify's.
        "playlist": [("jazz bar", "mishelle"), ("Jazz Classics", "Spotify"), ("rave", "Spotify"),
                     ("Trance Classics", "Spotify"), ("Best Blues", "Kamilgla"),
                     ("Cozy Dinner", "Spotify")],
    }
    RELATED: ClassVar[dict] = {"rave": "trance"}  # found for a word that is not in its title

    def playlists(self, refresh: bool = False) -> list[Item]:
        return [Item("playlist", t, f"spotify:playlist:{t}") for t in self.PLAYLISTS]

    def search(self, kind: str, query: str, count: int = 5) -> list[Item]:
        items = [Item(kind, title, f"spotify:{kind}:{title}", artist)
                 for title, artist in self.CATALOGUE.get(kind, [])]
        if kind == "playlist":
            # The real search gives several, and not only those with the word in the title.
            words = set(query.lower().split())
            return [i for i in items if words & set(
                f"{i.title} {self.RELATED.get(i.title, '')}".lower().split())][:count]
        found = match_name(query, items, lambda i: i.title)
        return [found][:count] if found else []

    def tracks(self, item: Item, shuffle: bool) -> Iterator[list[str]]:
        # In parts, as the real one gives them. Everything here is short: one part.
        yield [item.id] if item.kind == "track" else [f"{item.id}#{n}" for n in range(1, 6)]


# What the outside world answers in the pretend home, by address.
FAKE_FEEDS = {"Daily Planet": "https://planet.example/rss",
              "The Bugle": "https://bugle.example/atom"}

_FORECAST = {
    "current": {"temperature_2m": 6.2, "weather_code": 51, "wind_speed_10m": 2.9},
    "daily": {
        "time": [f"2026-12-{day}" for day in range(16, 23)],
        "weather_code": [55, 53, 3, 71, 73, 2, 0],
        "temperature_2m_max": [7.2, 6.7, 4.1, 0.4, -1.6, -0.2, 1.0],
        "temperature_2m_min": [1.9, 2.3, 0.6, -2.8, -5.4, -6.1, -4.0],
        "precipitation_sum": [4.2, 2.2, 0.8, 3.1, 6.0, 0.0, 0.0],
        "wind_speed_10m_max": [5.1, 6.8, 4.0, 3.2, 7.4, 2.0, 1.5],
    },
}
_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Daily Planet</title>
<item><title><![CDATA[Bridge over the sound reopens after storm]]></title>
<link>https://planet.example/bridge</link>
<description>&lt;p&gt;Traffic is moving again after two days.&lt;/p&gt;</description></item>
<item><title>Central bank holds its rate</title>
<link>https://planet.example/rate</link>
<description>The rate stays at two percent.</description></item>
<item><title>Record snowfall in the north</title>
<link>https://planet.example/snow</link><description>A metre fell overnight.</description></item>
</channel></rss>"""
_ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title type="text">The Bugle</title>
<entry><title type="text">New train line approved</title>
<link rel="enclosure" href="https://bugle.example/train.mp3" />
<link rel="alternate" href="https://bugle.example/train" />
<summary type="html">&lt;ul&gt;&lt;li&gt;Work starts next year.&lt;/li&gt;&lt;/ul&gt;</summary>
</entry>
<entry><title type="text">Museum shows lost painting</title>
<link href="https://bugle.example/painting" />
<summary type="html">Found in an attic.</summary></entry>
</feed>"""
_ARTICLE = """<html><head><title>Daily Planet</title>
<script>var p = "<p>not this</p>";</script></head>
<body><nav><p>Home News Sport Weather and a long menu that is not the article</p></nav>
<article><h1>Central bank holds its rate</h1><p>By A. Reporter</p>
<p>The central bank left its policy rate unchanged at two percent on Wednesday, as most
analysts had expected, and said inflation was close to its target.</p>
<figure><figcaption><p>The bank's headquarters, photographed last spring for this paper.</p>
</figcaption></figure>
<p>The governor said a cut early next year was possible if prices kept rising more slowly, but
that the board wanted to see the winter's figures before deciding anything.
<p>Markets moved little on the news, and the currency ended the day where it began.</p>
</article>
<footer><p>Copyright Daily Planet. All rights reserved, and other small print.</p></footer>
</body></html>"""
_TRAIN = """<html><body><article><h1>New train line approved</h1>
<p>The government has approved a new railway between the capital and the coast, which is to cut
the journey from three hours to under two when it opens.</p>
<p>Building starts next year and is expected to take eight years, at a cost the transport
ministry puts at forty billion.</p></article></body></html>"""
_WIKIPEDIA = {
    "title": "Ada Lovelace",
    "intro": "Ada Lovelace was an English mathematician and writer, chiefly known for her work on "
             "Charles Babbage's proposed mechanical general-purpose computer, the analytical "
             "engine. She is often considered the first computer programmer.",
    "rest": " She was the only legitimate child of the poet Lord Byron. Her notes on the engine "
            "include what is recognised as the first algorithm intended for a machine.",
}


async def fake_fetch(url: str, params: dict | None = None) -> bytes:
    """Stands in for the internet: the same answers every time, and none for the unknown."""
    import json

    params = params or {}
    if "geocoding-api.open-meteo.com" in url:
        known = params["name"].lower() == "paris"
        place = {"name": "Paris", "country": "France", "latitude": 48.85, "longitude": 2.35}
        return json.dumps({"results": [place]} if known else {}).encode()
    if "api.open-meteo.com" in url:
        return json.dumps(_FORECAST).encode()
    if "wikipedia.org" in url:
        if "titles" in params:
            text = _WIKIPEDIA["intro"] + _WIKIPEDIA["rest"]
            pages = {"974": {"title": params["titles"], "extract": text}}
        elif "lovelace" in params["gsrsearch"].lower():
            # Out of order, as the real answer is: `index` is the ranking.
            crater = "Lovelace is a lunar impact crater near the Moon's north pole."
            pages = {"12": {"title": "Lovelace (crater)", "index": 2, "extract": crater},
                     "974": {"title": _WIKIPEDIA["title"], "index": 1,
                             "extract": _WIKIPEDIA["intro"]}}
        else:
            return json.dumps({"batchcomplete": ""}).encode()
        return json.dumps({"query": {"pages": pages}}).encode()
    pages = {FAKE_FEEDS["Daily Planet"]: _RSS, FAKE_FEEDS["The Bugle"]: _ATOM,
             "https://planet.example/rate": _ARTICLE,
             "https://bugle.example/train": _TRAIN}
    if url not in pages:
        raise ConnectionError(f"no answer from {url}")
    return pages[url].encode()


def _recorded(tool, log: list, made=None):
    """The tool, with each call of it that it carried out noted in `log`. Not one that it
    refused: noted before it ran, a timer refused was counted by `hobo-eval` as set.
    `made`, called before the call, gives what tells what came of it once it is done,
    noted beside its arguments."""
    from dataclasses import replace

    async def handler(**arguments) -> str:
        came_of = made() if made else None
        result = await tool.handler(**arguments)
        log.append(("info", tool.name, {**arguments, **(came_of() if came_of else {})}))
        return result

    return replace(tool, handler=handler)


def fake_info(log: list) -> tuple:
    """The information tools over the pretend internet, each call recorded in `log`; and
    what serves them, for the address of what was read (`read_last`)."""
    from .config import WeatherConfig
    from .tools.info import Info

    # The time of day now, on the pretend forecast's first day: "tomorrow" is its second,
    # or in the small hours its first.
    first = datetime.fromisoformat(_FORECAST["daily"]["time"][0])
    info = Info(WeatherConfig(59.33, 18.07), FAKE_FEEDS, fetch=fake_fetch,
                now=lambda: datetime.combine(first.date(), datetime.now().time()))
    return info, [_recorded(tool, log) for tool in info.tools()]


def fake_vision(log: list) -> tuple:
    """The tool that looks, with a camera and a model that always see the same, and a
    picture sent from the phone a moment ago that never grows old; and what keeps its
    pictures, for the phone (`taken`)."""
    from .config import VisionConfig
    from .vision import Vision

    async def see(bindle: str) -> bytes:
        return b"\xff\xd8 a picture"

    async def describe(picture: bytes, question: str) -> str:
        return "A person in a red jacket is standing at the door, holding a parcel."

    vision = Vision(VisionConfig("pretend"), None, describe=describe)
    vision.see = see
    vision.now = lambda: 0.0
    vision.keep_sent(b"\xff\xd8 a picture sent")
    return vision, [_recorded(tool, log) for tool in vision.tools()]


# The bindles of the pretend home, by name, with their rooms.
FAKE_BINDLES = {"kitchen-pi": "Kitchen", "bedroom-pi": "Bedroom", "living-room-pi": "Living Room"}


def fake_intercom(log: list) -> list:
    """The tool that says things in other rooms, on bindles that are always there. What
    is to be said is noted in `log` with the room, at once: the real one waits its turn."""
    from .intercom import Intercom

    intercom = Intercom()
    intercom.bindles = lambda: dict(FAKE_BINDLES)
    intercom.tell = lambda bindle, text: log.append(("announce", FAKE_BINDLES[bindle], text))
    return intercom.tools()


def fake_timers(log: list) -> tuple:
    """Timers that are kept nowhere, and their tools, each call recorded in `log`. They
    do run out, and are said, when it is Hobo that runs the pretend home."""
    from .timers import Timers

    timers = Timers()

    def made():
        # What was set, as well as how the model asked for it: an alarm it passed on as a
        # command was no alarm, and "weekdays" is also "monday, tuesday, ...". Only one
        # this call set: a call that set none ("and" alone, done now) was given the one
        # set before it, and counted as that.
        before = list(timers.timers)

        def came_of() -> dict:
            new = [t for t in timers.timers if not any(t is b for b in before)]
            if not new:
                return {}
            return {"kind": new[-1].kind, "days": new[-1].days, "name": new[-1].name,
                    "command": new[-1].command}

        return came_of

    return timers, [_recorded(tool, log, made if tool.name == "set_timer" else None)
                    for tool in timers.tools()]


class FakeICloud:
    """A pretend iCloud's calendars, with events dated from `now`: what `Calendars` asks of
    `ICloud`, blocking as it does. Added events are noted in `log`, as `add_event`."""

    def __init__(self, log: list | None = None, now: datetime | None = None) -> None:
        from .tools.calendars import Event

        self.log = log if log is not None else []
        self.uids: set[str] = set()  # of the events added
        now = now or datetime.now()
        today = datetime.combine(now.date(), datetime.min.time())

        def at(days: int, hour: float, minutes: int = 60) -> tuple[datetime, datetime]:
            start = today + timedelta(days=days, hours=hour)
            return start, start + timedelta(minutes=minutes)

        # One going on now, whenever the pretend home is started: for the dashboard.
        started = now.replace(minute=0, second=0, microsecond=0)
        thursday = (3 - today.weekday()) % 7
        self.held: dict[str, list] = {
            "Home": [
                Event("Dentist", *at(0, 9), "Home", place="Main Street 12",
                      notes="Bring the insurance card."),
                Event("Video call with Sam", started, started + timedelta(hours=1), "Home"),
                Event("Lunch with Anna", *at(1, 12), "Home", place="Café Lilla"),
                Event("Dinner at Bob's", *at(3, 19, 180), "Home", attendees=["Bob"]),
            ],
            "Family": [
                Event("Anna's birthday", today + timedelta(days=2), today + timedelta(days=3),
                      "Family", all_day=True),
            ],
            "Work": [Event("Football practice", *at(thursday + 7 * week, 18.5), "Work")
                     for week in range(13)],
        }

    def calendars(self) -> list:
        from .tools.calendars import Calendar

        return [Calendar(name, f"https://caldav.example/{name.lower()}/") for name in self.held]

    def read(self, calendar, start: datetime, end: datetime) -> list:
        return [e for e in self.held[calendar.name] if e.during(start, end)]

    def add(self, calendar, event, uid: str = "") -> bool:
        if uid and uid in self.uids:
            return False  # as iCloud: there is one of that uid
        self.uids.add(uid)
        self.held[calendar.name].append(event)
        # The title in small letters: the model writes "Lunch with Anna" or "lunch with Anna".
        self.log.append(("add_event", calendar.name, {
            "title": event.title.lower(), "day": event.start.date(), "all_day": event.all_day,
            "at": "" if event.all_day else f"{event.start:%H:%M}",
            "minutes": round((event.end - event.start).total_seconds() / 60)}))


def fake_calendars(log: list, now: datetime | None = None) -> tuple:
    """The calendar over a pretend iCloud, and its tools, each question noted in `log` with
    the day it was settled to be (`on`; None for one found by its title). Its copy of the
    coming week is read by `Calendars.run`, which Hobo runs: until then each question reads
    the pretend iCloud."""
    from dataclasses import replace

    from .day_words import day_said
    from .timer_words import tidy
    from .tools.base import utterance
    from .tools.calendars import Calendars

    calendar = Calendars(FakeICloud(log, now), now=lambda: now or datetime.now())

    def asked(tool):
        async def handler(**arguments) -> str:
            result = await tool.handler(**arguments)
            on = None if tidy(arguments.get("find")) else day_said(
                tidy(arguments.get("day") or ""), calendar.now(), utterance.get())[0]
            log.append(("info", tool.name, {**arguments, "on": on}))
            return result

        return replace(tool, handler=handler)

    return calendar, [asked(t) if t.name == "calendar_events" else t for t in calendar.tools()]


FAKE_PHONE = 4242424242  # the user's Telegram id, as the pretend home has it


def fake_phone(log: list, link=str) -> tuple:
    """The tool that sends to the user's phone, noting in `log` what it sent, a picture as
    "[picture]" before the text; and the phone, for the pictures to be given to."""
    from .tools.phone import Phone

    async def send(text: str, to: int | str, picture: bytes = b"") -> None:
        log.append(("send_to_phone", to, f"[picture] {text}".strip() if picture else text))

    phone = Phone(FAKE_PHONE, send=send, link=link)
    return phone, phone.tools()
