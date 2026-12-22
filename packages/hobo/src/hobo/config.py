"""Configuration: config/config.toml for settings, config/secrets.toml for keys."""

from __future__ import annotations

import datetime
import difflib
import json
import logging
import math
import os
import re
import secrets
import tempfile
import time
import tomllib
import types
import typing
from dataclasses import dataclass, field, fields
from pathlib import Path

log = logging.getLogger(__name__)


def config_dir() -> Path:
    return Path(os.environ.get("HOBO_CONFIG_DIR", Path.cwd() / "config"))


def secret(default: str | int = ""):
    """A setting that is a key, a password or what leads to someone: taken from
    secrets.toml alone (`load_config`), as config.toml is in git, and never shown where
    the settings are printed."""
    return field(default=default, repr=False, metadata={"secret": True})


@dataclass
class HueConfig:
    host: str = ""
    bridge_id: str = ""
    app_key: str = secret()


@dataclass
class LLMConfig:
    base_url: str = "http://localhost:1234/v1"
    model: str = ""
    api_key: str = secret("local")
    temperature: float = 0.0
    # Extra fields merged into every chat request, e.g. to switch off "thinking".
    extra_body: dict = field(default_factory=dict)
    # Longest wait for the model server to answer, or to send the next piece of a reply.
    # By then the person has given up, and so has the bindle.
    timeout_s: float = 30.0
    # How many tokens of context the model has. The conversation is cut back before it
    # fills them. LM Studio is told to load the model with this many, 16384 if 0, and
    # says what it has (see `lmstudio`); another server must be told itself, and if this
    # is 0 is only found out by its refusing a request.
    context: int = 0


@dataclass
class STTConfig:
    model: str = "distil-large-v3"
    device: str = "auto"  # "cuda" on the PC, CPU on the Mac
    compute_type: str = "default"
    language: str = "en"


@dataclass
class TTSConfig:
    voice: str = "af_heart"
    speed: float = 1.0


@dataclass
class VADConfig:
    threshold: float = 0.5
    end_silence_ms: int = 400  # quiet time that ends a command
    no_speech_timeout_s: float = 4.0  # give up if nothing is said after the wake word
    max_seconds: float = 15.0


@dataclass
class ConversationConfig:
    max_messages: int = 40  # how much of the current conversation is kept
    quiet_reset_s: float = 180.0  # this long without a word starts a fresh conversation
    follow_up: bool = True  # after a question, listen for the answer without the wake word
    keep_listening: bool = False  # after every reply, listen for the next command the same way
    # Most commands in a row taken that way, so a TV or the music cannot keep it answering;
    # then the wake word is needed again. 0: no limit.
    keep_listening_limit: int = 8
    # How long the next command is waited for that way before the wake word is needed
    # again. After the wake word, or a question, it is `[vad] no_speech_timeout_s`.
    keep_listening_s: float = 2.5
    # Hold a reply the moment someone talks over it, so that they are heard without the
    # assistant's voice on top of theirs, and play on if it was not meant for it.
    pause_on_speech: bool = False


@dataclass
class VisionConfig:
    # The model that looks at a picture from a bindle's camera, on the same server as
    # the one that talks. Empty: the assistant cannot see.
    model: str = ""


@dataclass
class TimersConfig:
    # The sound a timer or an alarm rings with before it is said to have run out: true for
    # two beeps, false for the chime in its place, or the path of a WAV file (16-bit) for
    # one ring of that.
    ring: bool | str = True
    # How many times a timer rings. 0: until it is stopped, as an alarm does; ten rings
    # are over before someone in another room comes.
    ring_times: int = 0
    # An alarm, and a timer with no `ring_times`, rings until it is stopped, for at most
    # this long, and then is said.
    alarm_minutes: float = 5.0
    # The sound before a reminder is said, and anything else Hobo says unasked: true for
    # the two notes a bindle plays as it listens, false for none, or the path of a WAV
    # file (16-bit) to play instead.
    chime: bool | str = True
    # How an hour said alone is read. 24: "at 7" is 07:00 and "at 19" 19:00, as a clock
    # in Europe shows them. 12: "at 7" is whichever seven comes first, and an alarm that
    # comes back is in the morning. "7 pm" and "in the evening" are understood either way.
    clock: int = 24


@dataclass
class WeatherConfig:
    # Where home is, for the forecast. Either file will do; secrets.toml keeps it out of git.
    latitude: float | None = None
    longitude: float | None = None

    @property
    def configured(self) -> bool:
        return self.latitude is not None and self.longitude is not None


@dataclass
class ICloudConfig:
    # The Apple ID, and a password made for Hobo alone at account.apple.com (Sign-In and
    # Security, App-Specific Passwords), not the account's own: in secrets.toml. Without
    # them there is no calendar.
    user: str = secret()
    password: str = secret()
    # The calendars read, by name as the Calendar app shows them. Empty: all of them.
    calendars: list[str] = field(default_factory=list)
    # The calendar an event said aloud is added to. Empty: the first one read.
    add_to: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.user and self.password)


@dataclass
class TelegramConfig:
    # Hobo's own bot, made with @BotFather: its token, and the Telegram user id of the one
    # person it answers and sends to ("send that to my phone"). `hobo-telegram-setup`
    # keeps both in secrets.toml. Without them there is no chat and nothing is sent to
    # the phone.
    token: str = secret()
    user: int = secret(0)

    @property
    def configured(self) -> bool:
        return bool(self.token and self.user)


@dataclass
class ServerConfig:
    # Beyond this machine, Hobo is reached over TLS only, and only with the token.
    host: str = "127.0.0.1"
    port: int = 8765
    token: str = secret()
    # Where the dashboard is served: on this machine only, or beyond it over HTTPS, to
    # those who give the token. 0: there is none.
    dashboard_host: str = "127.0.0.1"
    dashboard_port: int = 0


@dataclass
class Config:
    hue: HueConfig = field(default_factory=HueConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    stt: STTConfig = field(default_factory=STTConfig)
    tts: TTSConfig = field(default_factory=TTSConfig)
    vad: VADConfig = field(default_factory=VADConfig)
    conversation: ConversationConfig = field(default_factory=ConversationConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    weather: WeatherConfig = field(default_factory=WeatherConfig)
    timers: TimersConfig = field(default_factory=TimersConfig)
    vision: VisionConfig = field(default_factory=VisionConfig)
    icloud: ICloudConfig = field(default_factory=ICloudConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    # Spoken name -> link to a playlist or album on a service linked in Sonos.
    music: dict[str, str] = field(default_factory=dict)
    # Name of a news source -> address of its RSS or Atom feed.
    news: dict[str, str] = field(default_factory=dict)


class ConfigError(SystemExit):
    """A setting Hobo cannot go by: said with where it is and what to write instead, and
    not as a traceback from far away, or, for a name spelt wrong, not at all."""


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("rb") as f:
        try:
            return tomllib.load(f)
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
            # Not UTF-8 is raised before it is parsed, as another error: a room saved in
            # Latin-1, or a file cut off in the middle of a letter. Let through, it broke
            # every bindle's connection and the dashboard, which read the file anew.
            raise ConfigError(f"{path} is not TOML that can be read: {e}") from None


# Each bindle's own token, by its `id`, in secrets.toml (`bindle_token`).
BINDLES = "bindles"
# The room of each bindle Hobo is told of, by its `id`, over the room it says (`bindle_rooms`).
ROOMS = "rooms"
# The sections the files may have beside Hobo's own: the bindle's, which reads the same
# files on Hobo's machine, the bindles' own tokens, and their rooms.
OTHERS = {"bindle", BINDLES, ROOMS}
# Settings Hobo no longer has, by section, with what took their place. Passed over with a
# warning, not refused as a word spelt wrong: Hobo was changed, not the file, and would
# not start after an update until it was.
GONE = {
    ("icloud", "phone"): "sending to the phone is through Telegram now: run `uv run "
                         "hobo-telegram-setup`, and delete this line",
}


def _fits(value, hint) -> bool:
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
        return value is None
    if typing.get_origin(hint) in (types.UnionType, typing.Union):
        return any(_fits(value, kind) for kind in typing.get_args(hint))
    if hint is dict or typing.get_origin(hint) is dict:
        return isinstance(value, dict)
    if typing.get_origin(hint) is list:  # of strings: [icloud] calendars
        (item,) = typing.get_args(hint)
        return isinstance(value, list) and all(_fits(v, item) for v in value)
    return True


def _kind(hint) -> str:
    if typing.get_origin(hint) in (types.UnionType, typing.Union):
        return " or ".join(_kind(k) for k in typing.get_args(hint) if k is not type(None))
    if typing.get_origin(hint) is list:  # only of strings so far
        return 'a list of strings in quotes: ["Home", "Work"]'
    return {bool: "true or false", int: "a whole number", float: "a number",
            str: "a string in quotes", dict: "a table"}.get(hint, getattr(hint, "__name__", ""))


def load_config() -> Config:
    d = config_dir()
    settings, secrets = _read(d / "config.toml"), _read(d / "secrets.toml")
    _check_private(d / "secrets.toml")
    known = {f.name for f in fields(Config)}
    for file, table in (("config.toml", settings), ("secrets.toml", secrets)):
        for name in set(table) - known - OTHERS:
            close = difflib.get_close_matches(name, known | OTHERS, n=1)
            log.warning("[%s] in %s is no section Hobo reads%s", name, d / file,
                        f": did you mean [{close[0]}]?" if close else "")
    if BINDLES in settings:
        # Not read from there (`bindle_tokens`): the board would have been turned away, and
        # its token was in git.
        raise ConfigError(f"[{BINDLES}] in {d / 'config.toml'} holds the bindles' own "
                          f"tokens, which go in {d / 'secrets.toml'} (not in git): move "
                          "them there.")
    _own_tokens(secrets.get(BINDLES, {}), d / "secrets.toml")

    def section(cls, name: str):
        values = {}
        for file, table in (("config.toml", settings), ("secrets.toml", secrets)):
            part = table.get(name, {})
            if not isinstance(part, dict):
                raise ConfigError(f"{name} in {d / file} is to be a section: [{name}]")
            values |= {key: (value, file) for key, value in part.items()}
        hints = typing.get_type_hints(cls)
        hidden = {f.name for f in fields(cls) if f.metadata.get("secret")}
        if shown := sorted(hidden & set(settings.get(name, {}))):
            # Taken from there, it went into git with the rest of the file; also when
            # secrets.toml has another, which is the one read.
            raise ConfigError(f"[{name}] {', '.join(shown)} in {d / 'config.toml'} is a "
                              f"secret, and config.toml is in git: move it to [{name}] in "
                              f"{d / 'secrets.toml'}, and make a new one if it was ever "
                              "committed.")
        for key, (value, file) in list(values.items()):
            where = f"[{name}] {key} in {d / file}"
            if (name, key) in GONE:
                log.warning("%s is no longer read: %s", where, GONE[name, key])
                del values[key]
                continue
            if key not in hints:
                close = difflib.get_close_matches(key, hints, n=1)
                raise ConfigError(f"{where} is no setting of Hobo's" + (
                    f": did you mean {close[0]}?" if close else
                    f". There are: {', '.join(hints)}."))
            if not _fits(value, hints[key]):
                raise ConfigError(f"{where} is {value!r}, and is to be {_kind(hints[key])}.")
        return cls(**{key: value for key, (value, _) in values.items()})

    def links(name: str) -> dict[str, str]:
        """[music] or [news]: names, each with what it plays or reads. Any other kind of
        value was found out only when it was asked for, as a tool that failed."""
        part, where = settings.get(name, {}), d / "config.toml"
        if not isinstance(part, dict):
            raise ConfigError(f"{name} in {where} is to be a section: [{name}]")
        for key, value in part.items():
            if not isinstance(value, str):
                raise ConfigError(f"[{name}] {key} in {where} is {value!r}, and is to be "
                                  f"{_kind(str)}.")
        return dict(part)

    cfg = Config(
        hue=section(HueConfig, "hue"),
        llm=section(LLMConfig, "llm"),
        stt=section(STTConfig, "stt"),
        tts=section(TTSConfig, "tts"),
        vad=section(VADConfig, "vad"),
        conversation=section(ConversationConfig, "conversation"),
        server=section(ServerConfig, "server"),
        weather=section(WeatherConfig, "weather"),
        timers=section(TimersConfig, "timers"),
        vision=section(VisionConfig, "vision"),
        icloud=section(ICloudConfig, "icloud"),
        telegram=section(TelegramConfig, "telegram"),
        music=links("music"),
        news=links("news"),
    )
    for file, table in (("config.toml", settings), ("secrets.toml", secrets)):
        rooms = table.get(ROOMS, {})
        if not isinstance(rooms, dict) or not all(isinstance(r, str) for r in rooms.values()):
            # Said as Hobo starts: read again as each bindle connects, it would be passed over.
            raise ConfigError(f"[{ROOMS}] in {d / file} is to give bindles their rooms, each "
                              'by its id, in quotes: kitchen-board = "Kitchen"')
    token = cfg.server.token
    if token != token.strip():
        # Taken as it is, a token of spaces let anyone in who sent spaces; and a bindle
        # whose copy lost the space at its end was turned away, with nothing to see.
        raise ConfigError(f"[server] token in {d / 'secrets.toml'} begins or ends with a "
                          "space, or is nothing else: take the spaces out, here and in "
                          "every bindle's copy.")
    return cfg




# The secrets files found open to others on this machine: said once, not at each reading.
_said_open: set[Path] = set()


def _check_private(path: Path) -> None:
    """Warn of a secrets file others on this machine may read. Hobo writes its own for its
    owner alone (`write_private`); one made by hand, or copied, is often not."""
    try:
        mode = path.stat().st_mode
    except OSError:
        return  # none yet
    if mode & 0o077 and path not in _said_open:
        _said_open.add(path)
        log.warning("%s may be read by others on this machine (mode %o): `chmod 600 %s`",
                    path, mode & 0o777, path)


# The bindles' own tokens as last read, by the file they were read from, and what was
# last found wrong with it (said once, not at every connection).
_tokens_read: dict[Path, dict[str, str]] = {}
_tokens_wrong: dict[Path, str] = {}


def bindle_tokens() -> dict[str, str]:
    """The bindles' own tokens, by their `id`: read anew each time, so that one set up or
    taken away while Hobo runs counts at once.

    While secrets.toml cannot be read (saved with a mistake, or half-written), or one of
    them is no token (`_own_tokens`), they are the ones last read. Forgotten, a board's
    own token was taken for a wrong one, and the board, turned away, stopped until someone
    unplugged it."""
    path = config_dir() / "secrets.toml"
    try:
        tokens = _own_tokens(_read(path).get(BINDLES, {}), path)
    except (OSError, ConfigError) as e:
        # Not let through: a SystemExit from a bindle's connection would stop Hobo. Nor is
        # the rest taken without the one that is wrong: that bindle would be let in by
        # Hobo's token instead of its own, and a board turned away.
        if _tokens_wrong.get(path) != str(e):
            _tokens_wrong[path] = str(e)
            log.warning("%s; the bindles' own tokens are taken as they were last read "
                        "until it can be", e)
        return dict(_tokens_read.get(path, {}))
    _tokens_wrong.pop(path, None)
    _tokens_read[path] = tokens
    return dict(tokens)


def _own_tokens(table: object, path: Path) -> dict[str, str]:
    """[bindles] as `path` has it, each a token a bindle can be let in by. One that is not
    was passed over, and its bindle let in by Hobo's token instead: a board, which has its
    own, was turned away, and nothing said why.

    What is wrong is said without the value: one that is all but a token, said in the
    log, would be on the dashboard's page."""
    if not isinstance(table, dict):
        raise ConfigError(f"{BINDLES} in {path} is to be a section: [{BINDLES}]")
    for bindle, token in table.items():
        if not isinstance(token, str):
            wrong = "not in quotes"
        elif not token.strip():
            wrong = "empty"
        elif token != token.strip():
            # As for [server] token: a copy made by hand of what `hobo-bindle-token`
            # prints loses the space, and is turned away with nothing to see.
            wrong = "begins or ends with a space"
        else:
            continue
        raise ConfigError(f"[{BINDLES}] {bindle} in {path} is {wrong}: it is to be that "
                          "bindle's own token, as a string in quotes. Put it right, or "
                          f"delete the line and give the bindle a new one (`hobo-bindle-token "
                          f"{bindle}`, or `hobo-board-setup` for a board).")
    return {str(k): v for k, v in table.items()}


def bindle_rooms() -> dict[str, str]:
    """The rooms [rooms] puts bindles in, by their `id`, over the room each says: a board
    says the one it was set up with, which is in its flash. Read anew each time, so that a
    board carried to another room is in it once it starts up there, with neither the board
    set up again nor Hobo restarted."""
    rooms = {}
    for name in ("config.toml", "secrets.toml"):
        try:
            table = _read(config_dir() / name).get(ROOMS, {})
        except (OSError, ConfigError):
            continue  # being edited, as for the tokens: the bindle's own room is taken
        if isinstance(table, dict):
            rooms |= {str(k): r.strip() for k, r in table.items() if isinstance(r, str)}
    return rooms


def bindle_token(bindle: str, new: bool = False) -> str:
    """A bindle's own token: the one it has under [bindles] in secrets.toml, or one made
    and kept there now if it has none, or if a `new` one is wanted (which shuts out
    whatever had the old one).

    A bindle with a token of its own is let in by it alone, as that bindle alone: one lost
    gives away nothing else, not Hobo's own token, which the dashboard asks for, nor any
    other bindle's name. Taken out of [bindles], it lets nothing in."""
    if not new and (token := bindle_tokens().get(bindle)):
        return token
    token = secrets.token_urlsafe(24)
    save_secret(BINDLES, bindle, token)
    return token


def save_secret(section: str, key: str, value: str | int | list[str]) -> Path:
    """Set one value in secrets.toml, keeping every other value there. Not its comments
    or blank lines: the file is written anew from the values it holds.

    Raises ValueError (TypeError if `section` is not a table there), and leaves the file
    as it was, if the result would not read back the same: a secrets.toml that no longer
    loads would stop Hobo from starting.
    """
    def put(data: dict, table: dict) -> None:
        table[key] = value

    return _change_secrets(section, put)


def forget_secret(section: str, key: str) -> bool:
    """Take one value out of secrets.toml, as `save_secret` sets one, and the section with
    it if it was the last there. False, and nothing written, if it was not there."""
    table = _read(config_dir() / "secrets.toml").get(section)
    if not isinstance(table, dict) or key not in table:
        return False

    def take(data: dict, table: dict) -> None:
        del table[key]
        if not table:
            del data[section]

    _change_secrets(section, take)
    return True


def _change_secrets(section: str, change) -> Path:
    """Write secrets.toml anew with `change(data, table)` made to it: the whole file, and
    `section`'s table in it. See `save_secret`."""
    path = config_dir() / "secrets.toml"
    data = _read(path)
    table = data.setdefault(section, {})
    if not isinstance(table, dict):
        raise TypeError(f"'{section}' in {path} is a value, not a [table]; it was left as it was.")
    change(data, table)
    text = _toml(data)
    if not _reads_back(text, data):
        raise ValueError(f"{path} could not be written back as TOML; it was left as it was.")
    write_private(path, text)
    return path


_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f",
            "\r": "\\r"}


def _toml(data: dict) -> str:
    # Plain values first: after the first [table] heading every key belongs to a table.
    lines = [f"{_toml_key(k)} = {_toml_value(v)}" for k, v in data.items()
             if not isinstance(v, dict)]
    if lines:
        lines.append("")
    for name, table in data.items():
        if isinstance(table, dict):
            lines.append(f"[{_toml_key(name)}]")
            # A table inside a table is written inline, which TOML reads the same.
            lines += [f"{_toml_key(k)} = {_toml_value(v)}" for k, v in table.items()]
            lines.append("")
    return "\n".join(lines)


def _toml_key(key: str) -> str:
    return key if _BARE_KEY.fullmatch(key) else _toml_string(key)


def _toml_string(s: str) -> str:
    # TOML allows no control character in a string, not even the DEL that JSON leaves be.
    return '"' + "".join(
        _ESCAPES.get(c) or (f"\\u{ord(c):04x}" if ord(c) < 0x20 or ord(c) == 0x7F else c)
        for c in s
    ) + '"'


def _toml_value(v) -> str:
    if isinstance(v, bool):  # before int, which bool is a kind of
        return "true" if v else "false"
    if isinstance(v, str):
        return _toml_string(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return "nan"
        if math.isinf(v):
            return "inf" if v > 0 else "-inf"
        return repr(v)
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{_toml_key(k)} = {_toml_value(x)}" for k, x in v.items()) + "}"
    raise ValueError(f"cannot write a {type(v).__name__} as TOML")


def _reads_back(text: str, data: dict) -> bool:
    try:
        text.encode()
        back = tomllib.loads(text)
    except (UnicodeError, tomllib.TOMLDecodeError):
        return False
    # Compared as JSON, so that nan equals nan and a date compares by how it is written.

    def as_json(d: dict) -> str:
        return json.dumps(d, sort_keys=True, default=str)

    return as_json(back) == as_json(data)


def set_aside(path: Path, problem: Exception, carrying_on: str) -> bool:
    """Move a file that cannot be read out of the way, under another name, for the person
    to look at: it must not stop Hobo, nor be overwritten by the next change. False if it
    could not be moved either: then nothing is to be written there."""
    aside = path.with_name(f"{path.name}.damaged-{time.strftime('%Y%m%d-%H%M%S')}")
    try:
        path.replace(aside)
    except OSError:
        log.warning("%s cannot be read (%s) nor moved aside; %s, and keeping nothing there",
                    path, problem, carrying_on)
        return False
    log.warning("%s cannot be read (%s); kept as %s, %s", path, problem, aside.name,
                carrying_on)
    return True


def write_private(path: Path, text: str) -> None:
    """Write a file that holds a key or a note, readable by its owner only from the first byte.

    It is written beside its place and then moved there in one step, so a crash or a full
    disk half-way leaves the old file whole instead of cut off.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with open(fd, "w", encoding="utf-8") as f:  # mkstemp makes it owner-only
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
