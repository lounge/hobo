"""Model files that are not fetched by their own libraries."""

from __future__ import annotations

import logging
import os
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)

KOKORO = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"


def models_dir() -> Path:
    return Path(os.environ.get("HA_MODELS_DIR", Path.cwd() / "models"))


def fetch(name: str, base_url: str = KOKORO) -> Path:
    """Return the local path of a model file, downloading it the first time."""
    path = models_dir() / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        log.warning("Downloading %s (first run only)...", name)
        tmp = path.with_suffix(path.suffix + ".part")
        urllib.request.urlretrieve(base_url + name, tmp)
        tmp.rename(path)
    return path
