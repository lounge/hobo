"""Hobo's settings, read from config.toml and secrets.toml, and what is said of one it
cannot go by."""

import logging
import typing
from dataclasses import fields, is_dataclass

import pytest
from hobo.config import Config, ConfigError, ServerConfig, bindle_rooms, load_config


def _files(tmp_path, monkeypatch, config="", secrets=""):
    (tmp_path / "config.toml").write_text(config)
    (tmp_path / "secrets.toml").write_text(secrets)
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))


def test_the_settings_are_read_secrets_over_settings(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, '[server]\nport = 9000\n[llm]\ntemperature = 1\nmodel = "old"\n',
           '[server]\ntoken = "a-token-for-the-tests"\n[bindles]\nkitchen = "its own"\n'
           '[llm]\nmodel = "new"\n')
    cfg = load_config()
    assert (cfg.server.port, cfg.server.token) == (9000, "a-token-for-the-tests")
    assert cfg.llm.model == "new"
    assert cfg.llm.temperature == 1  # a whole number is a number


def test_a_setting_spelt_wrong_is_said_with_the_one_meant(tmp_path, monkeypatch):
    # It was a TypeError from deep in Python, and a section spelt wrong was not read at all.
    _files(tmp_path, monkeypatch, '[server]\nport = 1\n', '[server]\ntokne = "y"\n')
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


@pytest.mark.parametrize("config, said", [
    ('music = "jazz"\n', r"music in .*config.toml is to be a section: \[music\]"),
    ('[news]\n"BBC News" = 5\n', r"\[news\] BBC News in .* is 5, and is to be a string"),
    ("[music]\njazz = { link = 1 }\n", r"\[music\] jazz in .* is to be a string in quotes"),
])
def test_a_name_with_no_link_is_said_as_hobo_starts(tmp_path, monkeypatch, config, said):
    # It was found out only when asked for, as a tool that failed; or as a traceback.
    _files(tmp_path, monkeypatch, config)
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
    with pytest.raises(ConfigError, match=r"config\.toml is not TOML"):
        load_config()


def test_a_secrets_file_broken_while_hobo_runs_keeps_the_tokens_and_stops_nothing(
        tmp_path, monkeypatch, caplog):
    # Each bindle's connection reads the bindles' tokens anew; a file half-edited must not
    # raise the SystemExit that stops Hobo as it starts. Nor forget them: a board's own
    # token was then taken for a wrong one, and the board stopped for good.
    from hobo.config import bindle_tokens
    _files(tmp_path, monkeypatch, secrets='[bindles]\nkitchen = "its own"\n')
    assert bindle_tokens() == {"kitchen": "its own"}
    (tmp_path / "secrets.toml").write_text('[bindles\nkitchen = "a new one"\n')
    with caplog.at_level(logging.WARNING):
        for _ in range(3):  # a bindle connecting after another
            assert bindle_tokens() == {"kitchen": "its own"}
    assert caplog.text.count("taken as they were last read") == 1  # said once
    (tmp_path / "secrets.toml").write_text('[bindles]\nkitchen = "a new one"\n')
    assert bindle_tokens() == {"kitchen": "a new one"}
    (tmp_path / "secrets.toml").write_text("bindles = 1\n")
    assert bindle_tokens() == {"kitchen": "a new one"}
    # Not UTF-8: a room saved in Latin-1, or a file cut off in the middle of a letter.
    (tmp_path / "secrets.toml").write_bytes(b'[bindles]\nkitchen = "K\xe4k"\n')
    assert bindle_tokens() == {"kitchen": "a new one"}
    assert bindle_rooms() == {}
    with pytest.raises(ConfigError, match=r"secrets\.toml is not TOML"):
        load_config()


def test_the_tokens_read_as_hobo_starts_are_kept_for_a_file_broken_before_any_bindle(
        tmp_path, monkeypatch):
    # Read as Hobo started, they were not kept: a secrets.toml broken before a bindle had
    # connected turned every board away, which is what the fallback is for.
    from hobo.config import bindle_tokens
    _files(tmp_path, monkeypatch, secrets='[bindles]\nkitchen = "its own"\n')
    load_config()
    (tmp_path / "secrets.toml").write_text('[bindles\nkitchen = "a new one"\n')
    assert bindle_tokens() == {"kitchen": "its own"}


@pytest.mark.parametrize("secrets, said", [
    ("[bindles]\nkitchen = 123\n", (r"\[bindles\] kitchen in .*secrets.toml is not in quotes: "
                                    r".*`hobo-bindle-token kitchen`")),
    ('[bindles]\nkitchen = ""\n', r"\[bindles\] kitchen in .*secrets.toml is empty"),
    ('[bindles]\nkitchen = " its own"\n', "begins or ends with a space"),
    ('[bindles.kitchen]\ntoken = "its own"\n', r"\[bindles\] kitchen .* is not in quotes"),
    ("bindles = 1\n", r"bindles in .*secrets.toml is to be a section: \[bindles\]"),
])
def test_a_bindles_token_that_is_none_is_said_as_hobo_starts(tmp_path, monkeypatch, secrets,
                                                             said):
    # Passed over, the bindle was let in by Hobo's token instead: a board, which has its
    # own, was turned away, and nothing said why.
    _files(tmp_path, monkeypatch, secrets=secrets)
    with pytest.raises(ConfigError, match=said) as refused:
        load_config()
    assert "its own" not in str(refused.value)  # a token all but right is not shown


def test_a_bindles_token_made_wrong_while_hobo_runs_is_said_and_the_last_kept(
        tmp_path, monkeypatch, caplog):
    # As for a file that cannot be read: the board that has the token is let in still.
    from hobo.config import bindle_tokens
    _files(tmp_path, monkeypatch, secrets='[bindles]\nkitchen = "its own"\n')
    assert bindle_tokens() == {"kitchen": "its own"}
    (tmp_path / "secrets.toml").write_text('[bindles]\nkitchen = "its own"\nhall = 42\n')
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            assert bindle_tokens() == {"kitchen": "its own"}
    assert caplog.text.count("[bindles] hall in") == 1
    assert "taken as they were last read" in caplog.text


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


def test_icloud_is_read_from_both_files(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, '[icloud]\ncalendars = ["Home", "Work"]\nadd_to = "Home"\n',
           '[icloud]\nuser = "me@example.com"\npassword = "abcd-efgh-ijkl-mnop"\n')
    icloud = load_config().icloud
    assert icloud.configured and icloud.calendars == ["Home", "Work"] and icloud.add_to == "Home"


def test_the_phone_messages_sent_to_is_passed_over_saying_what_took_its_place(
        tmp_path, monkeypatch, caplog):
    # In every secrets.toml that sent to the phone through Messages: refused as a setting
    # spelt wrong, Hobo would not start after the update.
    _files(tmp_path, monkeypatch, secrets='[icloud]\nuser = "me@example.com"\n'
                                          'password = "abcd"\nphone = "+46700000000"\n')
    with caplog.at_level(logging.WARNING):
        icloud = load_config().icloud
    assert icloud.configured
    assert "[icloud] phone" in caplog.text and "hobo-telegram-setup" in caplog.text


def test_telegram_is_its_bot_and_the_one_user(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, secrets='[telegram]\ntoken = "123:abc"\nuser = 4242\n')
    telegram = load_config().telegram
    assert telegram.configured and (telegram.token, telegram.user) == ("123:abc", 4242)
    _files(tmp_path, monkeypatch, secrets='[telegram]\ntoken = "123:abc"\nuser = "@me"\n')
    with pytest.raises(ConfigError, match=r"\[telegram\] user .* is to be a whole number"):
        load_config()


@pytest.mark.parametrize("line", ['calendars = "Home"', 'calendars = ["Home", 2]'])
def test_calendars_are_a_list_of_names(tmp_path, monkeypatch, line):
    # A list's type was not looked at: "Home" alone was read as its letters.
    _files(tmp_path, monkeypatch, f"[icloud]\n{line}\n")
    with pytest.raises(ConfigError, match=r"\[icloud\] calendars .* is to be a list of strings"):
        load_config()


# Each setting that is a key, a password or what leads to someone.
SECRETS = {"hue": {"app_key"}, "llm": {"api_key"}, "icloud": {"user", "password"},
           "telegram": {"token", "user"}, "server": {"token"}}


def test_the_secrets_are_marked_as_such():
    # Unmarked, a new one would be taken from config.toml, and so go into git.
    sections = {name: kind for name, kind in typing.get_type_hints(Config).items()
                if is_dataclass(kind)}
    marked = {name: {f.name for f in fields(kind) if f.metadata.get("secret")}
              for name, kind in sections.items()}
    assert {k: v for k, v in marked.items() if v} == SECRETS
    shown = repr(Config(server=ServerConfig(token="a-token-for-the-tests")))
    assert "a-token-for-the-tests" not in shown and "port=8765" in shown


@pytest.mark.parametrize("section,key", sorted(
    (section, key) for section, keys in SECRETS.items() for key in keys))
def test_a_secret_in_the_file_in_git_is_refused(tmp_path, monkeypatch, section, key):
    # Also when secrets.toml has its own, which is the one read: the other is still in git.
    _files(tmp_path, monkeypatch, f'[{section}]\n{key} = "x"\n', f'[{section}]\n{key} = "y"\n')
    with pytest.raises(ConfigError, match=rf"\[{section}\] {key} in .*config.toml is a secret, "
                                          rf"and config.toml is in git: move it to "
                                          rf"\[{section}\] in .*secrets.toml"):
        load_config()


def test_the_bindles_tokens_in_the_file_in_git_are_refused(tmp_path, monkeypatch):
    _files(tmp_path, monkeypatch, '[bindles]\nkitchen = "its own"\n')
    with pytest.raises(ConfigError, match=r"\[bindles\] in .*config.toml holds the bindles' "
                                          r"own tokens, which go in .*secrets.toml"):
        load_config()


def test_a_secrets_file_others_may_read_is_said_once(tmp_path, monkeypatch, caplog):
    _files(tmp_path, monkeypatch, secrets='[server]\ntoken = "a-token-for-the-tests"\n')
    (tmp_path / "secrets.toml").chmod(0o644)
    with caplog.at_level(logging.WARNING):
        load_config()
        load_config()
    assert caplog.text.count("may be read by others on this machine (mode 644)") == 1
    caplog.clear()
    other = tmp_path / "other"
    other.mkdir()
    _files(other, monkeypatch, secrets='[server]\ntoken = "a-token-for-the-tests"\n')
    (other / "secrets.toml").chmod(0o600)
    with caplog.at_level(logging.WARNING):
        load_config()
    assert "may be read by others" not in caplog.text
