"""Satellite settings: the [satellite] section of config/config.toml."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass
class SatelliteConfig:
    id: str = "mac"
    brain_url: str = "ws://127.0.0.1:8765"
    token: str = ""
    wake_word: str = "hey_jarvis"
    wake_threshold: float = 0.5
    # While the assistant is working or talking it goes on listening: "stop" cuts it
    # off, and so does the wake word, which starts a new command.
    interrupt: bool = True
    # Take the speaker's sound out of the microphone's. Without it, only the wake word
    # can interrupt a reply that is playing.
    echo_cancel: bool = True
    input_device: str | int | None = None  # None is the system default
    output_device: str | int | None = None


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def load_config() -> SatelliteConfig:
    d = Path(os.environ.get("HOBO_CONFIG_DIR", Path.cwd() / "config"))
    settings, secrets = _read(d / "config.toml"), _read(d / "secrets.toml")
    values = {**settings.get("satellite", {}), **secrets.get("satellite", {})}
    # Without a token of its own, the satellite uses the brain's when both read the same
    # files, taken as the brain takes it: secrets.toml over config.toml.
    server = {**settings.get("server", {}), **secrets.get("server", {})}
    if token := server.get("token"):
        values.setdefault("token", token)
    return SatelliteConfig(**values)
