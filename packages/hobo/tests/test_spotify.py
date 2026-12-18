from types import SimpleNamespace

from hobo.tools.spotify import PAGE, Item, SpotifyLibrary

PLAYLIST = Item("playlist", "Everything", "spotify:playlist:everything")
ALBUM = Item("album", "Box Set", "spotify:album:box")


def _library(tracks: int, unplayable: frozenset[int] = frozenset()):
    """A library whose every album and playlist holds `tracks` tracks, and the requests made."""
    asked: list[tuple[int, int]] = []

    def call(method: str, args: list) -> dict:
        args = dict(args)
        index, count = args["index"], min(args["count"], PAGE)
        asked.append((index, count))
        page = [{"itemType": "track", "title": f"Track {n}", "id": f"spotify:track:{n}",
                 "trackMetadata": {"canPlay": n not in unplayable}}
                for n in range(index, min(index + count, tracks))]
        # As the service does: one result is not wrapped in a list.
        return {"getMetadataResult": {"total": tracks,
                                      "mediaMetadata": page[0] if len(page) == 1 else page}}

    service = SimpleNamespace(service_id="12", soap_client=SimpleNamespace(call=call))
    return SpotifyLibrary(service), asked


def test_music_can_start_on_a_long_playlist_before_all_of_it_is_read():
    library, asked = _library(900)
    parts = library.tracks(PLAYLIST, shuffle=True)
    first = next(parts)
    assert len(first) == 200 and len(asked) == 3  # its length, then two pages of it
    rest = next(parts)
    assert next(parts, None) is None
    assert sorted(first + rest) == sorted(f"spotify:track:{n}" for n in range(900))


def test_a_playlist_is_not_played_in_its_own_order():
    library, _ = _library(950)
    _, rest = library.tracks(PLAYLIST, shuffle=True)
    numbers = [int(t.rsplit(":", 1)[1]) for t in rest]
    # Not one page after another either: the rest is mixed as a whole.
    assert numbers != sorted(numbers)
    assert len({n // PAGE for n in numbers[:PAGE]}) > 1


def test_a_huge_playlist_is_queued_whole():
    library, asked = _library(5000)
    ids = [t for part in library.tracks(PLAYLIST, shuffle=True) for t in part]
    assert len(ids) == len(set(ids)) == 5000
    assert len(asked) == 1 + 50


def test_a_short_playlist_comes_whole_in_one_part():
    library, _ = _library(40)
    (only,) = library.tracks(PLAYLIST, shuffle=True)
    assert sorted(only) == sorted(f"spotify:track:{n}" for n in range(40))


def test_a_long_album_comes_in_its_own_order_a_page_at_a_time():
    library, asked = _library(130)
    parts = library.tracks(ALBUM, shuffle=False)
    assert next(parts) == [f"spotify:track:{n}" for n in range(100)]
    assert asked == [(0, PAGE)]  # the second page is not read until it is asked for
    assert list(parts) == [[f"spotify:track:{n}" for n in range(100, 130)]]


def test_tracks_that_cannot_be_played_are_left_out():
    library, _ = _library(130, unplayable=frozenset({0, 5, 129}))
    ids = [t for part in library.tracks(ALBUM, shuffle=False) for t in part]
    assert len(ids) == 127 and "spotify:track:5" not in ids
    library, _ = _library(3, unplayable=frozenset({0, 1, 2}))
    assert list(library.tracks(PLAYLIST, shuffle=True)) == []


def test_a_song_is_itself():
    library, asked = _library(0)
    song = Item("track", "Free Bird", "spotify:track:free")
    assert list(library.tracks(song, shuffle=True)) == [["spotify:track:free"]]
    assert asked == []
