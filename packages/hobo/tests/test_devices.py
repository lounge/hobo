"""The home as its systems come and go while Hobo runs: what the model is offered follows.
Hue's own coming and going is in test_hue.py, with the stand-in for its bridge."""

import asyncio
from types import SimpleNamespace as NS

from hobo import server
from hobo.config import Config
from hobo.devices import connect_home
from hobo.fakes import FakeDiscovery, FakeSpeaker
from hobo.pipeline import Session
from hobo_rig import ModelServer, until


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


class Warmed(ModelServer):
    """Keeps each warm-up it is sent, the request that does not stream."""

    def __init__(self):
        super().__init__()
        self.warmed = []

    async def _create(self, **request):
        if not request.get("stream"):
            self.warmed.append(request)
        return await super()._create(**request)


async def test_a_bindle_s_prompt_is_read_anew_once_the_home_has_changed(tmp_path, monkeypatch):
    # Read again at its next command, which waited for it.
    network = _no_hue_nor_plejd(tmp_path, monkeypatch)
    monkeypatch.setattr("hobo.stt.WhisperSTT", lambda cfg: NS())
    monkeypatch.setattr("hobo.tts.KokoroTTS", lambda cfg: NS())
    network.answering = [FakeSpeaker("Kitchen", [])]
    engine, home = await server.build_engine(Config())
    try:
        engine.sessions["kitchen"] = Session(engine, lambda message: asyncio.sleep(0), "kitchen")
        model = engine.assistant_for("kitchen").client = Warmed()
        network.answering.append(FakeSpeaker("Attic", []))
        assert home.music and await home.music.look_again()
        await until(lambda: model.warmed)
        [warmed] = model.warmed
        assert "Sonos rooms: Attic, Kitchen" in warmed["messages"][0]["content"].splitlines()
    finally:
        await home.close()


async def test_the_phone_is_sent_to_through_telegram_once_it_is_set_up(tmp_path, monkeypatch):
    from hobo.config import TelegramConfig

    _no_hue_nor_plejd(tmp_path, monkeypatch)
    home = await connect_home(Config())
    try:
        assert home.phone is None and home.telegram is None
        assert not any(t.name == "send_to_phone" for t in home.tools)
        assert any(n.startswith("Telegram: run `uv run hobo-telegram-setup`") for n in home.notes)
    finally:
        await home.close()
    home = await connect_home(Config(telegram=TelegramConfig(token="123:abc", user=4242)))
    try:
        assert home.telegram and home.phone and home.phone.address == 4242
        assert home.phone.send == home.telegram.send  # on any machine, not the Mac alone
        assert any(t.name == "send_to_phone" for t in home.tools)
        assert not any(n.startswith("Telegram:") for n in home.notes)
    finally:
        await home.close()  # the bot's connections with the rest


async def test_the_calendar_is_kept_as_the_other_systems_are(tmp_path, monkeypatch):
    # By one of the home's jobs, as Hue and Sonos are, which Hobo runs and starts again if
    # it fails: Hobo ran it apart from them, and so did the pretend home.
    from hobo.config import ICloudConfig
    from hobo.devices import fake_home
    from hobo.fakes import FakeICloud

    _no_hue_nor_plejd(tmp_path, monkeypatch)
    monkeypatch.setattr("hobo.devices.ICloud", lambda user, password: FakeICloud())
    home = await connect_home(Config(icloud=ICloudConfig(user="me@icloud.com", password="pw")))
    try:
        assert home.calendar and dict(home.jobs)["reading the calendar"] == home.calendar.run
    finally:
        await home.close()
    pretend, _ = fake_home()
    assert pretend.calendar and dict(pretend.jobs)["reading the calendar"] == pretend.calendar.run
