"""The home as its systems come and go while Hobo runs: what the model is offered follows.
Hue's own coming and going is in test_hue.py, with the stand-in for its bridge."""

import asyncio
from types import SimpleNamespace as NS

from hobo import server
from hobo.config import Config
from hobo.devices import connect_home
from hobo.fakes import FakeDiscovery, FakeSpeaker


def _no_hue_nor_plejd(tmp_path, monkeypatch) -> FakeDiscovery:
    """A config folder with nothing set up, and a pretend network to look for speakers on."""
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    network = FakeDiscovery()
    monkeypatch.setattr("hobo.tools.sonos.discover", network)
    return network


async def test_speakers_found_later_are_offered_to_the_model(tmp_path, monkeypatch):
    network = _no_hue_nor_plejd(tmp_path, monkeypatch)
    monkeypatch.setattr("hobo.devices.SONOS_AGAIN_S", 0.01)
    home = await connect_home(Config())  # every speaker is asleep
    told: list[str] = []
    home.changed = lambda: told.append(home.description)
    assert home.description == "" and not any(t.name.startswith("sonos") for t in home.tools)
    assert "Sonos: no speakers found." in home.notes
    log: list = []
    network.answering = [FakeSpeaker("Kitchen", log), FakeSpeaker("Bedroom", log)]
    looking = asyncio.create_task(dict(home.jobs)["looking for the Sonos speakers"]())
    try:
        async with asyncio.timeout(2):
            while not told:
                await asyncio.sleep(0.005)
    finally:
        looking.cancel()
    assert told == ["Sonos rooms: Bedroom, Kitchen"]
    # In front, where they would have been, the others after them.
    sonos = [t.name for t in home.music.tools()]
    assert [t.name for t in home.tools][:len(sonos)] == sonos
    assert len(home.tools) > len(sonos) and not any(n.startswith("Sonos:") for n in home.notes)
    # Looked for again and found as they were: the prompt is left as it is.
    await home.music.look_again()
    assert len(told) == 1
    # One more, plugged in and asked for by its room: found then, and offered.
    monkeypatch.setattr("hobo.tools.sonos.LOOK_ASKED_EVERY_S", 0.0)  # looked for just now
    network.answering.append(FakeSpeaker("Attic", log))
    assert await home.music.sonos_volume(room="attic", level=30) == "OK: Attic volume 30"
    assert told[-1] == "Sonos rooms: Attic, Bedroom, Kitchen"


async def test_what_the_home_has_now_reaches_each_conversation_hobo_holds(tmp_path,
                                                                         monkeypatch):
    network = _no_hue_nor_plejd(tmp_path, monkeypatch)
    monkeypatch.setattr("hobo.stt.WhisperSTT", lambda cfg: NS())
    monkeypatch.setattr("hobo.tts.KokoroTTS", lambda cfg: NS())
    log: list = []
    network.answering = [FakeSpeaker("Kitchen", log)]
    engine, home = await server.build_engine(Config())
    try:
        kitchen = engine.assistant_for("kitchen")
        assert "Sonos rooms: Kitchen" in kitchen.system.splitlines()
        network.answering.append(FakeSpeaker("Attic", log))
        assert await home.music.look_again()
        assert "Sonos rooms: Attic, Kitchen" in kitchen.system.splitlines()
        assert "Sonos rooms: Attic, Kitchen" in engine.new_assistant().system.splitlines()
        # Hobo's own tools are still there, after the home's.
        assert {"set_timer", "announce", "get_time"} <= kitchen.tools.keys()
        prompt = kitchen.system
        await home.music.look_again()
        assert kitchen.system == prompt  # nothing changed: the same prompt, to the letter
    finally:
        await home.close()
