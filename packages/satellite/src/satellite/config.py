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
    input_device: str | int | None = None  # None is the system default
    output_device: str | int | None = None


def load_config() -> SatelliteConfig:
    d = Path(os.environ.get("HOBO_CONFIG_DIR", Path.cwd() / "config"))
    values: dict = {}
    for name in ("config.toml", "secrets.toml"):
        path = d / name
        if path.exists():
            with path.open("rb") as f:
                data = tomllib.load(f)
            values.update(data.get("satellite", {}))
            # The token is shared with the brain when both read the same secrets file.
            if token := data.get("server", {}).get("token"):
                values.setdefault("token", token)
    return SatelliteConfig(**values)
