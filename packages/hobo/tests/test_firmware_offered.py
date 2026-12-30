"""The firmware Hobo offers the boards (`hobo.firmware`), and how a board is told and fetches
it (`update` in `protocol`). `firmware/tests/test_firmware.py` has a board under QEMU take
one, and give one up."""

import asyncio
import contextlib
import hashlib
import json
import logging
import ssl
import struct

import pytest
import websockets
from hobo import firmware, server, tls
from hobo.firmware import (
    APP_AT,
    APP_MAGIC,
    BINDLE_AT,
    ELF_SHA_AT,
    FETCH_WITHIN_S,
    VERSION_AT,
    Firmware,
    read_image,
    seal,
)
from hobo.server import listen
from hobo_rig import engine
from protocol import Msg, encode

MACHINE = "waveshare-esp32-s3-audio"


def _image(version: str = "v1", machine: str = MACHINE, code: bytes = b"code") -> bytes:
    """An image as esptool makes one of the bindle's: one segment, holding ESP-IDF's
    description of the app, the bindle's after it, and `code`."""
    segment = bytearray(256 + 40) + code
    struct.pack_into("<I", segment, 0, APP_MAGIC)
    segment[VERSION_AT - APP_AT:VERSION_AT - APP_AT + len(version)] = version.encode()
    sha = hashlib.sha256(version.encode()).digest()  # as a build's ELF would be another
    segment[ELF_SHA_AT - APP_AT:ELF_SHA_AT - APP_AT + 32] = sha
    segment[BINDLE_AT - APP_AT:BINDLE_AT - APP_AT + 8] = b"bindle\0\0"
    segment[BINDLE_AT - APP_AT + 8:BINDLE_AT - APP_AT + 8 + len(machine)] = machine.encode()
    header = bytearray(24)
    header[0], header[1], header[23] = 0xE9, 1, 1  # magic, one segment, its hash appended
    unsealed = bytes(header) + struct.pack("<II", 0x3C000020, len(segment)) + segment
    return seal(unsealed + bytes(16 + 32))  # room for its checksum and hash


def _runs(version: str) -> str:
    """What a board running `_image(version)` says it runs."""
    return hashlib.sha256(version.encode()).hexdigest()


@pytest.fixture
def build(tmp_path):
    return tmp_path / "hobo-bindle.bin"


def test_a_build_is_read_for_what_it_is():
    image = read_image(_image("v1.2-3-gabc"))
    assert image is not None
    assert (image.version, image.sha256, image.machine) == ("v1.2-3-gabc", _runs("v1.2-3-gabc"),
                                                           MACHINE)


@pytest.mark.parametrize("spoilt", [
    lambda data: data[:-1],  # still being written
    lambda data: data[:len(data) // 2],
    lambda data: data[:-33] + bytes([data[-33] ^ 1]) + data[-32:],  # its checksum wrong
    lambda data: data[:-32] + bytes(32),  # its hash
    lambda data: data[:100] + b"X" + data[101:],  # a byte changed since it was sealed
    lambda data: b"\0" + data[1:],  # not an image
    lambda data: b"",
])
def test_firmware_that_is_not_whole_is_not_read(spoilt):
    assert read_image(spoilt(_image())) is None


def test_another_apps_image_is_not_read():
    data = bytearray(_image())
    data[BINDLE_AT:BINDLE_AT + 8] = b"esp-idf\0"  # an app with no bindle_desc_t
    assert read_image(seal(bytes(data))) is None


def test_a_board_is_offered_the_build_once_while_hobo_runs(build, caplog):
    caplog.set_level(logging.INFO)
    build.write_bytes(_image("v2"))
    offered = Firmware(build)
    path = offered.offer("kitchen", _runs("v1"), MACHINE)
    assert path and path.startswith("/firmware/") and len(path) > 40
    assert "[kitchen] offered firmware v2" in caplog.text
    # Another board is offered it too, at a path of its own.
    other = offered.offer("hall", _runs("v1"), MACHINE)
    assert other and other != path
    # Back with it: nothing more, and the log says it took it.
    assert offered.offer("kitchen", _runs("v2"), MACHINE) is None
    assert "[kitchen] runs firmware v2 now" in caplog.text
    # Back without it, as it could not fetch it or gave it up: not offered it again.
    assert offered.offer("hall", _runs("v1"), MACHINE) is None
    assert offered.offer("hall", _runs("v1"), MACHINE) is None
    assert caplog.text.count("[hall] did not take firmware v2") == 1
    # Until another is built.
    build.write_bytes(_image("v3"))
    assert offered.offer("hall", _runs("v1"), MACHINE)


def test_a_board_is_offered_only_whole_firmware_for_its_machine(build):
    offered = Firmware(build)
    assert offered.offer("kitchen", _runs("v1"), MACHINE) is None  # nothing built
    build.write_bytes(_image("v2")[:-1])  # being built
    assert offered.offer("kitchen", _runs("v1"), MACHINE) is None
    build.write_bytes(_image("v2", machine="qemu"))
    assert offered.offer("kitchen", _runs("v1"), MACHINE) is None
    assert offered.offer("qemu-bindle", _runs("v1"), "qemu")
    # Nor one it runs already.
    build.write_bytes(_image("v2"))
    assert offered.offer("kitchen", _runs("v2"), MACHINE) is None


def test_offered_firmware_is_fetched_once_and_soon(build, monkeypatch):
    build.write_bytes(_image("v2"))
    offered = Firmware(build)
    path = offered.offer("kitchen", _runs("v1"), MACHINE)
    assert path
    assert offered.fetch(path) == _image("v2")
    assert offered.fetch(path) is None  # once
    assert offered.fetch("/firmware/guessed") is None
    # And not after a while: a path left in a log is good for nothing.
    path = offered.offer("hall", _runs("v1"), MACHINE)
    assert path
    later = firmware.time.monotonic() + FETCH_WITHIN_S + 1
    monkeypatch.setattr(firmware.time, "monotonic", lambda: later)
    assert offered.fetch(path) is None


async def _fetch(port: int, path: str) -> tuple[int, bytes]:
    """The status and body of a GET of `path` from Hobo, as a board's HTTPS client sends it."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
    head = await reader.readuntil(b"\r\n\r\n")
    length = int(next(line.split(b":")[1] for line in head.split(b"\r\n")
                      if line.lower().startswith(b"content-length")))
    body = await reader.readexactly(length)
    writer.close()
    return int(head.split()[1]), body


async def test_a_board_is_told_to_update_and_fetches_it_from_hobo(build):
    build.write_bytes(_image("v2"))
    hobo = engine(firmware=Firmware(build))
    async with listen(hobo, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
            await ws.send(encode(Msg.HELLO, id="kitchen", firmware=_runs("v1"), machine=MACHINE))
            assert json.loads(await ws.recv()) == {"type": "ready"}
            update = json.loads(await ws.recv())
        assert update["type"] == "update"
        assert await _fetch(port, update["path"]) == (200, _image("v2"))
        assert (await _fetch(port, update["path"]))[0] == 404  # once
        # A bindle that does not say what it runs, as the Mac's, is offered nothing.
        async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
            await ws.send(encode(Msg.HELLO, id="mac"))
            assert json.loads(await ws.recv()) == {"type": "ready"}
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(ws.recv(), 0.3)


@pytest.mark.parametrize("encrypted", [False, True], ids=["plain", "tls"])
async def test_a_board_slower_than_an_opening_gets_all_its_firmware(
        build, tmp_path, monkeypatch, encrypted):
    # A board writes it to its flash as it comes. The answer to a WebSocket's opening was cut
    # off after 10 s, and so was what was left to send as the connection closed.
    monkeypatch.setattr(server, "OPENING_S", 0.3)
    image = _image("v2", code=bytes(8_000_000))  # more than this machine's sockets hold
    build.write_bytes(image)
    secure = tls.server_context(tmp_path, ["localhost"]) if encrypted else None
    trust = (ssl.create_default_context(cafile=str(tmp_path / tls.CA_FILE))
             if encrypted else None)
    offered = Firmware(build)
    path = offered.offer("kitchen", _runs("v1"), MACHINE)
    async with listen(engine(firmware=offered), "127.0.0.1", 0, secure) as srv:
        port = srv.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("localhost", port, ssl=trust, limit=4096)
        writer.write(f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
        await reader.readuntil(b"\r\n\r\n")
        await asyncio.sleep(1)
        assert len(await reader.readexactly(len(image))) == len(image)
        writer.close()


async def test_a_connection_that_does_not_open_is_closed(monkeypatch):
    monkeypatch.setattr(server, "OPENING_S", 0.2)
    async with listen(engine(), "127.0.0.1", 0) as srv:
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", srv.sockets[0].getsockname()[1])
        async with asyncio.timeout(5):
            with contextlib.suppress(ConnectionError):
                assert await reader.read() == b""
        writer.close()


def test_an_offer_that_never_reached_the_board_is_made_again(build, caplog):
    build.write_bytes(_image("v2"))
    offered = Firmware(build)
    path = offered.offer("kitchen", _runs("v1"), MACHINE)
    assert path
    offered.not_sent(path)  # it went as it was told
    assert offered.fetch(path) is None
    assert offered.offer("kitchen", _runs("v1"), MACHINE)
    assert "did not take" not in caplog.text
