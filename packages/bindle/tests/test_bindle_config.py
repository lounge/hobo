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


@pytest.mark.parametrize("key, value, shown, is_to_be", [
    ("wake_threshold", '"high"', "'high'", "a number"),
    ("echo_cancel", "1", "1", "true or false"),
    ("hobo_url", "8765", "8765", "a string in quotes"),
    ("camera", "1.5", "1.5", "a whole number or a string in quotes or true or false"),
    ("chime", "0", "0", "true or false or a string in quotes"),
])
def test_a_value_of_the_wrong_type_is_refused(tmp_path, monkeypatch, key, value, shown,
                                              is_to_be):
    # As Hobo refuses one: taken, "high" failed only once the wake word was listened for.
    _files(tmp_path, monkeypatch, config=f"[bindle]\n{key} = {value}\n")
    with pytest.raises(SystemExit) as refused:
        load_config()
    assert str(refused.value) == (f"[bindle] {key} in {tmp_path / 'config.toml'} is {shown}, "
                                  f"and is to be {is_to_be}.")


def test_a_value_in_secrets_toml_is_named_there(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, secrets="[bindle]\ntoken = 42\n")
    with pytest.raises(SystemExit, match=r"\[bindle\] token in .*secrets.toml is 42, and is "
                                         "to be a string in quotes"):
        load_config()


def test_a_value_of_any_type_a_setting_takes_is_taken(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch,
           config='[bindle]\nwake_threshold = 1\ncamera = 0\nchime = "ding.wav"\n'
                  'input_device = "USB Mic"\noutput_device = 2\n')
    cfg = load_config()
    assert (cfg.wake_threshold, cfg.camera, cfg.chime) == (1, 0, "ding.wav")
    assert (cfg.input_device, cfg.output_device) == ("USB Mic", 2)


def test_a_setting_the_bindle_has_not_is_refused_with_the_one_meant(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, config='[bindle]\nhobo_ur = "wss://hobo.local:8765"\n')
    with pytest.raises(SystemExit, match=r"\[bindle\] hobo_ur in .*config.toml is no setting "
                                         "of the bindle's: did you mean hobo_url\\?"):
        load_config()


@pytest.mark.parametrize("config, secrets, wrong", [
    ("bindle = 1\n", "", "config.toml"),
    ("", "bindle = 1\n", "secrets.toml"),
])
def test_a_bindle_that_is_no_section_is_refused(tmp_path, monkeypatch, config, secrets, wrong):
    _files(tmp_path, monkeypatch, config=config, secrets=secrets)
    with pytest.raises(SystemExit, match=rf"bindle in .*{wrong} is to be a section: \[bindle\]"):
        load_config()


def test_a_file_that_is_no_toml_is_refused(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, config='[bindle]\nid = "kitchen\n')
    with pytest.raises(SystemExit, match=r"config.toml is not TOML that can be read"):
        load_config()
