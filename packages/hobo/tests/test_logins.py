"""The browsers let into the dashboard (`Logins`), and `hobo-logins`, which lists them and
forgets them."""

import time

import pytest
from hobo import logins as logins_module
from hobo.cli import logins_main
from hobo.logins import Logins


def test_a_cookie_lets_in_with_the_token_it_was_given_for_alone(tmp_path):
    logins = Logins(tmp_path / "logins.json")
    cookie = logins.add("the-token", "10.0.0.7", "Safari")
    assert logins.lets_in(cookie, "the-token")
    assert not logins.lets_in(cookie, "another-token")
    assert not logins.lets_in(cookie[:-1], "the-token")
    assert not logins.lets_in("", "the-token") and not logins.lets_in(cookie, "")


def test_logins_older_than_a_cookie_lasts_are_forgotten(tmp_path, monkeypatch):
    logins = Logins(tmp_path / "logins.json")
    cookie = logins.add("the-token")
    later = time.time() + (logins_module.COOKIE_DAYS + 1) * 86400
    monkeypatch.setattr(logins_module.time, "time", lambda: later)
    assert not logins.lets_in(cookie, "the-token") and logins.listed() == []


def test_only_the_newest_are_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(logins_module, "MOST", 3)
    logins = Logins(tmp_path / "logins.json")
    cookies = [logins.add("the-token", f"10.0.0.{n}") for n in range(5)]
    assert [x.address for x in logins.listed()] == ["10.0.0.2", "10.0.0.3", "10.0.0.4"]
    assert not logins.lets_in(cookies[0], "the-token")
    assert logins.lets_in(cookies[4], "the-token")


def test_when_a_login_was_last_used_is_kept_to_a_day(tmp_path, monkeypatch):
    path = tmp_path / "logins.json"
    logins = Logins(path)
    cookie = logins.add("the-token")
    written = path.stat().st_mtime_ns
    assert logins.lets_in(cookie, "the-token") and path.stat().st_mtime_ns == written
    later = time.time() + logins_module.SEEN_EVERY_S + 60
    monkeypatch.setattr(logins_module.time, "time", lambda: later)
    assert logins.lets_in(cookie, "the-token")
    assert Logins(path).listed()[0].seen == pytest.approx(later)


def test_hobo_logins_lists_and_forgets_them(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    logins_main([])
    assert "No browser" in capsys.readouterr().out
    logins = Logins()
    phone = logins.add("the-token", "10.0.0.7", "Mozilla/5.0 (iPhone)")
    laptop = logins.add("the-token", "10.0.0.8", "Mozilla/5.0 (Macintosh)")
    logins_main([])
    listed = capsys.readouterr().out
    assert "  1  since" in listed and "from 10.0.0.7" in listed and "(iPhone)" in listed
    assert "  2  since" in listed and "from 10.0.0.8" in listed
    with pytest.raises(SystemExit, match="There is no login 3: there are 2"):
        logins_main(["--forget", "3"])
    logins_main(["--forget", "1"])
    assert capsys.readouterr().out == "Forgot 1.\n"
    assert not logins.lets_in(phone, "the-token") and logins.lets_in(laptop, "the-token")
    logins_main(["--forget-all"])
    assert not logins.lets_in(laptop, "the-token")
