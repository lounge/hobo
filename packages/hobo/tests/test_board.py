import csv
import getpass
import stat
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest
from hobo import board, tls
from hobo.board import (
    CHIME_HEADER,
    ENTRY,
    MAGIC,
    NVS,
    UNDEFINED,
    SetupError,
    chime_image,
    image,
    partition,
    settings,
    wifi_password,
)
from hobo.config import load_config
from protocol import sounds

TOKEN = "a-token-for-the-tests-only"


@pytest.fixture
def hobo(tmp_path, monkeypatch):
    """Hobo's config folder, as it is once Hobo has listened beyond this machine."""
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    (tmp_path / "config.toml").write_text('[server]\nhost = "0.0.0.0"\nport = 8765\n')
    (tmp_path / "secrets.toml").write_text(f'[server]\ntoken = "{TOKEN}"\n')
    tls.server_context(tmp_path, ["localhost"])
    return tmp_path


def _table(*partitions: tuple[str, int, int, int, int]) -> bytes:
    """A partition table as ESP-IDF writes it: entries, a checksum entry, then 0xff."""
    entries = b"".join(ENTRY.pack(MAGIC, kind, subtype, offset, size, label.encode(), 0)
                       for label, kind, subtype, offset, size in partitions)
    checksum = b"\xeb\xeb" + b"\xff" * 14 + bytes(16)
    return (entries + checksum).ljust(board.TABLE_SIZE, b"\xff")


TABLE = _table(("nvs", 1, 2, 0x9000, 0x6000), ("phy_init", 1, 1, 0xF000, 0x1000),
               ("bindle", 1, 2, 0x10000, 0x6000), ("chime", 1, 6, 0x16000, 0x3B000),
               ("factory", 0, 0, 0x60000, 0x300000))


class Board:
    """Stands in for a board on USB: esptool's reads and writes of its flash."""

    def __init__(self, table: bytes):
        self.flash = {board.TABLE_AT: table}
        self.ports = []

    def esptool(self, port, command, address, *rest):
        self.ports.append(port)
        if command == "read-flash":
            size, path = rest
            assert int(address, 16) == board.TABLE_AT and int(size, 16) == board.TABLE_SIZE
            Path(path).write_bytes(self.flash[board.TABLE_AT])
        else:
            assert command == "write-flash"
            pairs = [address, *rest]
            for at, path in zip(pairs[::2], pairs[1::2], strict=True):
                self.flash[int(at, 16)] = Path(path).read_bytes()


def test_a_board_is_given_what_it_needs_to_reach_hobo(hobo, monkeypatch):
    monkeypatch.setattr(tls, "local_name", lambda: "hobos-mac.local")
    values = settings(load_config(), hobo, bindle=" kitchen ", room="Kitchen", wifi="Home")
    assert values == {
        "layout": 1, "wifi_ssid": "Home", "id": "kitchen", "room": "Kitchen",
        "hobo_url": "wss://hobos-mac.local:8765", "token": TOKEN,
        "ca": (hobo / tls.CA_FILE).read_text()}
    # Every key is one ESP-IDF's NVS takes: 15 characters at most.
    assert all(len(key) <= 15 for key in [*values, "wifi_pass"])


@pytest.mark.parametrize("change, said", [
    (lambda d: (d / "secrets.toml").unlink(), r"no \[server\] token"),
    (lambda d: (d / tls.CA_FILE).unlink(), "There is no"),
])
def test_a_board_is_not_set_up_without_hobos_token_and_certificate(hobo, change, said):
    change(hobo)
    with pytest.raises(SetupError, match=said):
        settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home")


def test_a_board_reaches_hobo_over_wss_only(hobo):
    with pytest.raises(SetupError, match="wss://"):
        settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home",
                 url="ws://192.168.0.30:8765")
    with pytest.raises(SetupError, match="name"):
        settings(load_config(), hobo, bindle=" ", room="", wifi="Home")
    with pytest.raises(SetupError, match="1 to 32 bytes"):
        settings(load_config(), hobo, bindle="kitchen", room="", wifi="x" * 33)


@pytest.mark.parametrize("password", ["", "eight ch", "x" * 63, "0123456789abcdef" * 4])
def test_wifi_passwords_wifi_takes(password):
    assert wifi_password(password) == password


@pytest.mark.parametrize("password", ["seven c", "x" * 64, "x" * 65])
def test_wifi_passwords_wifi_would_refuse(password):
    with pytest.raises(SetupError, match="8 to 63"):
        wifi_password(password)


def test_the_settings_are_made_as_esp_idfs_own_tool_makes_them(hobo, tmp_path):
    values = {**settings(load_config(), hobo, bindle="kitchen", room="Kitchen, by the door",
                         wifi="Home"), "wifi_pass": "not a real one"}
    rows = tmp_path / "settings.csv"
    with rows.open("w", newline="") as f:
        out = csv.writer(f)
        out.writerows([("key", "type", "encoding", "value"), ("bindle", "namespace", "", "")])
        out.writerows((k, "file", "string", hobo / tls.CA_FILE) if k == "ca"  # as it is
                      else (k, "data", "u8" if isinstance(v, int) else "string", v)
                      for k, v in values.items())
    made = tmp_path / "made.bin"
    subprocess.run([sys.executable, "-m", "esp_idf_nvs_partition_gen", "generate", str(rows),
                    str(made), "0x6000"], check=True, capture_output=True)
    assert image(values, 0x6000) == made.read_bytes()


def test_the_settings_go_where_the_boards_partition_table_says():
    assert partition(TABLE, "bindle", NVS) == (0x10000, 0x6000)
    assert partition(TABLE, "chime", UNDEFINED) == (0x16000, 0x3B000)
    with pytest.raises(SetupError, match="flash the bindle's firmware first"):
        partition(_table(("nvs", 1, 2, 0x9000, 0x6000), ("factory", 0, 0, 0x10000, 0x100000)),
                  "bindle", NVS)
    with pytest.raises(SetupError, match="not the bindle's"):
        partition(_table(("bindle", 0, 0, 0x10000, 0x6000)), "bindle", NVS)
    with pytest.raises(SetupError, match="flash the bindle's firmware first"):
        partition(b"\xff" * board.TABLE_SIZE, "bindle", NVS)  # a board with nothing on it


def _wav(path, samples, rate=24000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.asarray(samples, "<i2").tobytes())
    return str(path)


def test_the_chime_is_hobos_two_notes_as_the_python_bindle_plays_them(tmp_path):
    usual = sounds.chime(24000)
    assert chime_image() == CHIME_HEADER.pack(b"CHIM", 24000, len(usual)) + usual
    assert chime_image("none") == CHIME_HEADER.pack(b"CHIM", 24000, 0)
    own = _wav(tmp_path / "own.wav", np.full(800, 1000), rate=8000)  # made to fit the voice's
    assert chime_image(own)[CHIME_HEADER.size:] == np.full(2400, 1000, "<i2").tobytes()
    # The longest a sound of one's own may be fits the partition the firmware is to have.
    longest = _wav(tmp_path / "long.wav", np.zeros(24000 * 8))
    assert len(chime_image(longest)) <= 0x3B000


def test_a_chime_that_cannot_be_played_is_said_so_at_once(tmp_path):
    (tmp_path / "broken.wav").write_text("not a sound")
    for path in (tmp_path / "missing.wav", tmp_path / "broken.wav"):
        with pytest.raises(SetupError, match=f"Cannot chime with {path}"):
            chime_image(str(path))


def test_a_chime_too_long_for_the_board_is_refused(hobo, monkeypatch, tmp_path):
    usb = Board(_table(("bindle", 1, 2, 0x10000, 0x6000), ("chime", 1, 6, 0x16000, 0x1000)))
    monkeypatch.setattr(board, "_esptool", usb.esptool)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "")
    with pytest.raises(SystemExit, match="room for 0.1 s"):
        board.main(["kitchen", "--wifi", "Home"])
    assert list(usb.flash) == [board.TABLE_AT]  # nothing written


def test_a_board_is_set_up_over_usb(hobo, monkeypatch, capsys):
    usb = Board(TABLE)
    monkeypatch.setattr(board, "_esptool", usb.esptool)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "a wifi password")
    board.main(["kitchen", "--room", "Kitchen", "--wifi", "Home", "--port", "/dev/cu.x"])
    written = usb.flash[0x10000]
    assert len(written) == 0x6000 and usb.ports == ["/dev/cu.x", "/dev/cu.x"]
    assert usb.flash[0x16000] == chime_image()
    for value in ("Home", "a wifi password", "kitchen", "Kitchen", TOKEN):
        assert value.encode() + b"\0" in written
    assert "kitchen is set up: it joins Home" in capsys.readouterr().out


def test_a_board_is_not_written_to_when_something_is_wrong(hobo, monkeypatch):
    usb = Board(TABLE)
    monkeypatch.setattr(board, "_esptool", usb.esptool)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "short")
    with pytest.raises(SystemExit, match="8 to 63"):
        board.main(["kitchen", "--wifi", "Home"])
    (hobo / "secrets.toml").unlink()
    asked = []
    monkeypatch.setattr(getpass, "getpass", asked.append)
    with pytest.raises(SystemExit, match="token"):
        board.main(["kitchen", "--wifi", "Home"])
    assert usb.ports == [] and asked == []  # nor the password asked for in vain


def test_the_settings_can_be_written_to_files_the_secrets_for_their_owner_alone(
        hobo, monkeypatch, capsys):
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "")
    out = hobo / "kitchen"
    board.main(["kitchen", "--wifi", "Open network", "--chime", "none", "--out", str(out)])
    written = out / "settings.bin"
    assert len(written.read_bytes()) == board.IMAGE_SIZE and TOKEN.encode() in written.read_bytes()
    assert stat.S_IMODE(written.stat().st_mode) == 0o600
    assert (out / "chime.bin").read_bytes() == chime_image("none")
    assert "delete it once it is on the board" in capsys.readouterr().out


def test_a_note_says_when_hobo_cannot_be_reached_from_a_board(hobo, monkeypatch, capsys):
    (hobo / "config.toml").write_text('[server]\nhost = "127.0.0.1"\n')
    monkeypatch.setattr(board, "_esptool", Board(TABLE).esptool)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "")
    board.main(["kitchen", "--wifi", "Home"])
    assert 'Set host = "0.0.0.0"' in capsys.readouterr().err
