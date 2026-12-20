"""The firmware under ESP-IDF's QEMU, as far as it goes without the board: its settings and
chime, the link to Hobo over TLS, and its turns, with stand-ins for the microphone, the
speaker and the wake word. QEMU has Ethernet in place of Wi-Fi. From the repo root, with
Hobo listening beyond this machine (`[server] host = "0.0.0.0"`):

    uv run firmware/qemu.py qemu-bindle

The arguments are hobo-board-setup's, but --wifi, --open and --firmware. Hobo is on this
machine unless --hobo-url says otherwise, and is reached by this machine's address on the
network (`hobo_url`). Typed on its
console, `wake` is the wake word and the recorded command, `say` the command alone
(`main/stand_in.c`). Ctrl-A, then X, ends it. `tests/test_firmware.py` runs the firmware
the same way, against a Hobo of its own.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import socket
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
IDF = Path(os.environ.get("IDF_PATH", Path.home() / "esp" / "esp-idf-v5.5.7"))
TOOLS = Path(os.environ.get("IDF_TOOLS_PATH", Path.home() / ".espressif"))
BUILD = HERE / "build-qemu"
FLASH_SIZE = 16 * 2**20  # the board's, which QEMU takes whole
# The chip's efuses as ESP-IDF's own `idf.py qemu` gives them, read from ESP-IDF.
EFUSE = ("import sys; sys.path.insert(0, sys.argv[1]); "
         "from idf_py_actions.qemu_ext import QEMU_TARGETS; "
         "print(QEMU_TARGETS['esp32s3'].default_efuse.hex())")


def missing() -> str:
    """What is missing to run the firmware under QEMU, as what to install; empty if
    nothing. Looked for without loading ESP-IDF's environment, which takes a second."""
    if not (IDF / "export.sh").is_file():
        return f"no ESP-IDF at {IDF}: see firmware/README.md"
    if not list(TOOLS.glob("tools/qemu-xtensa/*/qemu/bin/qemu-system-xtensa")):
        return "no QEMU for the ESP32-S3: see firmware/README.md"
    return ""


def idf(command: str) -> str:
    """`command`'s output, run in the firmware's folder in ESP-IDF's environment."""
    # ESP-IDF takes the first python3 there is for the one it was installed with, and
    # under `uv run` that is the workspace's, which it has no environment for. Its
    # export.sh says so but ends well all the same: hence the look for idf.py after it.
    env = dict(os.environ)
    if venv := env.pop("VIRTUAL_ENV", ""):
        env["PATH"] = os.pathsep.join(p for p in env["PATH"].split(os.pathsep)
                                      if not p.startswith(venv))
    done = subprocess.run(
        ["bash", "-c", f'. "{IDF}/export.sh" >&2 && command -v idf.py > /dev/null && {command}'],
        cwd=HERE, env=env, capture_output=True, text=True, check=False)
    if done.returncode:
        raise RuntimeError(f"{command} failed:\n{done.stdout[-4000:]}{done.stderr[-4000:]}")
    return done.stdout


def build() -> Path:
    """The firmware built for QEMU (`sdkconfig.qemu`), as one file from address 0."""
    # ESP-IDF keeps what a generated sdkconfig says over a default changed since: this one
    # is made afresh then, as nothing but this builds with it.
    made = BUILD / "sdkconfig"
    sources = [HERE / "sdkconfig.defaults", HERE / "sdkconfig.qemu",
               HERE / "main" / "Kconfig.projbuild"]
    if made.exists() and made.stat().st_mtime < max(p.stat().st_mtime for p in sources):
        made.unlink()
    idf("idf.py -B build-qemu -D SDKCONFIG=build-qemu/sdkconfig "
        "-D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.qemu' build merge-bin")
    return BUILD / "merged-binary.bin"


@cache
def _qemu() -> tuple[str, bytes]:
    qemu, efuse = idf(f'command -v qemu-system-xtensa && python -c "{EFUSE}" '
                      '"$IDF_PATH/tools"').split()
    return qemu, bytes.fromhex(efuse)


def machine(flash: bytes, folder: Path) -> list[str]:
    """QEMU's command line for a board with `flash` on it, from its first byte. Its files
    go in `folder`, which is to be its owner's alone: the flash holds the token."""
    qemu, efuse = _qemu()
    (folder / "flash.bin").write_bytes(flash + b"\xff" * (FLASH_SIZE - len(flash)))
    (folder / "efuse.bin").write_bytes(efuse)
    # The board's 8 MB of PSRAM, quad where the board's is octal: the start of an octal
    # one never returns under this QEMU (sdkconfig.qemu).
    return [qemu, "-M", "esp32s3", "-m", "8M", "-nographic",
            "-drive", f"file={folder / 'flash.bin'},if=mtd,format=raw",
            "-drive", f"file={folder / 'efuse.bin'},if=none,format=raw,id=efuse",
            "-global", "driver=nvram.esp32s3.efuse,property=drive,value=efuse",
            "-global", "driver=timer.esp32s3.timg,property=wdt_disable,value=true",
            "-nic", "user,model=open_eth"]


def hobo_url(url: str, port: int, address: str) -> str:
    """Hobo's address as a board under QEMU reaches it: `url`, or by default Hobo on this
    machine at `port`, with a name this machine goes by swapped for `address`, its address
    on the network. To the board, 127.0.0.1 and localhost are the board itself, and QEMU's
    network looks up no .local name: it has no mDNS."""
    from hobo import tls

    if not url:
        return f"wss://{address}:{port}"
    parts = urlsplit(url)
    if parts.hostname not in {*tls.LOCAL, tls.local_name(), socket.gethostname().lower()}:
        return url
    return parts._replace(netloc=f"{address}:{parts.port or port}").geturl()


def this_machine() -> str:
    """This machine's address on the network: one Hobo's certificate covers, as it covers
    all it had when Hobo started, and that QEMU's network reaches it by."""
    from hobo import tls

    for name in tls.machine_names():
        try:
            address = ipaddress.ip_address(name)
        except ValueError:
            continue
        if address.version == 4 and not address.is_loopback and not address.is_link_local:
            return name
    sys.exit("This machine is on no network, so a board under QEMU cannot reach Hobo here. "
             "Join one, or give --hobo-url for a Hobo elsewhere.")


def main() -> None:
    from hobo import board  # the workspace's, as `uv run` gives it
    from hobo.config import load_config

    if why := missing():
        sys.exit(f"Cannot run the firmware: {why}.")
    given = argparse.ArgumentParser(add_help=False)  # --help is hobo-board-setup's
    given.add_argument("--hobo-url", default="")
    args, rest = given.parse_known_args()
    url = hobo_url(args.hobo_url, load_config().server.port, this_machine())
    if url != args.hobo_url:
        print(f"Hobo is at {url}, this machine's address on the network: to a board under "
              "QEMU, 127.0.0.1 is the board itself, and it cannot look up .local names.",
              file=sys.stderr)
    firmware = build()
    with tempfile.TemporaryDirectory() as folder:  # its owner's alone, and gone with QEMU
        board.main([*rest, "--hobo-url", url, "--wifi", "QEMU's Ethernet", "--open",
                    "--firmware", str(firmware), "--out", folder])
        flash = (Path(folder) / "flash.bin").read_bytes()
        subprocess.run(machine(flash, Path(folder)), check=False)


if __name__ == "__main__":
    main()
