"""Settings read from TOML as both sides read them, Hobo (`hobo.config`) and the bindle
(`bindle.config`): a file that cannot be read, a key that is no setting, a value of another
type and a secret in config.toml, which is in git, are each refused, saying where it is and
what to write instead. Each side had its own copy of this, and they had begun to drift."""

from __future__ import annotations

import difflib
import tomllib
import types
import typing
from pathlib import Path


def read_toml(path: Path, error: type[SystemExit] = SystemExit) -> dict:
    """What `path` holds, {} if there is no such file. Raises `error` for one that is no
    TOML. Not UTF-8 is raised before it is parsed, as another error: a room saved in
    Latin-1, or a file cut off in the middle of a letter."""
    if not path.exists():
        return {}
    with path.open("rb") as f:
        try:
            return tomllib.load(f)
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
            raise error(f"{path} is not TOML that can be read: {e}") from None


def section(table: dict, name: str, path: Path, error: type[SystemExit] = SystemExit) -> dict:
    """The section `name` of `table`, read from `path`; {} if it has none."""
    part = table.get(name, {})
    if not isinstance(part, dict):
        raise error(f"{name} in {path} is to be a section: [{name}]")
    return part


def fits(value, hint) -> bool:
    """Whether `value`, as TOML gives it, is of the type a setting is declared with."""
    if hint is bool:
        return isinstance(value, bool)
    if hint is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if hint is float:  # "1" in TOML is an integer, and as good
        return isinstance(value, int | float) and not isinstance(value, bool)
    if hint is str:
        return isinstance(value, str)
    if hint is type(None):
        return value is None  # which TOML cannot give
    if typing.get_origin(hint) in (types.UnionType, typing.Union):
        return any(fits(value, kind) for kind in typing.get_args(hint))
    if hint is dict or typing.get_origin(hint) is dict:
        return isinstance(value, dict)
    if typing.get_origin(hint) is list:  # of strings: [icloud] calendars
        (item,) = typing.get_args(hint)
        return isinstance(value, list) and all(fits(v, item) for v in value)
    return True


def kind(hint) -> str:
    """What a setting of type `hint` is written as, said for someone to write one."""
    if typing.get_origin(hint) in (types.UnionType, typing.Union):
        return " or ".join(kind(k) for k in typing.get_args(hint) if k is not type(None))
    if typing.get_origin(hint) is list:  # only of strings so far
        return 'a list of strings in quotes: ["Home", "Work"]'
    return {bool: "true or false", int: "a whole number", float: "a number",
            str: "a string in quotes", dict: "a table"}.get(hint, getattr(hint, "__name__", ""))


def check_setting(key: str, value, hints: dict, where: str, whose: str,
                  error: type[SystemExit] = SystemExit) -> None:
    """Refuse `key`, said `where` ("[server] port in config/config.toml"), unless it is one
    of `hints`, the settings of `whose` ("Hobo's"), and `value` of its type."""
    if key not in hints:
        close = difflib.get_close_matches(key, hints, n=1)
        raise error(f"{where} is no setting of {whose}" + (
            f": did you mean {close[0]}?" if close else f". There are: {', '.join(hints)}."))
    if not fits(value, hints[key]):
        raise error(f"{where} is {value!r}, and is to be {kind(hints[key])}.")


def secret_in_git(name: str, keys: list[str], directory: Path) -> str:
    """What to say of the secret `keys` of [`name`] found in `directory`'s config.toml:
    taken from there, they went into git with the rest of the file."""
    return (f"[{name}] {', '.join(keys)} in {directory / 'config.toml'} is a secret, and "
            f"config.toml is in git: move it to [{name}] in {directory / 'secrets.toml'}, "
            "and make a new one if it was ever committed.")
