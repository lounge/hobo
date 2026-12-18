"""Bindle settings: the [bindle] section of config/config.toml."""

from __future__ import annotations

import os
import socket
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


def machine_name() -> str:
    """This machine's name on the network, without its domain: "kitchen-pi"."""
    return socket.gethostname().split(".")[0] or "bindle"


@dataclass
class BindleConfig:
    # The name Hobo knows the bindle by. Each needs its own: a picture is asked of, and
    # a timer said on, the bindle of that name, and two of one name are one to Hobo.
    # Without, the machine's name, which tells two machines apart.
    id: str = field(default_factory=machine_name)
    hobo_url: str = "ws://127.0.0.1:8765"
    token: str = ""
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
    # so the person hears that it is on and listening: true for the two notes Hobo plays
    # before a timer, false for none, or the path of a WAV file (16-bit) to play instead.
    chime: bool | str = True
    # The room this bindle is in, by the name the lights or the Sonos speaker there go
    # by. What is asked for with no room named ("turn on the lights", "play some jazz")
    # is then meant for this room.
    room: str = ""
    # Have the Sonos speaker in that room speak the replies, in place of this bindle's
    # own speaker. Over a reply there only the wake word interrupts: its sound cannot
    # be taken out of the microphone's.
    speak_in_room: bool = False
    # The camera Hobo may look through when asked what it sees: its number (0 is the
    # first), or the path of a picture to send in its place. None: no camera.
    camera: int | str | None = None
    input_device: str | int | None = None  # None is the system default
    output_device: str | int | None = None


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def load_config() -> BindleConfig:
    d = Path(os.environ.get("HOBO_CONFIG_DIR", Path.cwd() / "config"))
    settings, secrets = _read(d / "config.toml"), _read(d / "secrets.toml")
    values = {**settings.get("bindle", {}), **secrets.get("bindle", {})}
    # Without a token of its own, the bindle uses Hobo's when both read the same
    # files, taken as Hobo takes it: secrets.toml over config.toml.
    server = {**settings.get("server", {}), **secrets.get("server", {})}
    if token := server.get("token"):
        values.setdefault("token", token)
    if "sonos_room" in values:  # its name until a bindle's room was for more than its voice
        raise SystemExit("[bindle] sonos_room is now two settings: room = "
                         f"\"{values['sonos_room']}\" and speak_in_room = true")
    return BindleConfig(**values)
