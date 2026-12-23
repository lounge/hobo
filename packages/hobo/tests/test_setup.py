"""Starting up: the config files and connecting to the home."""

import os
import stat
import tomllib
from types import SimpleNamespace as NS

import pytest
from hobo import cli
from hobo.cli import icloud_setup, spotify_setup_main, telegram_setup
from hobo.config import Config, forget_secret, load_config, save_secret, write_private
from hobo.devices import connect_home
from hobo.memory import Memory
from hobo.telegram import BotRefused
from hobo.tools.calendars import Calendar, LoginRefused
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



@pytest.mark.parametrize("setup", ["hue", "plejd", "spotify"])
def test_a_setup_left_with_ctrl_c_ends_as_a_program_does(monkeypatch, capsys, setup):
    # Each waits for the person (the bridge's button, the account, the page approved), and
    # Ctrl-C there was a traceback.
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("hobo.cli.load_config", interrupted)
    monkeypatch.setattr("builtins.input", interrupted)
    monkeypatch.setattr("hobo.tools.sonos.discover", lambda: ["speaker"])
    monkeypatch.setattr("hobo.tools.spotify.spotify_service",
                        lambda speaker: NS(begin_authentication=lambda: "https://link"))
    with pytest.raises(SystemExit) as stopped:
        getattr(cli, f"{setup}_setup_main")()
    assert stopped.value.code == 130 and "Traceback" not in capsys.readouterr().err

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


class Typed:
    """Stands in for the person at a setup command's prompts: the answers in order."""

    def __init__(self, *answers: str):
        self.answers, self.asked = list(answers), []

    def __call__(self, prompt: str = "") -> str:
        self.asked.append(prompt)
        return self.answers.pop(0)


class Account:
    """Stands in for iCloud: one Apple ID, its app-specific password, three calendars."""

    def __init__(self, user, password):
        self.user, self.password = user, password

    def calendars(self):
        if (self.user, self.password) != ("me@icloud.com", "abcd-efgh-ijkl-mnop"):
            raise LoginRefused()
        return [Calendar(name, f"https://caldav.example/{name}/")
                for name in ("Home", "Work", "Family")]


def setup(typed, secret="abcd-efgh-ijkl-mnop"):
    return icloud_setup(ask=typed, ask_secret=lambda prompt: secret, connect=Account)


def test_icloud_setup_keeps_what_was_chosen(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    # The Apple ID; Home and Family read; added to Work.
    assert setup(Typed("me@icloud.com", "1 3", "2")) == 0
    assert tomllib.loads((tmp_path / "secrets.toml").read_text())["icloud"] == {
        "user": "me@icloud.com", "password": "abcd-efgh-ijkl-mnop",
        "calendars": ["Home", "Family"], "add_to": "Work"}
    assert load_config().icloud.configured
    assert stat.S_IMODE((tmp_path / "secrets.toml").stat().st_mode) == 0o600


def test_icloud_setup_run_again_keeps_each_answer_left_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    setup(Typed("me@icloud.com", "1 3", "2"))
    typed = Typed("", "", "")
    assert setup(typed, secret="") == 0
    assert tomllib.loads((tmp_path / "secrets.toml").read_text())["icloud"] == {
        "user": "me@icloud.com", "password": "abcd-efgh-ijkl-mnop",
        "calendars": ["Home", "Family"], "add_to": "Work"}
    assert typed.asked[0] == "Apple ID [me@icloud.com]: "
    assert "[1 3]" in typed.asked[1] and "[2]" in typed.asked[2]


def test_icloud_setup_with_every_calendar_reads_them_all(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    setup(Typed("me@icloud.com", "1 2", ""))
    # "all", or every one by number, is kept as none named: a calendar made later is read too.
    typed = Typed("", "7", "all", "9", "")
    assert setup(typed) == 0
    icloud = tomllib.loads((tmp_path / "secrets.toml").read_text())["icloud"]
    assert icloud["calendars"] == [] and icloud["add_to"] == "Home"
    assert typed.asked[2] == "Numbers from 1 to 3, or all: "
    assert typed.asked[4] == "A number from 1 to 3: "


def test_icloud_setup_stopped_half_way_keeps_all_that_was_saved_before(tmp_path, monkeypatch):
    # Each answer was saved as it was given: Ctrl-C at the calendars left another Apple ID
    # with the calendars of the one before.
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    setup(Typed("me@icloud.com", "1 3", "2"))
    before = (tmp_path / "secrets.toml").read_text()

    class Anyone(Account):
        def calendars(self):
            return [Calendar(name, f"https://caldav.example/{name}/") for name in ("Mine",)]

    def stopped(prompt=""):
        if prompt.startswith("Apple ID"):
            return "you@icloud.com"
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        icloud_setup(ask=stopped, ask_secret=lambda prompt: "another-password", connect=Anyone)
    assert (tmp_path / "secrets.toml").read_text() == before


def test_icloud_setup_keeps_nothing_that_icloud_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    assert setup(Typed("me@icloud.com"), secret="my-own-password") == 1
    assert "app-specific password" in capsys.readouterr().err
    assert not (tmp_path / "secrets.toml").exists()


def test_a_secret_forgotten_goes_and_its_section_with_the_last(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    save_secret("icloud", "user", "me@icloud.com")
    save_secret("icloud", "phone", "+46700000000")
    assert forget_secret("icloud", "phone")
    assert tomllib.loads((tmp_path / "secrets.toml").read_text()) == {
        "icloud": {"user": "me@icloud.com"}}
    assert not forget_secret("icloud", "phone")  # not there: nothing written
    assert forget_secret("icloud", "user")
    assert tomllib.loads((tmp_path / "secrets.toml").read_text()) == {}


TOKEN = "123456:ABC-hobos-own-bot"
ME = 4242
NOW = 1_800_000_000.0


class Bot:
    """Stands in for the Bot API at hobo-telegram-setup: one bot by `TOKEN`, and the
    messages that come to it, in turn for each getUpdates."""

    def __init__(self, token, coming=(), refusal=None):
        self.token, self.coming, self.refusal = token, list(coming), refusal
        self.sent, self.offsets, self.closed = [], [], False

    def __call__(self, token):  # as `connect`: the bot by that token
        self.token = token
        return self

    async def me(self):
        if self.token != TOKEN:
            raise BotRefused(401, "Unauthorized")
        return {"id": 1, "is_bot": True, "username": "hobos_bot"}

    async def updates(self, offset, wait=0):
        self.offsets.append(offset)
        if self.refusal:
            raise self.refusal
        return self.coming.pop(0) if self.coming else []

    async def send(self, text, to, picture=b""):
        self.sent.append((text, to))

    async def close(self):
        self.closed = True


def start(update_id, sender=ME, date=NOW, chat="private", **who):
    return {"update_id": update_id, "message": {
        "message_id": update_id, "date": date, "text": "/start",
        "from": {"id": sender, "is_bot": False, **who}, "chat": {"id": sender, "type": chat}}}


def telegram(typed, bot, token=TOKEN, clock=None):
    times = clock or iter(NOW + n for n in range(1000))
    return telegram_setup(ask=typed, ask_secret=lambda prompt: token, connect=bot,
                          now=lambda: next(times))


def test_telegram_setup_keeps_the_token_and_who_pressed_start(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    save_secret("icloud", "phone", "+46700000000")  # where Messages sent to before
    # In a group, from long before, and someone else said not to be: none of them is taken.
    bot = Bot(TOKEN, [[start(7, chat="group")], [start(8, date=NOW - 3600)],
                      [start(9, sender=999, first_name="Eve")],
                      [start(10, first_name="Fred", username="fred")]])
    typed = Typed("n", "y")
    assert telegram(typed, bot) == 0
    assert typed.asked == ["A message from Eve: is that you? [Y/n] ",
                           "A message from Fred (@fred): is that you? [Y/n] "]
    assert tomllib.loads((tmp_path / "secrets.toml").read_text()) == {
        "telegram": {"token": TOKEN, "user": ME}}
    assert bot.offsets == [0, 8, 9, 10, 11]  # the last one let go of, for Hobo
    assert [to for _, to in bot.sent] == [ME] and bot.closed
    cfg = load_config().telegram
    assert cfg.configured and cfg.user == ME


def test_telegram_setup_run_again_keeps_the_user(tmp_path, monkeypatch):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    save_secret("telegram", "token", TOKEN)
    save_secret("telegram", "user", ME)
    bot = Bot(TOKEN)
    typed = Typed("")
    assert telegram(typed, bot, token="") == 0
    assert typed.asked == [
        f"Answer and send to the same Telegram user as before ({ME})? [Y/n] "]
    assert bot.offsets == []  # nothing waited for
    assert load_config().telegram.user == ME


def test_telegram_setup_keeps_nothing_telegram_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    assert telegram(Typed(), Bot(TOKEN), token="not-the-token") == 1
    assert "copy it again from @BotFather" in capsys.readouterr().err
    assert not (tmp_path / "secrets.toml").exists()


def test_telegram_setup_with_nobody_pressing_start_keeps_nothing(tmp_path, monkeypatch,
                                                                 capsys):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    clock = iter([NOW, NOW, NOW + 60, NOW + 121])
    assert telegram(Typed(), Bot(TOKEN), clock=clock) == 1
    assert "press Start on the phone while it waits" in capsys.readouterr().err
    assert not (tmp_path / "secrets.toml").exists()


def test_telegram_setup_says_to_stop_hobo_that_reads_the_bot(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    bot = Bot(TOKEN, refusal=BotRefused(409, "Conflict: terminated by other getUpdates"))
    assert telegram(Typed(), bot) == 1
    assert "stop Hobo while this runs" in capsys.readouterr().err
