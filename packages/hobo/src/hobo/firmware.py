"""The firmware Hobo offers the boards, as built (`firmware/`), so that the cable is needed
for a board's first flash alone: `update` in `protocol`.

A board says in its hello what it runs, by the SHA-256 of its firmware's ELF, and the machine
it was built for. Hobo offers it the build at `PATH` when that is another firmware for the
same machine, once while Hobo runs: one the board does not take (it could not fetch it, or
gave it up as it did not reach Hobo) is not offered again until Hobo starts again, or another
is built. The board fetches it from Hobo's own port, over HTTPS, at a
path that is good for one fetch and `FETCH_WITHIN_S`: the path is the secret, sent over the
link the board's token let in.

An image is ESP-IDF's (`esptool elf2image`): a header of 24 bytes, its segments, a checksum
byte, and the SHA-256 of all before it. The first segment begins with ESP-IDF's description
of the app (`esp_app_desc_t`: `version`, the ELF's SHA-256), and the bindle's own after it
(`bindle_desc_t`, firmware/main/update.c: the machine). One that is not whole, as while it is
being built, is not offered.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import struct
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

PATH = Path("firmware/build/hobo-bindle.bin")  # as `idf.py build` makes it, from the repo root
FETCHED_AT = "/firmware/"  # what a path to fetch the firmware at begins with
FETCH_WITHIN_S = 600.0
IMAGE_MAGIC, APP_MAGIC, BINDLE_MAGIC = 0xE9, 0xABCD5432, b"bindle\0\0"
HEADER = 24  # esp_image_header_t, its last byte whether the hash is appended
SEGMENT = struct.Struct("<II")  # esp_image_segment_header_t: where it loads, its length
APP_AT = HEADER + SEGMENT.size  # esp_app_desc_t, at the start of the first segment's data
VERSION_AT, VERSION_BYTES = APP_AT + 16, 32
ELF_SHA_AT = APP_AT + 144
BINDLE_AT = APP_AT + 256  # bindle_desc_t, right after it
MACHINE_AT, MACHINE_BYTES = BINDLE_AT + 8, 32


@dataclass(frozen=True)
class Image:
    data: bytes
    version: str  # as `git describe` had it
    sha256: str  # of its ELF, in hex, as a board running it says it
    machine: str  # what it was built for (CONFIG_BINDLE_MACHINE)


def _sealed(data: bytes) -> tuple[int, int] | None:
    """Where the image's checksum byte is, and what it is to be: None for what is not an
    image of ESP-IDF's with its hash appended, or not whole."""
    if len(data) < BINDLE_AT + MACHINE_BYTES or data[0] != IMAGE_MAGIC or not data[HEADER - 1]:
        return None
    at, checksum = HEADER, 0xEF
    for _ in range(data[1]):
        if at + SEGMENT.size > len(data):
            return None
        _, length = SEGMENT.unpack_from(data, at)
        at += SEGMENT.size
        for byte in data[at:at + length]:
            checksum ^= byte
        at += length
    at += 15 - at % 16  # the checksum byte ends a line of 16
    return (at, checksum) if at + 1 + 32 <= len(data) else None


def seal(data: bytes) -> bytes:
    """`data`, an image changed since it was built, with its checksum and hash made anew, as
    esptool makes them: a board takes it as built so."""
    sealed = _sealed(data)
    if sealed is None:
        raise ValueError("not an image of ESP-IDF's with its hash appended")
    at, checksum = sealed
    whole = bytearray(data)
    whole[at] = checksum
    whole[at + 1:at + 33] = hashlib.sha256(whole[:at + 1]).digest()
    return bytes(whole[:at + 33])


def read_image(data: bytes) -> Image | None:
    """The bindle's firmware in `data`, if that is it, whole: None for anything else."""
    sealed = _sealed(data)
    if sealed is None:
        return None
    at, checksum = sealed
    if (data[at] != checksum or data[at + 1:at + 33] != hashlib.sha256(data[:at + 1]).digest()
            or struct.unpack_from("<I", data, APP_AT)[0] != APP_MAGIC
            or data[BINDLE_AT:BINDLE_AT + 8] != BINDLE_MAGIC):
        return None

    def text(start: int, length: int) -> str:
        return data[start:start + length].split(b"\0")[0].decode(errors="replace")

    return Image(data[:at + 33], text(VERSION_AT, VERSION_BYTES),
                 data[ELF_SHA_AT:ELF_SHA_AT + 32].hex(), text(MACHINE_AT, MACHINE_BYTES))


class Firmware:
    """The build at `path`, read again when it changes, and what each board was offered."""

    def __init__(self, path: Path = PATH) -> None:
        self.path = path
        self._read: tuple[int, int] | None = None  # the file's time and size, as last read
        self._image: Image | None = None
        self._offered: set[tuple[str, str]] = set()  # (bindle, the image's sha256)
        self._said: set[tuple[str, str]] = set()  # and what was said of how it went
        self._fetches: dict[str, tuple[str, Image, float]] = {}  # bindle, what, until when

    def image(self) -> Image | None:
        """The build, if there is one, whole."""
        try:
            stat = self.path.stat()
        except OSError:
            self._read, self._image = None, None
            return None
        if self._read != (stat.st_mtime_ns, stat.st_size):
            self._read = (stat.st_mtime_ns, stat.st_size)
            try:
                self._image = read_image(self.path.read_bytes())
            except OSError:
                self._image = None
            if self._image is None:
                log.info("%s is not a bindle's firmware, whole: none is offered from it",
                         self.path)
        return self._image

    def offer(self, bindle: str, runs: str, machine: str) -> str | None:
        """The path `bindle` is to fetch firmware at, if it is to have the build: it runs
        `runs`, the SHA-256 of its firmware's ELF, built for `machine`. None if it is to keep
        what it runs. Said in the log, as is what came of an earlier offer."""
        image = self.image()
        if image is None or image.machine != machine:
            return None
        key = (bindle, image.sha256)
        if runs == image.sha256:
            if key in self._offered and key not in self._said:
                self._said.add(key)
                log.info("[%s] runs firmware %s now", bindle, image.version)
            return None
        if key in self._offered:
            if key not in self._said:
                self._said.add(key)
                log.warning("[%s] did not take firmware %s, and runs %.16s still: it is not "
                            "offered again until Hobo starts again (the board's log says why)",
                            bindle, image.version, runs)
            return None
        self._offered.add(key)
        self._fetches = {k: v for k, v in self._fetches.items() if v[2] > time.monotonic()}
        path = FETCHED_AT + secrets.token_urlsafe(24)
        self._fetches[path] = (bindle, image, time.monotonic() + FETCH_WITHIN_S)
        log.info("[%s] offered firmware %s, in place of %.16s", bindle, image.version, runs)
        return path

    def not_sent(self, path: str) -> None:
        """The offer of `path` never reached its bindle, which went first: it is offered again
        as it comes back, as one that has not been."""
        bindle, image, _ = self._fetches.pop(path, ("", None, 0.0))
        if image is not None:
            self._offered.discard((bindle, image.sha256))

    def fetch(self, path: str) -> bytes | None:
        """The firmware offered at `path`, once: None if none was, or it is too late."""
        bindle, image, until = self._fetches.pop(path, ("", None, 0.0))
        if image is None or until < time.monotonic():
            return None
        log.info("[%s] fetching firmware %s, %d KB", bindle, image.version,
                 len(image.data) // 1024)
        return image.data
