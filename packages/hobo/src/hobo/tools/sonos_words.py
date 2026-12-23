"""What was said, read for music: whether every room is meant, the room the user said and
not only the model, a genre, and the words that tell a request for something in particular.
Not left to the model: it got each of these wrong time after time (see `Sonos`)."""

from __future__ import annotations

import re

from ..words import squash
from .base import significant, utterance
from .spotify import Item

# "Play music" names nothing in particular, even if a playlist happens to be
# called "musik". Only these words make it a request for a specific saved item.
GENERIC_NAMES = {"music", "musik", "something", "anything", "song", "songs", "tunes"}
SPECIFIC_WORDS = re.compile(
    r"\b(play ?lists?|stations?|albums?|artists?|bands?|radio|favou?rites?)\b", re.IGNORECASE
)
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


def room_said(room: str | None) -> bool:
    """Whether the user said the room, and not only the model."""
    return bool(room) and squash(significant(room) or room) in squash(utterance.get())


def said_of_the_lights(room: str | None) -> bool:
    """Whether the user said the room only in what they asked of the lights: "dim the
    living room to 20 percent and pause the music" says nothing of the living room's
    music."""
    if not room_said(room):
        return False
    name = squash(significant(room) or room)
    return not any(name in squash(part) for part in PARTS.split(utterance.get())
                   if not LIGHTS_SAID.search(part))


def everywhere(room: str | None) -> bool:
    """Whether the music is meant in every room. What was said counts too: the
    model tends to leave "all rooms" out of the call, or to pick one room for it.

    But only where it is said of the music. "Lights everywhere and jazz in the
    kitchen" played jazz in every room: a part about the lights is not looked in,
    and a room the model gives that the user said is the one meant.
    """
    if room and " ".join(room.lower().split()) in EVERYWHERE:
        return True
    if room_said(room):
        return False
    return any(EVERYWHERE_SAID.search(part) and not LIGHTS_SAID.search(part)
               for part in PARTS.split(utterance.get()))


def genre_asked(name: str) -> str | None:
    """The genre `name` asks for, if that is all it names: "some jazz music" is "jazz".

    The whole name must be one: "jailhouse rock" is a song and "kid rock" an artist.
    """
    words = [w for w in re.sub(r"[^a-z0-9åäö& ]", " ", name.lower()).split()
             if w not in GENRE_FILLERS]
    genre = " ".join(words)
    return genre if genre in GENRES else None


def pick_playlist(term: str, results: list[Item]) -> Item | None:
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
