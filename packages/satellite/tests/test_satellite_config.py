"""The satellite's settings, read from config.toml and secrets.toml."""

from brain.config import load_config as load_brain_config
from satellite.config import SatelliteConfig, load_config


def _files(tmp_path, monkeypatch, config="", secrets=None):
    (tmp_path / "config.toml").write_text(config)
    if secrets is not None:
        (tmp_path / "secrets.toml").write_text(secrets)
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))


def test_the_token_is_taken_as_the_brain_takes_it(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, config='[server]\ntoken = "old"\n',
           secrets='[server]\ntoken = "new"\n')
    assert load_config().token == load_brain_config().server.token == "new"


def test_a_token_of_its_own_comes_first(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, config='[satellite]\ntoken = "its own"\n',
           secrets='[server]\ntoken = "the brain\'s"\n')
    assert load_config().token == "its own"


def test_secrets_toml_overrides_config_toml(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch,
           config='[satellite]\nid = "kitchen"\nbrain_url = "ws://127.0.0.1:8765"\n',
           secrets='[satellite]\nbrain_url = "ws://192.168.0.20:8765"\n')
    cfg = load_config()
    assert (cfg.id, cfg.brain_url) == ("kitchen", "ws://192.168.0.20:8765")


def test_without_files_the_defaults_apply(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path / "nowhere"))
    assert load_config() == SatelliteConfig()
