"""Configuration: config/config.toml for settings, config/secrets.toml for keys."""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


def config_dir() -> Path:
    return Path(os.environ.get("HOBO_CONFIG_DIR", Path.cwd() / "config"))


@dataclass
class HueConfig:
    host: str = ""
    bridge_id: str = ""
    app_key: str = ""


@dataclass
class LLMConfig:
    base_url: str = "http://localhost:1234/v1"
    model: str = ""
    api_key: str = "local"
    temperature: float = 0.0
    # Extra fields merged into every chat request, e.g. to switch off "thinking".
    extra_body: dict = field(default_factory=dict)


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


@dataclass
class WeatherConfig:
    # Where home is, for the forecast. Either file will do; secrets.toml keeps it out of git.
    latitude: float | None = None
    longitude: float | None = None

    @property
    def configured(self) -> bool:
        return self.latitude is not None and self.longitude is not None


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    token: str = ""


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
    # Spoken name -> link to a playlist or album on a service linked in Sonos.
    music: dict[str, str] = field(default_factory=dict)
    # Name of a news source -> address of its RSS or Atom feed.
    news: dict[str, str] = field(default_factory=dict)


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def load_config() -> Config:
    d = config_dir()
    settings, secrets = _read(d / "config.toml"), _read(d / "secrets.toml")
    def section(cls, name: str):
        return cls(**{**settings.get(name, {}), **secrets.get(name, {})})

    return Config(
        hue=section(HueConfig, "hue"),
        llm=section(LLMConfig, "llm"),
        stt=section(STTConfig, "stt"),
        tts=section(TTSConfig, "tts"),
        vad=section(VADConfig, "vad"),
        conversation=section(ConversationConfig, "conversation"),
        server=section(ServerConfig, "server"),
        weather=section(WeatherConfig, "weather"),
        music=dict(settings.get("music", {})),
        news=dict(settings.get("news", {})),
    )


def save_secret(section: str, key: str, value: str) -> Path:
    """Set one value in secrets.toml, keeping whatever else is there."""
    path = config_dir() / "secrets.toml"
    data = _read(path)
    data.setdefault(section, {})[key] = value
    lines = []
    for sec, values in data.items():
        lines.append(f"[{sec}]")
        # JSON's strings, numbers and booleans are written the way TOML reads them.
        lines += [f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in values.items()]
        lines.append("")
    write_private(path, "\n".join(lines))
    return path


def write_private(path: Path, text: str) -> None:
    """Write a file that holds a key, readable by its owner only from the first byte."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)
    path.chmod(0o600)  # in case it already existed with wider permissions
