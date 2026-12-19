"""The firmware under ESP-IDF's QEMU, against Hobo's own server over TLS, with stand-ins
for the speech models and the LLM: for the board, what `test_bindle_with_hobo.py` is for
the Python bindle. A change to the protocol, or to what Hobo asks of a bindle, that the
firmware does not follow fails here rather than on a board.

Skipped without ESP-IDF and its QEMU (`firmware/README.md`). It builds the firmware first,
which takes minutes the first time and a second or two after."""

import asyncio
import logging
import re
import sys
from pathlib import Path
from subprocess import DEVNULL, PIPE, STDOUT
from types import SimpleNamespace as NS

import pytest
from hobo import board, tls
from hobo.config import Config
from hobo.llm import Turn
from hobo.pipeline import Engine
from hobo.server import listen
from hobo.vad import Endpointer
from protocol import MIC_FRAME_SAMPLES

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import qemu  # firmware/qemu.py, beside the firmware it runs

pytestmark = pytest.mark.skipif(bool(qemu.missing()), reason=qemu.missing())

COMMAND = (qemu.HERE / "main" / "command.pcm").read_bytes()
SILENCE = bytes(MIC_FRAME_SAMPLES * 2)
VOICE = b"\x01\x00" * 2400  # what the stand-in for the voice says for any sentence: 0.1 s
TOKEN = "the test Hobo's token"
COLOURS = re.compile(r"\x1b\[[0-9;]*m")
# QEMU's network reaches this machine's 127.0.0.1 at 10.0.2.2, so Hobo listens on this
# machine alone, with a certificate for that address.
HOBO_AT = "10.0.2.2"


class Assistant:
    def __init__(self):
        self.asked = []

    async def ask(self, text, on_text=None):
        self.asked.append(text)
        on_text("Done.")
        return Turn(reply="Done.")


@pytest.fixture(scope="module")
def firmware():
    return qemu.build().read_bytes()


async def _board(flash: bytes, folder: Path, until: str, seconds: float = 60) -> str:
    """A board's log, from its start until a line with `until` in it."""
    folder.mkdir()
    run = await asyncio.create_subprocess_exec(*qemu.machine(flash, folder), stdin=DEVNULL,
                                               stdout=PIPE, stderr=STDOUT)
    lines = []
    try:
        async with asyncio.timeout(seconds):
            while line := await run.stdout.readline():
                lines.append(COLOURS.sub("", line.decode(errors="replace")))
                if until in lines[-1]:
                    break
    except TimeoutError:
        pass  # what it said so far is what the test fails with
    finally:
        run.terminate()
        await run.wait()
    return "".join(lines)


async def test_a_board_takes_a_turn_and_one_that_should_not_be_let_in_is_not(
        firmware, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    cfg = Config()
    cfg.server.token = TOKEN
    heard, assistant = [], Assistant()

    def transcribe(pcm):
        heard.append(pcm)
        return "what time is it"

    engine = Engine(
        cfg=cfg,
        stt=NS(transcribe=transcribe),
        tts=NS(sample_rate=24000, synthesize=lambda text: VOICE),
        # Hobo's own end-of-speech logic, told what is speech by the frames' content.
        new_endpointer=lambda: Endpointer(cfg.vad, lambda chunk: float(any(chunk)),
                                          len(SILENCE)),
        new_assistant=lambda: assistant,
    )
    hobo, stranger = tmp_path / "hobo", tmp_path / "stranger"
    hobo.mkdir()
    stranger.mkdir()
    secure = tls.server_context(hobo, [HOBO_AT])
    tls.server_context(stranger, [HOBO_AT])  # an authority of its own, not Hobo's

    async with listen(engine, "127.0.0.1", 0, secure) as server:
        url = f"wss://{HOBO_AT}:{server.sockets[0].getsockname()[1]}"

        def flash(name: str, authority: Path, token: str) -> bytes:
            settings = Config()
            settings.server.token = token
            values = board.settings(settings, authority, bindle=name, room="Kitchen",
                                    wifi="QEMU's Ethernet", url=url)
            values["wifi_pass"] = ""
            return board.flash_image(firmware, values, board.chime_image())

        took_a_turn, wrong_token, wrong_authority = await asyncio.gather(
            _board(flash("qemu-turn", hobo, TOKEN), tmp_path / "turn", "after the command"),
            _board(flash("qemu-token", hobo, "not Hobo's token"), tmp_path / "token",
                   "turned away"),
            _board(flash("qemu-authority", stranger, TOKEN), tmp_path / "authority",
                   "vouches for"))

    # Its hello carried its name and room, and Hobo let it in.
    assert "[qemu-turn] connected, in Kitchen" in caplog.text, took_a_turn
    # The command reached Hobo whole and in order, frame by frame, and Hobo heard it out.
    assert len(heard) == 1 and COMMAND in heard[0], took_a_turn
    assert assistant.asked == ["what time is it"]
    # And the board had Hobo's every message for the turn.
    assert "link: heard: what time is it" in took_a_turn
    assert "link: a reply of 0.1 s at 24000 Hz" in took_a_turn
    assert re.search(r"after the command: listening_end at \d+ ms, the reply at \d+ ms",
                     took_a_turn)

    # A wrong token: Hobo said so, and the board stopped, as the Python bindle does.
    assert "link: Hobo: not authorized" in wrong_token
    assert "link: turned away" in wrong_token
    # Another authority: the board would not connect, so Hobo never had its hello.
    assert "is not one its hobo-ca.pem vouches for" in wrong_authority
    assert "connected to wss://" not in wrong_authority
    assert "[qemu-token] connected" not in caplog.text
    assert "[qemu-authority]" not in caplog.text
