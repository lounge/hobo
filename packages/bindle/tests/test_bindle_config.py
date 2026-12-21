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
    _files(tmp_path, monkeypatch, config='[server]\nport = 9000\n',
           secrets='[server]\ntoken = "new"\n')
    assert load_config().token == load_hobo_config().server.token == "new"


@pytest.mark.parametrize("section", ["bindle", "server"])
def test_a_token_in_the_file_in_git_is_refused(tmp_path, monkeypatch, section):
    # As Hobo refuses its own there: config.toml is in git.
    _files(tmp_path, monkeypatch, config=f'[{section}]\ntoken = "x"\n')
    with pytest.raises(SystemExit, match=rf"\[{section}\] token in .*config.toml is a secret"):
        load_config()


def test_a_token_of_its_own_comes_first(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch,
           secrets='[bindle]\ntoken = "its own"\n[server]\ntoken = "Hobo\'s"\n')
    assert load_config().token == "its own"


def test_a_token_hobo_gave_the_bindle_comes_before_hobos_own(tmp_path, monkeypatch):
    # On Hobo's machine, for a bindle `hobo-bindle-token` has given one: Hobo would not
    # take its own from it.
    _files(tmp_path, monkeypatch, config='[bindle]\nid = "kitchen"\n',
           secrets='[server]\ntoken = "Hobo\'s"\n[bindles]\nkitchen = "the kitchen\'s"\n')
    assert load_config().token == "the kitchen's"
    _files(tmp_path, monkeypatch, config='[bindle]\nid = "hall"\n',
           secrets='[server]\ntoken = "Hobo\'s"\n[bindles]\nkitchen = "the kitchen\'s"\n')
    assert load_config().token == "Hobo's"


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


def test_a_bindle_can_say_which_room_it_is_in(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, config='[bindle]\nroom = "Kitchen"\n')
    assert load_config().room == "Kitchen"


def test_hobos_certificate_is_found_beside_its_files(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch)
    assert load_config().ca == ""
    (tmp_path / "hobo-ca.pem").write_text("a certificate")
    assert load_config().ca == str(tmp_path / "hobo-ca.pem")
    _files(tmp_path, monkeypatch, config='[bindle]\nca = "/elsewhere/hobo-ca.pem"\n')
    assert load_config().ca == "/elsewhere/hobo-ca.pem"
