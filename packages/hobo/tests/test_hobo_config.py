"""Hobo's settings, read from config.toml and secrets.toml, and what is said of one it
cannot go by."""

import logging

import pytest
from hobo.config import ConfigError, bindle_rooms, load_config


def _files(tmp_path, monkeypatch, config="", secrets=""):
    (tmp_path / "config.toml").write_text(config)
    (tmp_path / "secrets.toml").write_text(secrets)
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))


def test_the_settings_are_read_secrets_over_settings(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, '[server]\nport = 9000\ntoken = "old"\n[llm]\ntemperature = 1\n',
           '[server]\ntoken = "a-token-for-the-tests"\n[bindles]\nkitchen = "its own"\n')
    cfg = load_config()
    assert (cfg.server.port, cfg.server.token) == (9000, "a-token-for-the-tests")
    assert cfg.llm.temperature == 1  # a whole number is a number


def test_a_setting_spelt_wrong_is_said_with_the_one_meant(tmp_path, monkeypatch):
    # It was a TypeError from deep in Python, and a section spelt wrong was not read at all.
    _files(tmp_path, monkeypatch, '[server]\ntoken = "x"\n', '[server]\ntokne = "y"\n')
    with pytest.raises(ConfigError, match=r"\[server\] tokne in .*secrets.toml is no setting "
                                          r"of Hobo's: did you mean token\?"):
        load_config()


def test_a_section_spelt_wrong_is_said(tmp_path, monkeypatch, caplog):
    _files(tmp_path, monkeypatch, '[severs]\nport = 1\n[bindle]\nid = "kitchen"\n')
    with caplog.at_level(logging.WARNING):
        load_config()
    assert "[severs] in" in caplog.text and "did you mean [server]?" in caplog.text
    assert "[bindle]" not in caplog.text  # the bindle's own, on Hobo's machine


@pytest.mark.parametrize("line, said", [
    ('port = "8765"', r"\[server\] port .* is '8765', and is to be a whole number"),
    ("dashboard_host = 0", r"is 0, and is to be a string in quotes"),
])
def test_a_setting_of_the_wrong_kind_is_said_where_it_is(tmp_path, monkeypatch, line, said):
    _files(tmp_path, monkeypatch, f"[server]\n{line}\n")
    with pytest.raises(ConfigError, match=said):
        load_config()


@pytest.mark.parametrize("value", ["true", '"bell.wav"'])
def test_a_setting_of_one_kind_or_another_takes_either(tmp_path, monkeypatch, value):
    _files(tmp_path, monkeypatch, f"[timers]\nring = {value}\n")
    load_config()


@pytest.mark.parametrize("token", ["   ", " a-token-for-the-tests", "a-token-for-the-tests\n"])
def test_a_token_with_spaces_round_it_is_refused(tmp_path, monkeypatch, token):
    # A token of spaces let in anyone who sent spaces.
    _files(tmp_path, monkeypatch, secrets=f"[server]\ntoken = {token!r}\n".replace("'", '"'))
    with pytest.raises(ConfigError, match="begins or ends with a space"):
        load_config()


def test_a_file_that_is_no_toml_is_said(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, "[server\nport = 1\n")
    with pytest.raises(ConfigError, match="config.toml is not TOML"):
        load_config()


def test_a_secrets_file_broken_while_hobo_runs_lets_no_own_token_in_and_stops_nothing(
        tmp_path, monkeypatch):
    # Each bindle's connection reads the bindles' tokens anew; a file half-edited must not
    # raise the SystemExit that stops Hobo as it starts.
    from hobo.config import bindle_tokens
    _files(tmp_path, monkeypatch, secrets='[bindles]\nkitchen = "its own"\n')
    assert bindle_tokens() == {"kitchen": "its own"}
    (tmp_path / "secrets.toml").write_text('[bindles\nkitchen = "its own"\n')
    assert bindle_tokens() == {}


def test_the_rooms_of_bindles_are_read_anew_and_a_broken_file_stops_nothing(
        tmp_path, monkeypatch, caplog):
    # Read as each bindle connects, as the tokens are: a board carried to another room
    # is there once [rooms] says so, without Hobo being restarted.
    _files(tmp_path, monkeypatch, '[rooms]\nboard = " Kitchen "\n"the hall" = "Hall"\n')
    with caplog.at_level(logging.WARNING):
        load_config()
    assert "[rooms]" not in caplog.text  # a section Hobo reads
    assert bindle_rooms() == {"board": "Kitchen", "the hall": "Hall"}
    (tmp_path / "config.toml").write_text('[rooms\nboard = "Kitchen"\n')
    assert bindle_rooms() == {}  # each bindle's own, until the file can be read again


def test_a_room_that_is_no_name_is_said_as_hobo_starts(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, "[rooms]\nboard = 7\n")
    with pytest.raises(ConfigError, match=r"\[rooms\] in .*config.toml is to give bindles"):
        load_config()
