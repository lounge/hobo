"""Bindle settings: the [bindle] section of config/config.toml."""

from __future__ import annotations

import os
import socket
import typing
from dataclasses import dataclass, field
from pathlib import Path

from protocol.settings import check_setting, read_toml, secret_in_git, section

# The certificate Hobo makes to be trusted by (`tls.py` in Hobo), in the config folder.
CA_FILE = "hobo-ca.pem"


def machine_name() -> str:
    """This machine's name on the network, without its domain: "kitchen-pi"."""
    return socket.gethostname().split(".")[0] or "bindle"


@dataclass
class BindleConfig:
    # The name Hobo knows the bindle by. Each needs its own: a picture is asked of, and
    # a timer said on, the bindle of that name, and two of one name are one to Hobo.
    # Without, the machine's name, which tells two machines apart.
    id: str = field(default_factory=machine_name)
    # ws:// to Hobo on this machine; wss:// to one on another, which is encrypted.
    hobo_url: str = "ws://127.0.0.1:8765"
    token: str = ""
    # The certificate Hobo's is checked by over wss://: Hobo's `config/hobo-ca.pem`,
    # copied to this machine. Without, the one in the config folder, as a bindle that
    # reads Hobo's files has it, or else the system's, for a certificate from elsewhere.
    ca: str = ""
    # Or "hey_hobo.tflite", the same phrase as a microWakeWord model, or the path of
    # another model of either kind (.onnx, .tflite).
    wake_word: str = "hey_hobo"
    wake_threshold: float = 0.5
    # While the assistant is working or talking it goes on listening: "stop" cuts it
    # off, and so does the wake word, which starts a new command.
    interrupt: bool = True
    # Take the speaker's sound out of the microphone's. Without it, only the wake word
    # can interrupt a reply that is playing.
    echo_cancel: bool = True
    # The sound played as the bindle starts listening, after the wake word or a question,
    # so the person hears that it is on and listening: true for two soft rising notes, the
    # ones Hobo plays before a reminder or words from another room (by its own [timers]
    # chime), false for none, or the path of a WAV file (16-bit) to play instead; one that
    # cannot be played is said in the log, and the notes are played.
    chime: bool | str = True
    # The room this bindle is in, by the name the lights or the Sonos speaker there go
    # by. What is asked for with no room named ("turn on the lights", "play some jazz")
    # is then meant for this room.
    room: str = ""
    # The camera Hobo may look through when asked what it sees: its number (0 is the
    # first, as is true), or the path of a picture to send in its place. None: no camera.
    camera: int | str | bool | None = None
    input_device: str | int | None = None  # None is the system default
    output_device: str | int | None = None


def load_config() -> BindleConfig:
    """The settings, as Hobo reads its own: a key that is no setting, or a value of another
    type, is refused, naming it and its file. Let through, `wake_threshold = "high"` failed
    only once the wake word was listened for, and a key misspelt was a traceback."""
    d = Path(os.environ.get("HOBO_CONFIG_DIR", Path.cwd() / "config"))
    settings, secrets = read_toml(d / "config.toml"), read_toml(d / "secrets.toml")
    hints = typing.get_type_hints(BindleConfig)
    values = {}
    for file, table in (("config.toml", settings), ("secrets.toml", secrets)):
        part = section(table, "bindle", d / file)
        for key, value in part.items():
            check_setting(key, value, hints, f"[bindle] {key} in {d / file}", "the bindle's")
        values |= part  # secrets.toml's over config.toml's
    for name in ("bindle", "server"):
        if "token" in section(settings, name, d / "config.toml"):  # Hobo refuses its own too
            raise SystemExit(secret_in_git(name, ["token"], d))
    # Without a token given it, the bindle uses one of Hobo's when both read the same
    # files: its own, if Hobo has given its id one (`hobo-bindle-token`), which Hobo then
    # takes and no other, or else Hobo's.
    own = section(secrets, "bindles", d / "secrets.toml").get(values.get("id") or machine_name())
    if token := own or section(secrets, "server", d / "secrets.toml").get("token"):
        values.setdefault("token", token)
    if (d / CA_FILE).exists():
        values.setdefault("ca", str(d / CA_FILE))
    return BindleConfig(**values)
