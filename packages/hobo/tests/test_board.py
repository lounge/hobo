import csv
import getpass
import re
import stat
import subprocess
import sys
import wave
from pathlib import Path

import ifaddr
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
from hobo.config import bindle_tokens, load_config
from protocol import sounds

TOKEN = "a-token-for-the-tests-only"
OWN = "the-boards-own-token"  # as config.bindle_token keeps it


@pytest.fixture
def hobo(tmp_path, monkeypatch):
    """Hobo's config folder, as it is once Hobo has listened beyond this machine, on a
    home network of 192.168.0.0/24 and fd00::/64: its authority vouches for those."""
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    (tmp_path / "config.toml").write_text('[server]\nhost = "0.0.0.0"\nport = 8765\n')
    (tmp_path / "secrets.toml").write_text(f'[server]\ntoken = "{TOKEN}"\n')
    adapters = [ifaddr.Adapter("lo0", "lo0", [ifaddr.IP("127.0.0.1", 8, "lo0")]),
                ifaddr.Adapter("en0", "en0", [ifaddr.IP("192.168.0.20", 24, "en0"),
                                              ifaddr.IP(("fd00::5", 0, 0), 64, "en0")])]
    monkeypatch.setattr(tls.ifaddr, "get_adapters", lambda: adapters)
    tls.server_context(tmp_path, ["localhost"])
    return tmp_path


def _own(bindle: str = "kitchen") -> str:
    """The bindle's own token, as Hobo keeps it."""
    return bindle_tokens()[bindle]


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
    """Stands in for a board on USB: its flash, which esptool reads and writes."""

    def __init__(self, table: bytes, size: int = 0x400000):
        self.flash = bytearray(b"\xff" * size)
        self.flash[board.TABLE_AT:board.TABLE_AT + len(table)] = table
        self.ports, self.erased = [], False

    def read(self, at: int, size: int) -> bytes:
        return bytes(self.flash[at:at + size])

    def esptool(self, port, command, *args):
        self.ports.append(port)
        if command == "read-flash":
            address, size, path = args
            Path(path).write_bytes(self.read(int(address, 16), int(size, 16)))
            return
        assert command == "write-flash"
        args = list(args)
        if "--erase-all" in args:
            args.remove("--erase-all")
            self.flash[:], self.erased = b"\xff" * len(self.flash), True
        for at, path in zip(args[::2], args[1::2], strict=True):
            data, at = Path(path).read_bytes(), int(at, 16)
            self.flash[at:at + len(data)] = data


def test_a_board_is_given_what_it_needs_to_reach_hobo(hobo, monkeypatch):
    monkeypatch.setattr(tls, "local_name", lambda: "hobos-mac.local")
    values = settings(load_config(), hobo, bindle=" kitchen ", room="Kitchen", wifi="Home",
                      token=OWN)
    assert values == {
        "layout": 1, "wifi_ssid": "Home", "id": "kitchen", "room": "Kitchen", "lights": 30,
        "hobo_url": "wss://hobos-mac.local:8765", "token": OWN,
        "ca": (hobo / tls.CA_FILE).read_text(),
        "mic_gain": 30, "loopback_gain": 30, "volume": 60, "lights_order": "GRB"}
    # Every key is one ESP-IDF's NVS takes: 15 characters at most.
    assert all(len(key) <= 15 for key in [*values, "wifi_pass"])


def test_a_board_is_never_given_hobos_own_token(hobo):
    # Given none, it was given Hobo's, in the clear for whoever has the board and a cable.
    with pytest.raises(ValueError, match="token of its own"):
        settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home", token="")


@pytest.mark.parametrize("url, said", [
    ("wss://", "no name or address"),
    ("wss://:8765", "no name or address"),
    ("wss://[fd00::1:8765", "no name or address"),
    ("wss://hobo.local:", "no number from 1 to 65535"),
    ("wss://hobo.local:0", "no number from 1 to 65535"),
    ("wss://hobo.local:65536", "no number from 1 to 65535"),
    ("wss://hobo.local:87a5", "no number from 1 to 65535"),
    ("wss://hobo local:8765", "a space"),
    ("wss://hobo.local:8765 ", "a space"),
    ("wss://köket.local:8765", "a letter a board cannot send"),
])
def test_an_address_the_board_could_not_reach_hobo_by_is_refused(hobo, url, said):
    # The board would find out only once set up, and say so by its lights alone.
    with pytest.raises(SetupError, match=said):
        settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home", token=OWN,
                 url=url)


@pytest.mark.parametrize("url", ["wss://hobo.local:8765", "wss://192.168.0.20",
                                 "wss://[fd00::5]:8765/", "wss://[fd00:0::5]:8765",
                                 "wss://hobo.local:443/bindle"])
def test_an_address_the_board_can_reach_hobo_by_is_taken(hobo, monkeypatch, url):
    monkeypatch.setattr(tls, "local_name", lambda: "hobo.local")
    assert settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home", token=OWN,
                    url=url)["hobo_url"] == url


@pytest.mark.parametrize("url, said", [
    ("wss://other-mac.local:8765", "this machine's names and addresses alone"),
    ("wss://192.168.0.30:8765", "this machine's names and addresses alone"),
    ("wss://[fd00::1]:8765", "this machine's names and addresses alone"),
    ("wss://hobo.lan:8765", "this machine's names and addresses alone"),  # the router's
    ("wss://localhost:8765", "the board itself"),
    ("wss://127.0.0.1:8765", "the board itself"),
    ("wss://[::1]:8765", "the board itself"),
])
def test_an_address_of_another_machine_is_refused(hobo, monkeypatch, url, said):
    # Hobo's signer may vouch for each, but its certificate is made for this machine's
    # names and addresses alone: the board would be told only that it is wrong.
    monkeypatch.setattr(tls, "local_name", lambda: "hobo.local")
    with pytest.raises(SetupError, match=said) as refused:
        settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home", token=OWN,
                 url=url)
    assert "wss://hobo.local:8765" in str(refused.value)  # what to give instead


def test_a_name_hobo_listens_on_is_one_its_certificate_is_for(hobo):
    # As the router may name this machine: Hobo's certificate is for it once Hobo listens
    # on it.
    (hobo / "config.toml").write_text('[server]\nhost = "hobo.lan"\nport = 8765\n')
    assert settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home", token=OWN,
                    url="wss://hobo.lan:8765")["hobo_url"] == "wss://hobo.lan:8765"


@pytest.mark.parametrize("url, said", [
    ("wss://hobo.example.com:8765", "not a home name or address"),
    ("wss://8.8.8.8:8765", "not a home name or address"),
    ("wss://10.0.0.20:8765", "made for the networks this machine was on"),
    ("wss://[fd99::1]:8765", "made for the networks this machine was on"),
])
def test_an_address_hobos_certificate_can_never_be_for_is_refused(hobo, url, said):
    # Hobo's signer vouches for no other: the board would be told only that the
    # certificate is wrong, and say so by its lights alone.
    with pytest.raises(SetupError, match=said) as refused:
        settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home", token=OWN,
                 url=url)
    assert "wss://" in str(refused.value)  # what to give instead


def test_an_address_is_not_held_to_an_authority_that_is_not_all_there(hobo, monkeypatch):
    # This machine is on another network than the signer was made for. Hobo makes a new
    # pair when it next starts: what it vouches for is not known yet.
    adapters = [ifaddr.Adapter("en0", "en0", [ifaddr.IP("10.0.0.20", 24, "en0")])]
    monkeypatch.setattr(tls.ifaddr, "get_adapters", lambda: adapters)
    (hobo / tls.SIGNER_FILE).unlink()
    assert settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home", token=OWN,
                    url="wss://10.0.0.20:8765")["hobo_url"] == "wss://10.0.0.20:8765"


@pytest.mark.parametrize("change, said", [
    (lambda d: (d / "secrets.toml").unlink(), r"no \[server\] token"),
    (lambda d: (d / tls.CA_FILE).unlink(), "There is no"),
])
def test_a_board_is_not_set_up_without_hobos_token_and_certificate(hobo, change, said):
    change(hobo)
    with pytest.raises(SetupError, match=said):
        settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home", token=OWN)


def test_a_board_reaches_hobo_over_wss_only(hobo):
    with pytest.raises(SetupError, match="wss://"):
        settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home", token=OWN,
                 url="ws://192.168.0.30:8765")
    with pytest.raises(SetupError, match="name"):
        settings(load_config(), hobo, bindle=" ", room="", wifi="Home", token=OWN)
    with pytest.raises(SetupError, match="1 to 32 bytes"):
        settings(load_config(), hobo, bindle="kitchen", room="", wifi="x" * 33, token=OWN)


def test_a_boards_lights_are_as_bright_as_asked_or_off(hobo, monkeypatch):
    for lights in (0, 100):
        assert settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home",
                        token=OWN, lights=lights)["lights"] == lights
    for lights in (-1, 101):
        with pytest.raises(SetupError, match="0 to 100 percent"):
            settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home",
                     token=OWN, lights=lights)
    usb = Board(TABLE)
    monkeypatch.setattr(board, "_esptool", usb.esptool)
    board.main(["kitchen", "--wifi", "Home", "--open", "--lights", "0"])
    # NVS's u8 entry: namespace, type 0x01, span 1, no chunk, a CRC, its key, its value.
    entry = re.search(rb"\x01\x01\x01\xff.{4}lights\0{10}(.)", usb.read(0x10000, 0x6000),
                      re.DOTALL)
    assert entry.group(1) == b"\0"


def test_a_boards_sound_and_lights_are_tuned_as_asked(hobo, monkeypatch):
    # Tried on the board until it sounds right, each by setting it up again: no firmware.
    tuned = {"mic_gain": 0, "loopback_gain": 37, "volume": 100, "lights_order": "rgb"}
    assert settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home", token=OWN,
                    **tuned).items() >= {**tuned, "lights_order": "RGB"}.items()
    for wrong, said in [({"mic_gain": 38}, "0 to 37 dB"), ({"loopback_gain": -1}, "0 to 37 dB"),
                        ({"volume": 101}, "0 to 100"), ({"lights_order": "RGBW"}, "each once"),
                        ({"lights_order": "RRB"}, "each once")]:
        with pytest.raises(SetupError, match=said):
            settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home", token=OWN,
                     **wrong)
    usb = Board(TABLE)
    monkeypatch.setattr(board, "_esptool", usb.esptool)
    board.main(["kitchen", "--wifi", "Home", "--open", "--mic-gain", "24", "--loopback-gain",
                "18", "--volume", "75", "--lights-order", "RGB"])
    written = usb.read(0x10000, 0x6000)
    for key, value in [(b"mic_gain", 24), (b"loopback_gain", 18), (b"volume", 75)]:
        # NVS's u8 entry: namespace, type 0x01, span 1, no chunk, a CRC, its key, its value.
        entry = re.search(rb"\x01\x01\x01\xff.{4}" + key.ljust(16, b"\0") + b"(.)", written,
                          re.DOTALL)
        assert entry and entry.group(1) == bytes([value]), key
    assert b"lights_order" in written and b"RGB\0" in written


@pytest.mark.parametrize("password", ["", "eight ch", "x" * 63, "0123456789abcdef" * 4])
def test_wifi_passwords_wifi_takes(password):
    assert wifi_password(password) == password


@pytest.mark.parametrize("password", ["seven c", "x" * 64, "x" * 65, "å" * 32])
def test_wifi_passwords_wifi_would_refuse(password):
    with pytest.raises(SetupError, match="8 to 63"):
        wifi_password(password)


def test_the_settings_are_made_as_esp_idfs_own_tool_makes_them(hobo, tmp_path):
    values = {**settings(load_config(), hobo, bindle="kitchen", room="Kitchen, by the door",
                         wifi="Home", token=OWN), "wifi_pass": "not a real one"}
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
    before = bytes(usb.flash)
    monkeypatch.setattr(board, "_esptool", usb.esptool)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "")
    with pytest.raises(SystemExit, match=r"room for 0\.1 s"):
        board.main(["kitchen", "--wifi", "Home"])
    assert usb.flash == before  # nothing written


def test_a_board_is_set_up_over_usb(hobo, monkeypatch, capsys):
    usb = Board(TABLE)
    monkeypatch.setattr(board, "_esptool", usb.esptool)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "a wifi password")
    board.main(["kitchen", "--room", "Kitchen", "--wifi", "Home", "--port", "/dev/cu.x"])
    written = usb.read(0x10000, 0x6000)
    assert usb.ports == ["/dev/cu.x", "/dev/cu.x"] and not usb.erased
    assert usb.read(0x16000, len(chime_image())) == chime_image()
    # Its own token, not Hobo's: a board lost gives away nothing else.
    for value in ("Home", "a wifi password", "kitchen", "Kitchen", _own()):
        assert value.encode() + b"\0" in written
    assert TOKEN.encode() not in written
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
    assert len(written.read_bytes()) == board.IMAGE_SIZE
    assert _own().encode() in written.read_bytes()
    assert stat.S_IMODE(written.stat().st_mode) == 0o600
    assert (out / "chime.bin").read_bytes() == chime_image("none")
    assert "delete it once it is on the board" in capsys.readouterr().out


def test_no_password_is_asked_for_an_open_network(hobo, monkeypatch):
    usb = Board(TABLE)
    monkeypatch.setattr(board, "_esptool", usb.esptool)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: pytest.fail("asked"))
    board.main(["kitchen", "--wifi", "Cafe", "--open"])
    assert b"Cafe\0" in usb.read(0x10000, 0x6000)


def test_a_note_says_when_hobo_cannot_be_reached_from_a_board(hobo, monkeypatch, capsys):
    (hobo / "config.toml").write_text('[server]\nhost = "127.0.0.1"\n')
    monkeypatch.setattr(board, "_esptool", Board(TABLE).esptool)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "")
    board.main(["kitchen", "--wifi", "Home"])
    assert 'Set host = "0.0.0.0"' in capsys.readouterr().err


def _firmware(tmp_path, table=TABLE):
    """The firmware as one file, as `idf.py merge-bin` makes it: the bootloader at 0, the
    partition table, the app, and 0xff between them."""
    flash = bytearray(b"\xff" * 0x60010)
    flash[0:4], flash[0x60000:0x60010] = b"BOOT", b"the bindle's app"
    flash[board.TABLE_AT:board.TABLE_AT + len(table)] = table
    path = tmp_path / "merged-binary.bin"
    path.write_bytes(flash)
    return path


def test_the_firmware_settings_and_chime_go_on_in_one_go(hobo, monkeypatch, capsys):
    usb = Board(b"\xff" * board.TABLE_SIZE)  # Waveshare's demo, say: nothing of ours
    usb.flash[0x200000:0x200004] = b"DEMO"
    monkeypatch.setattr(board, "_esptool", usb.esptool)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "a wifi password")
    board.main(["kitchen", "--wifi", "Home", "--firmware", str(_firmware(hobo))])
    assert usb.ports == [""] and usb.erased  # one write, the board erased first
    assert usb.read(0, 4) == b"BOOT" and usb.read(0x60000, 16) == b"the bindle's app"
    assert usb.read(board.TABLE_AT, len(TABLE)) == TABLE
    assert _own().encode() + b"\0" in usb.read(0x10000, 0x6000)
    assert usb.read(0x16000, len(chime_image())) == chime_image()
    assert usb.read(0x200000, 4) == b"\xff" * 4
    assert "kitchen is set up" in capsys.readouterr().out


def test_the_settings_and_chime_may_lie_beyond_the_firmwares_end(hobo):
    far = _table(("bindle", 1, 2, 0x100000, 0x6000), ("chime", 1, 6, 0x106000, 0x3B000))
    values = {**settings(load_config(), hobo, bindle="kitchen", room="", wifi="Home",
                         token=OWN), "wifi_pass": ""}
    flash = board.flash_image(_firmware(hobo, far).read_bytes(), values, chime_image())
    assert flash[0x60000:0x60010] == b"the bindle's app" and flash[0x60010:0x100000] == (
        b"\xff" * (0x100000 - 0x60010))
    assert flash[0x106000:] == chime_image()


@pytest.mark.parametrize("firmware, said", [
    (lambda d: d / "nothing.bin", "There is no firmware at"),
    (lambda d: _firmware(d, _table(("factory", 0, 0, 0x10000, 0x100000))), "no 'bindle'"),
])
def test_no_board_is_erased_for_firmware_that_will_not_do(hobo, monkeypatch, firmware, said):
    usb = Board(TABLE)
    monkeypatch.setattr(board, "_esptool", usb.esptool)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "")
    with pytest.raises(SystemExit, match=said):
        board.main(["kitchen", "--wifi", "Home", "--firmware", str(firmware(hobo))])
    assert usb.ports == [] and not usb.erased


def test_the_whole_flash_can_be_written_to_a_file(hobo, monkeypatch):
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "")
    out = hobo / "kitchen"
    board.main(["kitchen", "--wifi", "Home", "--firmware", str(_firmware(hobo)),
                "--out", str(out)])
    flash = (out / "flash.bin").read_bytes()
    assert flash[:4] == b"BOOT" and _own().encode() in flash[0x10000:0x16000]
    assert stat.S_IMODE((out / "flash.bin").stat().st_mode) == 0o600


def test_a_board_set_up_again_keeps_its_token_and_a_new_one_shuts_out_the_old(hobo,
                                                                             monkeypatch):
    usb = Board(TABLE)
    monkeypatch.setattr(board, "_esptool", usb.esptool)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "a wifi password")
    board.main(["kitchen", "--wifi", "Home"])
    first = _own()
    board.main(["kitchen", "--wifi", "Another network"])  # its Wi-Fi changed
    assert _own() == first
    board.main(["kitchen", "--wifi", "Home", "--new-token"])  # the board was lost
    assert _own() != first and _own().encode() in usb.read(0x10000, 0x6000)
    assert f'token = "{TOKEN}"' in (hobo / "secrets.toml").read_text()  # Hobo's own stays


@pytest.mark.parametrize("change, said", [
    ({"bindle": "k" * 64}, "name is longer"),
    ({"room": "å" * 32}, "room is longer"),  # 64 bytes
    ({"url": "wss://" + "h" * 244 + ".local"}, "address is longer"),  # 256 bytes
    ({"token": "t" * 256}, "token is longer"),
])
def test_what_the_board_has_no_room_for_is_refused_here(hobo, change, said):
    # The board would say only that its settings could not be read.
    values = {"bindle": "kitchen", "room": "", "wifi": "Home", "token": OWN, **change}
    with pytest.raises(SetupError, match=said):
        settings(load_config(), hobo, **values)


def test_nothing_is_kept_for_a_board_that_cannot_be_set_up(hobo, monkeypatch):
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "a wifi password")
    with pytest.raises(SystemExit, match="longer"):
        board.main(["k" * 64, "--wifi", "Home"])
    assert "bindles" not in (hobo / "secrets.toml").read_text()


@pytest.mark.parametrize("more, password, said", [
    (["--chime", "missing.wav"], "a wifi password", "Cannot chime"),
    (["--firmware", "nothing.bin"], "a wifi password", "There is no firmware"),
    ([], "short", "8 to 63"),
])
def test_a_board_keeps_its_token_when_its_replacement_cannot_be_set_up(
        hobo, monkeypatch, more, password, said):
    # A new token was kept first, and the board still in its room was shut out by a
    # mistake in what came after: a chime, firmware not built, the Wi-Fi password.
    monkeypatch.setattr(board, "_esptool", Board(TABLE).esptool)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "a wifi password")
    board.main(["kitchen", "--wifi", "Home"])
    first = _own()
    monkeypatch.setattr(getpass, "getpass", lambda prompt: password)
    with pytest.raises(SystemExit, match=said):
        board.main(["kitchen", "--wifi", "Home", "--new-token", *more])
    assert _own() == first


def test_the_limits_are_what_the_firmware_has_room_for():
    # board.py and firmware/main/settings.h each say how long a setting may be: a board
    # given one longer than it has room for cannot read its settings, and says only that.
    header = (Path(__file__).parents[3] / "firmware/main/settings.h").read_text()
    room = {name: int(size) - 1  # and a byte for its end
            for name, size in re.findall(r"char (\w+)\[(\d+)\];", header)}
    assert room == board.MOST
    assert f"#define SETTINGS_LAYOUT {board.LAYOUT} " in header
    # And what a board set up before they were settings takes, and the most a gain is.
    assert f"#define SETTINGS_LIGHTS {board.LIGHTS} " in header
    assert f"#define SETTINGS_MIC_GAIN {board.MIC_GAIN} " in header
    assert f"#define SETTINGS_LOOPBACK_GAIN {board.LOOPBACK_GAIN} " in header
    assert f"#define SETTINGS_VOLUME {board.VOLUME} " in header
    assert f'#define SETTINGS_LIGHTS_ORDER "{board.LIGHTS_ORDER}" ' in header
    assert f"#define SETTINGS_GAIN_MOST {board.GAIN_MOST} " in header
