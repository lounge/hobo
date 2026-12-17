"""Replies spoken through a Sonos room: the real server, fetched from as a speaker
would, and a stand-in for the speaker's command socket."""

import asyncio
import struct
from types import SimpleNamespace as NS

import aiohttp
import pytest
from hobo import clips
from hobo.clips import ClipServer, SonosVoice


class FakeSocket:
    """What a speaker is told. `fetch` makes it come for the clip, as a real one does."""

    def __init__(self, supported=True, accepts=True, fetch=True):
        self.supported, self.accepts, self.fetch = supported, accepts, fetch
        self.played, self.cancelled, self.closed = [], [], False
        self.fetched: list[asyncio.Task] = []

    async def get_player_id(self):
        if not self.supported:
            raise RuntimeError("Device does not support AUDIO_CLIP")
        return "RINCON_1"

    async def play_clip(self, uri):
        self.played.append(uri)
        if not self.accepts:
            return [{"success": False}, {"errorCode": "ERROR_INVALID_PARAMETER"}]
        if self.fetch:
            self.fetched.append(asyncio.create_task(_fetch(uri)))
        return [{"success": True}, {"id": "clip-1"}]

    async def cancel_clip(self, clip_id):
        self.cancelled.append(clip_id)

    async def close(self):
        self.closed = True


async def _fetch(url):
    async with aiohttp.ClientSession() as http, http.get(url) as response:
        return response.status, await response.read()


@pytest.fixture
async def server():
    server = ClipServer("127.0.0.1", 0)  # any free port
    await server.start()
    yield server
    await server.close()


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(clips, "PLAYED_SPARE_SECONDS", 0.0)
    monkeypatch.setattr(clips, "FETCH_SECONDS", 0.2)


def _voices(server, sock, rooms=("Kitchen", "Living Room")):
    speakers = [NS(player_name=name, uid=name, ip_address="127.0.0.1") for name in rooms]
    return SonosVoice(speakers, 0, server=server, connect=lambda speaker: sock)


async def test_a_reply_is_served_while_it_is_still_being_written(server):
    clip = server.open(24000)
    fetching = asyncio.create_task(_fetch(clip.url))
    clip.write(b"one.")
    await asyncio.wait_for(_until(lambda: clip.plays_until is not None), 2)
    assert not fetching.done()  # the speaker has the first sentence and waits for more
    clip.write(b"two.")
    clip.end()
    status, body = await asyncio.wait_for(fetching, 2)
    assert status == 200 and body[44:] == b"one.two."
    riff, wave, rate = struct.unpack("<4s4x4s12xI", body[:28])
    assert (riff, wave, rate) == (b"RIFF", b"WAVE", 24000)
    assert clip.all_sent.is_set()


async def test_a_reply_cannot_be_fetched_once_it_is_over_or_by_a_guess(server):
    clip = server.open(24000)
    clip.write(b"secret")
    clip.close()
    assert (await _fetch(clip.url))[0] == 404
    assert (await _fetch(clip.url.rsplit("/", 1)[0] + "/guess.wav"))[0] == 404


async def test_a_speaker_that_fetches_the_start_twice_does_not_double_the_playing_time(server):
    clip = server.open(10)  # 20 bytes a second
    clip.write(b"x" * 20)
    clip.end()
    await _fetch(clip.url)
    first = clip.plays_until
    await _fetch(clip.url)
    assert clip.plays_until == first


async def test_a_room_speaks_a_reply_and_says_when_it_is_over(server, quick):
    sock = FakeSocket()
    voice = await _voices(server, sock).room("the kitchen")
    assert voice.name == "Kitchen"

    saying = await voice.begin(24000)
    saying.write(b"Done.")
    await asyncio.wait_for(saying.finish(), 2)
    assert await sock.fetched[0] == (200, clips._wav_header(24000) + b"Done.")
    assert (await _fetch(sock.played[0]))[0] == 404  # gone, now that it is over
    assert sock.cancelled == []


async def test_finishing_waits_for_the_reply_to_have_played(server, monkeypatch):
    monkeypatch.setattr(clips, "PLAYED_SPARE_SECONDS", 0.0)
    voice = await _voices(server, FakeSocket()).room("Kitchen")
    saying = await voice.begin(10)
    saying.write(b"x" * 6)  # 0.3 s of it
    finishing = asyncio.create_task(saying.finish())
    await asyncio.sleep(0.15)
    assert not finishing.done()
    await asyncio.wait_for(finishing, 2)


async def test_a_reply_that_is_cut_stops_being_served_and_the_speaker_is_told(server, quick):
    sock = FakeSocket()
    voice = await _voices(server, sock).room("Kitchen")
    saying = await voice.begin(24000)
    saying.write(b"A long story")
    saying.cut()  # returns at once
    assert (await _fetch(sock.played[0]))[0] == 404
    await asyncio.wait_for(_until(lambda: sock.cancelled == ["clip-1"]), 2)
    await asyncio.wait_for(sock.fetched[0], 2)  # the fetch under way ends too


async def test_a_speaker_that_never_fetches_is_given_up_on(server, quick, caplog):
    sock = FakeSocket(fetch=False)
    voice = await _voices(server, sock).room("Kitchen")
    saying = await voice.begin(24000)
    saying.write(b"Done.")
    await asyncio.wait_for(saying.finish(), 2)
    assert "did not fetch the reply" in caplog.text
    await asyncio.wait_for(_until(lambda: sock.cancelled == ["clip-1"]), 2)


async def test_a_clip_the_speaker_refuses_is_an_error_and_leaves_nothing_served(server):
    sock = FakeSocket(accepts=False)
    voice = await _voices(server, sock).room("Kitchen")
    with pytest.raises(RuntimeError, match="refused"):
        await voice.begin(24000)
    assert (await _fetch(sock.played[0]))[0] == 404


async def test_a_room_that_is_unknown_or_cannot_play_clips_has_no_voice(server, caplog):
    assert await _voices(server, FakeSocket()).room("Garage") is None
    assert "no Sonos room called 'Garage'" in caplog.text

    old = FakeSocket(supported=False)
    assert await _voices(server, old).room("Kitchen") is None
    assert "replies cannot be spoken in Kitchen" in caplog.text and old.closed


async def test_two_bindles_in_one_room_share_its_voice_and_closing_closes_it(server):
    sock = FakeSocket()
    voices = _voices(server, sock)
    assert await voices.room("Kitchen") is await voices.room("kitchen")
    await voices.close()
    assert sock.closed


async def _until(check):
    while not check():
        await asyncio.sleep(0.005)
