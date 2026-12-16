"""Starting up: the config files and connecting to the home."""

import tomllib

from brain.config import Config, save_secret
from brain.devices import connect_home


def test_a_saved_secret_can_be_read_back_whatever_it_contains(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    save_secret("hue", "app_key", 'a"b\\c')
    path = save_secret("server", "token", "åäö")
    assert tomllib.loads(path.read_text()) == {
        "hue": {"app_key": 'a"b\\c'}, "server": {"token": "åäö"}}


async def test_the_brain_still_starts_when_sonos_cannot_be_reached(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))  # no Hue key, no Plejd site

    async def unreachable(links):
        raise OSError("network is down")

    monkeypatch.setattr("brain.devices.Sonos.connect", unreachable)
    home = await connect_home(Config())
    assert any(note.startswith("Sonos: could not connect (network is down)")
               for note in home.notes)
