"""A bindle on an ESP32-S3 board: its settings and its chime, written into its flash
over USB by `hobo-board-setup`, with its firmware (`firmware/`) or once that is on it.

The firmware reads them from its partition `bindle` (data, nvs), namespace `bindle`. A
partition of their own, not ESP-IDF's `nvs`, where Wi-Fi keeps its state: setting a board
up again leaves that alone, and nothing the firmware keeps can overwrite these. Where the
firmware's partition table puts it, and how large it is, is read from the board.

    key            type    bytes   value
    layout         u8              1: these keys, as here. A firmware that knows another refuses
    wifi_ssid      string  1-32    the Wi-Fi network
    wifi_pass      string  0-64    its password, empty for an open network
    id             string  1-63    the bindle's name, as `[bindle] id`: `id` in `hello`
    room           string  0-63    its room, as `[bindle] room`; may be empty
    lights         u8      0-100   how bright its ring of lights is, in percent; 0 for off
    hobo_url       string  ..255   Hobo's address, as `[bindle] hobo_url`: wss:// only
    token          string  ..255   the bindle's own token (`[bindles]` in Hobo's secrets.toml)
    ca             string          `hobo-ca.pem`, which Hobo's certificate is checked by
    mic_gain       u8      0-37    the microphones' gain in dB, the ES7210's
    loopback_gain  u8      0-37    its gain in dB of what the speaker plays, for echo cancelling
    volume         u8      0-100   the speaker's volume, the ES8311's, of 100
    lights_order   string  3       the order its lights take their colours in: GRB, RGB...

`lights` came after layout 1, as a key the firmware can go without, and so did the last
four, which a board is tuned by once it is heard (firmware/main/sound.c): a board set up
before them has none, and takes `LIGHTS`, `MIC_GAIN`, `LOOPBACK_GAIN`, `VOLUME` and
`LIGHTS_ORDER` (`SETTINGS_...` in settings.h); a firmware older than them passes them
over. None needs another layout. The ES7210's gains are 0 to 30 dB in steps of 3, then
34.5, 36 and 37.5: one between is taken as a step next to it (esp_codec_dev's `get_db`).

The firmware's `settings_t` (firmware/main/settings.h) has room for each string at its
most, and a byte for its end: `MOST` here, which test_board.py holds the two to. One longer
is refused here, as the board could not read it.

They are in the clear on the board: whoever has it and a cable can read the Wi-Fi
password and the token. So the token is the board's own, not Hobo's: it lets that bindle
in and nothing else, and is taken back by setting up the board that replaces it with
`--new-token`, or by deleting its line under `[bindles]`. ESP-IDF can encrypt them (flash
and NVS encryption), should the firmware come to.

The chime it plays as it starts listening is in a partition of its own, `chime` (data,
undefined), to be played straight from flash: Hobo's two notes as the Python bindle plays
them, a sound of one's own, or none. The sounds Hobo makes itself, a timer's ring and the
chime before a reminder, come from Hobo as audio, and are not here.

    bytes  value
    0-3    b"CHIM"; anything else, as on a board not set up, is no chime
    4-7    its rate, u32 little-endian: 24000, the voice's
    8-11   its length in bytes, u32 little-endian; 0 for none
    12-    16-bit mono PCM, little-endian

A sound of one's own is up to `OWN_SECONDS` long, 240,012 bytes in all, so `chime` is
0x3B000 bytes at least.
"""

from __future__ import annotations

import argparse
import getpass
import io
import ipaddress
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from esp_idf_nvs_partition_gen import nvs_partition_gen as nvs
from protocol import sounds

from . import tls
from .config import Config, bindle_token, bindle_tokens, config_dir, load_config, write_private

PARTITION = "bindle"  # the partition's label, and the settings' namespace in it
LAYOUT = 1
CHIP = "esp32s3"
# Where ESP-IDF keeps the partition table, and the most it can take.
TABLE_AT, TABLE_SIZE = 0x8000, 0xC00
# An entry in it: magic, type, subtype, offset, size, label, flags.
ENTRY = struct.Struct("<2sBBII16sI")
MAGIC, DATA, NVS, UNDEFINED = b"\xaa\x50", 0x01, 0x02, 0x06
# The size of the settings written to a file, where no board says how large its partition is.
IMAGE_SIZE = 0x6000
CHIME = "chime"  # its partition's label
CHIME_HEADER, CHIME_MAGIC = struct.Struct("<4sII"), b"CHIM"  # magic, rate, length
CHIME_RATE = 24000  # the voice's, as the Python bindle plays it (`bindle.client`)
# The firmware as one file, from the board's first byte, as `idf.py merge-bin` makes it.
FIRMWARE = Path("firmware/build/merged-binary.bin")
LIGHTS = 30  # percent: seen across a lit room, and not glaring in a dark one
# A board's sound as Waveshare's demo starts it, until it is heard (roadmap.md): the gains
# in dB, of the microphones and the loopback alike, and the speaker's volume of 100.
MIC_GAIN, LOOPBACK_GAIN, VOLUME = 30, 30, 60
GAIN_MOST = 37  # the ES7210's 37.5 dB, in whole decibels
LIGHTS_ORDER = "GRB"  # as the LEDs' datasheet has it; Waveshare's demo sends RGB
# The most bytes each string may have: what the firmware's settings_t has room for.
MOST = {"wifi_ssid": 32, "wifi_pass": 64, "id": 63, "room": 63, "hobo_url": 255, "token": 255,
        "lights_order": 3}


class SetupError(Exception):
    """Something the person setting up a board must put right: said as it is."""


def settings(cfg: Config, directory: Path, *, bindle: str, room: str, wifi: str, token: str,
             url: str = "", lights: int = LIGHTS, mic_gain: int = MIC_GAIN,
             loopback_gain: int = LOOPBACK_GAIN, volume: int = VOLUME,
             lights_order: str = LIGHTS_ORDER) -> dict[str, str | int]:
    """A board's settings but the Wi-Fi password, from Hobo's own: the bindle's own
    `token`, Hobo's certificate authority, and its address on the home network, unless
    `url` says otherwise. Checked before the password is asked for.

    The token is never Hobo's own, which once stood in when none was given: on the board
    it is in the clear, for whoever has the board and a cable to read."""
    if not token:
        raise ValueError("a board is given a token of its own (config.bindle_token)")
    if not bindle.strip():
        raise SetupError("The bindle needs a name.")
    if not 1 <= len(wifi.encode()) <= MOST["wifi_ssid"]:
        raise SetupError(f"A Wi-Fi network's name is 1 to {MOST['wifi_ssid']} bytes.")
    if not 0 <= lights <= 100:
        raise SetupError("The lights are 0 to 100 percent bright: 0 turns them off.")
    if not (0 <= mic_gain <= GAIN_MOST and 0 <= loopback_gain <= GAIN_MOST):
        raise SetupError(f"A gain is 0 to {GAIN_MOST} dB.")
    if not 0 <= volume <= 100:
        raise SetupError("The speaker's volume is 0 to 100.")
    lights_order = lights_order.upper()
    if sorted(lights_order) != sorted(LIGHTS_ORDER):
        raise SetupError("The lights' colour order is R, G and B, each once, such as GRB "
                         "or RGB.")
    if not cfg.server.token:
        raise SetupError("Hobo has no [server] token. Set one in config/secrets.toml "
                         "first: see the README, Hobo on the network.")
    ca = directory / tls.CA_FILE
    if not ca.exists():
        raise SetupError(f"There is no {ca} yet. Hobo makes it the first time it listens "
                         "beyond this machine: set [server] host = \"0.0.0.0\" and start it.")
    usual = f"wss://{tls.local_name()}:{cfg.server.port}"
    url = url or usual
    if not url.startswith("wss://"):
        raise SetupError("A board reaches Hobo over wss:// only, or it would send the token "
                         "for anyone on the network to read.")
    _usable(url, usual)
    _vouched(directory, urlsplit(url).hostname or "", usual)
    values = {"layout": LAYOUT, "wifi_ssid": wifi, "id": bindle.strip(), "room": room.strip(),
              "lights": lights, "hobo_url": url, "token": token, "ca": ca.read_text(),
              "mic_gain": mic_gain, "loopback_gain": loopback_gain, "volume": volume,
              "lights_order": lights_order}
    for key, what in (("id", "The bindle's name"), ("room", "Its room"),
                      ("hobo_url", "Hobo's address"), ("token", "The token")):
        if len(str(values[key]).encode()) > MOST[key]:
            raise SetupError(f"{what} is longer than the board has room for: "
                             f"{MOST[key]} bytes at most.")
    _this_machines(cfg, urlsplit(url).hostname or "", usual)
    return values


def _usable(url: str, example: str) -> None:
    """Raises unless the board can reach Hobo at `url`, a wss:// address: one it cannot
    would only be found out on the board, which can say so by its lights alone."""
    if not (url.isascii() and url.isprintable()) or " " in url:
        raise SetupError(f"Hobo's address {url!r} has a space, or a letter a board cannot "
                         f"send, in it: give it as {example}.")
    try:
        parts = urlsplit(url)
    except ValueError:  # a "[" without its "]"
        parts = None
    if parts is None or not parts.hostname:
        raise SetupError(f"Hobo's address {url!r} has no name or address of a machine in "
                         f"it: give it as {example}.")
    try:
        port = parts.port
    except ValueError:  # not a number, or above 65535
        port = 0
    if port == 0 or parts.netloc.endswith(":"):
        raise SetupError(f"Hobo's address {url!r} has a port that is no number from 1 to "
                         f"65535: give it as {example}.")


def _vouched(directory: Path, host: str, example: str) -> None:
    """Raises unless Hobo's certificate can be for `host`: its signer vouches for home
    names alone, and the addresses of the networks this machine was on when it was made
    (`tls`). The board would be told only that the certificate is wrong. Not checked while
    there is no signer to tell by: Hobo makes one as it next starts."""
    if tls.vouches_for(directory, host) is not False:
        return
    if not tls.home_name(host):
        raise SetupError(f"{host} is not a home name or address ("
                         f"{', '.join('.' + d for d in tls.HOME_DOMAINS)}), which alone "
                         f"Hobo's certificate may be for: give Hobo's address as {example}, "
                         "or by its address on the home network.")
    raise SetupError(f"Hobo's certificate cannot be for {host}: its authority was made for "
                     f"the networks this machine was on then. Give Hobo's address as "
                     f"{example}, or make a new authority (move {tls.CA_FILE} and "
                     f"{tls.SIGNER_FILE} out of {directory}, and start Hobo) and give it to "
                     "every device.")


def _this_machines(cfg: Config, host: str, example: str) -> None:
    """Raises unless Hobo's certificate is made for `host`, as it is at each start for this
    machine's own names and addresses alone, and the hosts it listens on
    (`tls.machine_names`): not for another machine's, though its signer may vouch for those,
    nor for a name of this machine's that only the router knows. The board would be told only
    that the certificate is wrong. Nor may it be `localhost` or a loopback address, which to
    a board is the board itself."""
    if _loopback(host):
        raise SetupError(f"To a board, {host} is the board itself: give Hobo's address as "
                         f"{example}.")
    names = [n for n in tls.machine_names(*tls.listened_on(cfg.server)) if not _loopback(n)]
    if _same(host) not in {_same(n) for n in names}:
        raise SetupError(f"Hobo's certificate is for this machine's names and addresses alone "
                         f"({', '.join(names)}), and {host} is none of them: give Hobo's "
                         f"address as {example}.")


def _same(name: str) -> str:
    """`name` as it compares: an address however it is written, a name in any case."""
    try:
        return str(ipaddress.ip_address(name))
    except ValueError:
        return name.lower()


def _loopback(name: str) -> bool:
    """Whether `name` is, to whoever looks it up, that machine itself."""
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        name = name.lower()
        return name == "localhost" or name.endswith(".localhost")


def wifi_password(password: str) -> str:
    """The password, if Wi-Fi would take it: a WPA passphrase, a key given whole as 64 hex
    digits, or none, for an open network. Counted in bytes, as Wi-Fi counts them: "å" is
    two."""
    size = len(password.encode())
    key = size == 64 and all(c in "0123456789abcdefABCDEF" for c in password)
    if password and not (8 <= size <= 63 or key):
        raise SetupError("A Wi-Fi password is 8 to 63 bytes (or none, for an open "
                         "network): a letter such as å takes two.")
    return password


def image(values: dict[str, str | int], size: int) -> bytes:
    """The NVS partition that holds `values`, `size` bytes, as ESP-IDF's own tool makes it.
    Made in memory: the Wi-Fi password and the token are written to no file here."""
    out = io.BytesIO()
    pages, read_only = nvs.check_size(hex(size))  # less one page, which NVS keeps free
    store = nvs.nvs_open(out, pages, version=nvs.Page.VERSION2, read_only=read_only)
    nvs.write_entry(store, PARTITION, "namespace", "", "")
    for key, value in values.items():
        nvs.write_entry(store, key, "data", "u8" if isinstance(value, int) else "string",
                        str(value))
    nvs.nvs_close(store)
    return out.getvalue()


def chime_image(sound: str = "") -> bytes:
    """The chime's partition: Hobo's two notes, the WAV file `sound`, or none for "none"."""
    if sound == "none":
        pcm = b""
    elif sound:
        try:
            pcm = sounds.own(sound, CHIME_RATE)
        except ValueError as e:
            raise SetupError(f"Cannot chime with {sound}: {e}.") from None
    else:
        pcm = sounds.chime(CHIME_RATE)
    return CHIME_HEADER.pack(CHIME_MAGIC, CHIME_RATE, len(pcm)) + pcm


def partition(table: bytes, label: str, subtype: int) -> tuple[int, int]:
    """Where the data partition `label` is in a board's flash, and its size, from its
    partition table as read from the board."""
    for at in range(0, len(table) - ENTRY.size + 1, ENTRY.size):
        magic, kind, found, offset, size, name, _ = ENTRY.unpack_from(table, at)
        if magic != MAGIC:
            break  # the checksum entry, or the end
        if name.rstrip(b"\0").decode(errors="replace") == label:
            if (kind, found) != (DATA, subtype):
                raise SetupError(f"The board's {label!r} partition is not the bindle's: "
                                 "flash the bindle's firmware first, then set it up.")
            return offset, size
    raise SetupError(f"The board has no {label!r} partition: flash the bindle's firmware "
                     "first, then set it up.")


def _esptool(port: str, *args: str) -> None:
    """Run esptool on the board, showing what it says. The port is found by itself if
    none is given."""
    command = [sys.executable, "-m", "esptool", "--chip", CHIP]
    if port:
        command += ["--port", port]
    if subprocess.run([*command, *args], check=False).returncode:
        raise SetupError("esptool could not reach the board. Is it plugged in? If it still "
                         "cannot, hold BOOT while plugging it in, and try again.")


def _placed(table: bytes, values: dict[str, str | int],
            chime: bytes) -> list[tuple[int, bytes]]:
    """The settings and the chime, each with where `table` puts it."""
    settings_at, settings_size = partition(table, PARTITION, NVS)
    chime_at, chime_size = partition(table, CHIME, UNDEFINED)
    if len(chime) > chime_size:
        raise SetupError(f"The chime is too long for the board, which has room for "
                         f"{(chime_size - CHIME_HEADER.size) / 2 / CHIME_RATE:.1f} s.")
    return [(settings_at, image(values, settings_size)), (chime_at, chime)]


def flash_image(firmware: bytes, values: dict[str, str | int], chime: bytes) -> bytes:
    """The board's flash from its first byte: the firmware as one file, with the settings
    and the chime where its own partition table puts them."""
    flash = bytearray(firmware)
    for at, data in _placed(firmware[TABLE_AT:TABLE_AT + TABLE_SIZE], values, chime):
        flash.extend(b"\xff" * (at + len(data) - len(flash)))  # nothing, if it is long enough
        flash[at:at + len(data)] = data
    return bytes(flash)


def _to_board(values: dict[str, str | int], chime: bytes, port: str,
              firmware: bytes | None = None) -> None:
    with tempfile.TemporaryDirectory() as scratch:  # its owner's alone
        if firmware is not None:
            whole = Path(scratch) / "flash.bin"
            whole.write_bytes(flash_image(firmware, values, chime))
            # Erased first, the whole of it: nothing that was on it before (Waveshare's
            # demo, an older firmware's state) is left for this one to trip on.
            _esptool(port, "write-flash", "--erase-all", "0x0", str(whole))
            return
        table = Path(scratch) / "table.bin"
        _esptool(port, "read-flash", hex(TABLE_AT), hex(TABLE_SIZE), str(table))
        writes = []
        for at, data in _placed(table.read_bytes(), values, chime):
            written = Path(scratch) / f"{at:x}.bin"
            written.write_bytes(data)
            writes += [hex(at), str(written)]
        _esptool(port, "write-flash", *writes)


def _firmware(path: Path) -> bytes:
    if not path.is_file():
        raise SetupError(f"There is no firmware at {path}. Build it first: see "
                         "firmware/README.md.")
    return path.read_bytes()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        prog="hobo-board-setup",
        description="Write a bindle's settings into an ESP32-S3 board over USB, once its "
                    "firmware is on it: the Wi-Fi it joins, its name and room, what it "
                    "needs to reach Hobo (its address, token and certificate), the "
                    "chime it listens with, how bright its lights are, and its sound as "
                    "it is tuned. The Wi-Fi password is asked for.")
    p.add_argument("id", help="the bindle's name; each needs its own")
    p.add_argument("--room", default="",
                   help="its room, as [bindle] room; Hobo's [rooms] can put it in another")
    p.add_argument("--wifi", required=True, metavar="NETWORK", help="the Wi-Fi it joins")
    p.add_argument("--open", action="store_true",
                   help="the Wi-Fi has no password: none is asked for")
    p.add_argument("--hobo-url", default="",
                   help="Hobo's address (default: wss://<this machine>.local:<[server] port>)")
    p.add_argument("--port", default="",
                   help="the board's serial port, such as /dev/cu.usbmodem1101 (default: "
                        "the one esptool finds)")
    p.add_argument("--lights", type=int, default=LIGHTS, metavar="PERCENT",
                   help="how bright its ring of lights is, 0 to 100; 0 for off "
                        f"(default: {LIGHTS})")
    p.add_argument("--lights-order", default=LIGHTS_ORDER, metavar="ORDER",
                   help="the order its lights take their colours in, should cyan show as "
                        f"magenta: RGB or GRB (default: {LIGHTS_ORDER})")
    p.add_argument("--mic-gain", type=int, default=MIC_GAIN, metavar="DB",
                   help=f"its microphones' gain, 0 to {GAIN_MOST}: less if the log says "
                        f"they clipped (default: {MIC_GAIN})")
    p.add_argument("--loopback-gain", type=int, default=LOOPBACK_GAIN, metavar="DB",
                   help="its gain of what the speaker plays, which echo cancelling takes "
                        f"out of what it hears, 0 to {GAIN_MOST}: less if the log says it "
                        f"clipped (default: {LOOPBACK_GAIN})")
    p.add_argument("--volume", type=int, default=VOLUME,
                   help=f"its speaker's volume, 0 to 100 (default: {VOLUME})")
    p.add_argument("--chime", default="", metavar="WAV",
                   help="a 16-bit WAV file to chime with as it listens, or none (default: "
                        "Hobo's two notes)")
    p.add_argument("--firmware", type=Path, nargs="?", const=FIRMWARE, metavar="FILE",
                   help="flash the bindle's firmware too, erasing the board first: all of "
                        f"it in one go (default: {FIRMWARE}, as it is built)")
    p.add_argument("--new-token", action="store_true",
                   help="give the bindle a new token of its own, as for a board that "
                        "replaces one lost: the old one no longer lets anything in")
    p.add_argument("--out", type=Path, metavar="FOLDER",
                   help="write them into this folder instead, to flash yourself: "
                        f"settings.bin into the {PARTITION!r} partition, chime.bin into "
                        f"{CHIME!r}; with --firmware, flash.bin, the whole flash from 0x0")
    args = p.parse_args(argv)
    cfg = load_config()
    if not tls.beyond_this_machine(cfg.server.host):
        print(f"Note: Hobo listens on this machine only ([server] host = "
              f"\"{cfg.server.host}\"). Set host = \"0.0.0.0\" and restart it, or the board "
              "cannot reach it.", file=sys.stderr)
    try:
        # All that can be found wrong here is found before a token is kept for the board,
        # or a new one shuts out the board that has the old: a setting the board has no
        # room for, a chime that cannot be played, firmware not built or not the bindle's,
        # the password not given. Checked with the token the board keeps; a new one, 32
        # characters, always has room.
        bindle = args.id.strip()
        kept = "" if args.new_token else bindle_tokens().get(bindle, "")
        checked = settings(cfg, config_dir(), bindle=bindle, room=args.room, wifi=args.wifi,
                           url=args.hobo_url, lights=args.lights, token=kept or "a new one",
                           mic_gain=args.mic_gain, loopback_gain=args.loopback_gain,
                           volume=args.volume, lights_order=args.lights_order)
        chime = chime_image(args.chime)
        firmware = _firmware(args.firmware) if args.firmware else None
        if firmware is not None:  # its partitions, and room in them for the chime
            _placed(firmware[TABLE_AT:TABLE_AT + TABLE_SIZE], checked, chime)
        password = "" if args.open else wifi_password(
            getpass.getpass(f"Password for {args.wifi} (empty for an open network): "))
        # Kept before the board is written: a board with a token Hobo does not know would
        # be turned away, and stop. Without --firmware the board's own partition table is
        # read only after this: a board esptool cannot reach, or with no room for the
        # chime, is found out with the token kept.
        values = {**checked, "token": bindle_token(bindle, new=args.new_token),
                  "wifi_pass": password}
        if args.out and firmware is not None:
            written = args.out / "flash.bin"
            write_private(written, "")  # owner-only before the secrets go in
            written.write_bytes(flash_image(firmware, values, chime))
            print(f"Wrote {written}, to flash at 0x0. It holds the Wi-Fi password and the "
                  "token: delete it once it is on the board.")
            return
        if args.out:
            written = args.out / "settings.bin"
            write_private(written, "")
            written.write_bytes(image(values, IMAGE_SIZE))
            (args.out / "chime.bin").write_bytes(chime)
            print(f"Wrote settings.bin and chime.bin into {args.out}. settings.bin holds the "
                  "Wi-Fi password and the token: delete it once it is on the board.")
            return
        _to_board(values, chime, args.port, firmware)
    except SetupError as e:
        sys.exit(str(e))
    print(f"{values['id']} is set up: it joins {args.wifi} and reaches Hobo at "
          f"{values['hobo_url']}.")
