"""Starting up: the config files and connecting to the home."""

import os
import stat
import tomllib

import pytest
from hobo.cli import spotify_setup_main
from hobo.config import Config, save_secret, write_private
from hobo.devices import connect_home
from hobo.memory import Memory
from hobo.tools.plejd import SITE_FILE
from hobo.tools.spotify import TOKENS_FILE


def test_a_saved_secret_can_be_read_back_whatever_it_contains(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    save_secret("hue", "app_key", 'a"b\\c')
    path = save_secret("server", "token", "åäö")
    assert tomllib.loads(path.read_text()) == {
        "hue": {"app_key": 'a"b\\c'}, "server": {"token": "åäö"}}


def test_saving_a_secret_keeps_whatever_else_secrets_toml_holds(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    path = tmp_path / "secrets.toml"
    path.write_text(
        'top = "level"\n'
        "[llm]\n"
        'extra_body = { reasoning_effort = "none", nested = { n = 1 } }\n'
        'stop = ["a", "b"]\n'
        "[weather]\n"
        "latitude = 59.33\n"
        "longitude = inf\n"
        "[news]\n"
        '"BBC News" = "a tab\\t, a DEL \\u007f"\n'
        "since = 2026-12-16\n"
        "[hue.extra]\n"
        "on = true\n"
    )
    before = tomllib.loads(path.read_text())
    save_secret("hue", "app_key", "abc")
    assert tomllib.loads(path.read_text()) == {
        **before, "hue": {"extra": {"on": True}, "app_key": "abc"}}


def test_a_secret_that_cannot_be_written_leaves_the_file_as_it_was(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    path = save_secret("hue", "app_key", "abc")
    with pytest.raises(ValueError, match="left as it was"):
        save_secret("server", "token", "\ud800")  # a lone surrogate: no file can hold it
    assert tomllib.loads(path.read_text()) == {"hue": {"app_key": "abc"}}


def test_a_private_file_is_replaced_whole_and_kept_private(tmp_path):
    path = tmp_path / "secrets.toml"
    path.write_text("old")
    path.chmod(0o644)
    write_private(path, "new")
    assert path.read_text() == "new" and stat.S_IMODE(path.stat().st_mode) == 0o600
    with pytest.raises(UnicodeEncodeError):  # fails half-way, as a full disk would
        write_private(path, "newer \ud800")
    assert path.read_text() == "new" and list(tmp_path.iterdir()) == [path]


def test_the_spotify_token_is_private_even_when_linking_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    path = tmp_path / TOKENS_FILE

    class Service:  # stands in for soco's, which saves the token with a plain open()
        def begin_authentication(self):
            return "https://example.com/link"

        def complete_authentication(self):
            with open(path, "w") as f:
                f.write('{"token": "secret"}')

        def search(self, *args, **kwargs):
            raise ConnectionError("search failed")

    monkeypatch.setattr("hobo.tools.sonos.discover", lambda: ["speaker"])
    monkeypatch.setattr("hobo.tools.spotify.spotify_service", lambda speaker: Service())
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    mask = os.umask(0o022)  # the usual one, under which a new file is readable by all
    try:
        with pytest.raises(SystemExit, match="Linking failed"):
            spotify_setup_main()
    finally:
        os.umask(mask)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


async def unreachable(links):
    raise OSError("network is down")


async def test_hobo_still_starts_when_sonos_cannot_be_reached(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))  # no Hue key, no Plejd site
    monkeypatch.setattr("hobo.devices.Sonos.connect", unreachable)
    home = await connect_home(Config())
    assert any(note.startswith("Sonos: could not connect (network is down)")
               for note in home.notes)


async def test_hobo_still_starts_when_the_plejd_site_cannot_be_read(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    (tmp_path / SITE_FILE).write_text('{"site": {"siteId": "x"')  # cut off half-way
    monkeypatch.setattr("hobo.devices.Sonos.connect", unreachable)
    home = await connect_home(Config())
    assert any(note.startswith("Plejd: the saved site cannot be read") for note in home.notes)


async def test_a_damaged_memory_file_is_kept_aside_and_hobo_carries_on(tmp_path, caplog):
    path = tmp_path / "memory.json"
    path.write_text('["The spare key is in the bl')  # cut off half-way
    memory = Memory(path)
    assert memory.notes == [] and "cannot be read" in caplog.text
    aside = [p for p in tmp_path.iterdir() if p.name.startswith("memory.json.damaged-")]
    assert len(aside) == 1 and aside[0].read_text() == '["The spare key is in the bl'
    await memory.remember("Bin day is Tuesday.")
    assert Memory(path).notes == ["Bin day is Tuesday."]


async def test_notes_from_hobo_cli_and_from_hobo_are_both_kept(tmp_path):
    path = tmp_path / "memory.json"
    hobo, cli = Memory(path), Memory(path)  # two programs, each with its own copy
    await cli.remember("The spare key is in the blue bowl.")
    await hobo.remember("Bin day is Tuesday.")
    assert Memory(path).notes == ["The spare key is in the blue bowl.", "Bin day is Tuesday."]
    await cli.forget("spare key")
    await hobo.remember("The cat is called Bob.")
    # And what one forgot, the other does not bring back.
    assert Memory(path).notes == ["Bin day is Tuesday.", "The cat is called Bob."]


def test_a_bindle_on_another_machine_is_given_a_token_of_its_own(tmp_path, monkeypatch,
                                                                 capsys):
    from hobo.cli import bindle_token_main

    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    bindle_token_main(["hall"])
    token = capsys.readouterr().out.strip()
    bindle_token_main(["hall"])
    assert capsys.readouterr().out.strip() == token  # the same each time it is asked
    assert f'hall = "{token}"' in (tmp_path / "secrets.toml").read_text()
    bindle_token_main(["hall", "--new"])
    assert capsys.readouterr().out.strip() != token
