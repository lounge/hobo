"""The settings both sides read, refused alike when they cannot be gone by."""

import pytest
from protocol.settings import check_setting, fits, kind, read_toml


def test_a_value_fits_the_type_it_is_declared_with():
    assert fits(1, float) and not fits(True, int) and not fits(True, float)
    assert fits("0", int | str | bool | None) and not fits(1.5, int | str)
    assert fits(["Home"], list[str]) and not fits(["Home", 1], list[str])
    assert kind(int | str | None) == "a whole number or a string in quotes"


def test_a_setting_spelt_wrong_or_of_another_kind_is_refused_saying_where():
    hints = {"port": int, "token": str}
    with pytest.raises(SystemExit, match="is no setting of Hobo's: did you mean port"):
        check_setting("prot", 1, hints, "[server] prot in config.toml", "Hobo's")
    with pytest.raises(SystemExit, match="'high', and is to be a whole number"):
        check_setting("port", "high", hints, "[server] port in config.toml", "Hobo's")


def test_a_file_that_is_no_toml_is_refused_as_asked(tmp_path):
    class Wrong(SystemExit):
        pass

    (tmp_path / "config.toml").write_bytes(b'[bindle]\nroom = "K\xe4k"\n')
    with pytest.raises(Wrong, match="is not TOML that can be read"):
        read_toml(tmp_path / "config.toml", Wrong)
    assert read_toml(tmp_path / "missing.toml") == {}
