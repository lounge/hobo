"""The bindle's settings, read from config.toml and secrets.toml."""

import pytest
from bindle.config import BindleConfig, load_config
from hobo.config import load_config as load_hobo_config


def _files(tmp_path, monkeypatch, config="", secrets=None):
    (tmp_path / "config.toml").write_text(config)
    if secrets is not None:
        (tmp_path / "secrets.toml").write_text(secrets)
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))


def test_the_token_is_taken_as_hobo_takes_it(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, config='[server]\ntoken = "old"\n',
           secrets='[server]\ntoken = "new"\n')
    assert load_config().token == load_hobo_config().server.token == "new"


def test_a_token_of_its_own_comes_first(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, config='[bindle]\ntoken = "its own"\n',
           secrets='[server]\ntoken = "Hobo\'s"\n')
    assert load_config().token == "its own"


def test_secrets_toml_overrides_config_toml(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch,
           config='[bindle]\nid = "kitchen"\nhobo_url = "ws://127.0.0.1:8765"\n',
           secrets='[bindle]\nhobo_url = "ws://192.168.0.20:8765"\n')
    cfg = load_config()
    assert (cfg.id, cfg.hobo_url) == ("kitchen", "ws://192.168.0.20:8765")


def test_without_files_the_defaults_apply(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path / "nowhere"))
    assert load_config() == BindleConfig()


def test_a_bindle_without_an_id_goes_by_its_machines_name(monkeypatch):
    # Two bindles of one name are one to Hobo: a fixed default made every one "mac".
    monkeypatch.setattr("socket.gethostname", lambda: "kitchen-pi.local")
    assert BindleConfig().id == "kitchen-pi"


def test_the_room_and_whether_it_speaks_the_replies_are_two_settings(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, config='[bindle]\nroom = "Kitchen"\n')
    cfg = load_config()
    assert (cfg.room, cfg.speak_in_room) == ("Kitchen", False)
    # The one setting they were, in a file from before: said, not passed over.
    _files(tmp_path, monkeypatch, config='[bindle]\nsonos_room = "Kitchen"\n')
    with pytest.raises(SystemExit, match='room = "Kitchen" and speak_in_room = true'):
        load_config()
