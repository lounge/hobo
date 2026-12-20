"""The firmware under ESP-IDF's QEMU, against Hobo's own server over TLS, with stand-ins
for the speech models and the LLM: for the board, what `test_bindle_with_hobo.py` is for
the Python bindle. A change to the protocol, or to what Hobo asks of a bindle, that the
firmware does not follow fails here rather than on a board.

Each board is typed on as its stand-in microphone hears it (`main/stand_in.c`): `wake` is the
wake word and the recorded command, `say` the command alone. Its log says what it did. The
boards of a test run side by side, each against a Hobo of its own.

Skipped without ESP-IDF and its QEMU (`firmware/README.md`). It builds the firmware first,
which takes minutes the first time and a second or two after."""

import asyncio
import logging
import re
import socket
import sys
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from subprocess import PIPE, STDOUT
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
LONG = b"\x01\x00" * 24000 * 3  # or, for a reply to talk over, 3 s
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


class Board:
    """A board under QEMU: its log, read as far as a test has looked for something in it,
    and its console, to type on."""

    def __init__(self, run):
        self.run, self.lines = run, []

    @property
    def log(self) -> str:
        return "".join(self.lines)

    async def until(self, text: str, seconds: float = 30) -> str:
        """The next line of the log with `text` in it, after any found before."""
        try:
            async with asyncio.timeout(seconds):
                while line := await self.run.stdout.readline():
                    self.lines.append(COLOURS.sub("", line.decode(errors="replace")))
                    if text in self.lines[-1]:
                        return self.lines[-1]
        except TimeoutError:
            pass
        raise AssertionError(f"the board never said {text!r}:\n{self.log}")

    async def type(self, line: str) -> None:
        self.run.stdin.write(f"{line}\r".encode())
        await self.run.stdin.drain()

    def since(self, text: str) -> str:
        """What the log says from the last line with `text` in it."""
        start = max(i for i, line in enumerate(self.lines) if text in line)
        return "".join(self.lines[start:])

    def between(self, first: str, last: str) -> str:
        """What the log says from the line with `first` to the next with `last`."""
        start = next(i for i, line in enumerate(self.lines) if first in line)
        end = next(i for i in range(start, len(self.lines)) if last in self.lines[i])
        return "".join(self.lines[start:end + 1])


@pytest.fixture(scope="module")
def firmware():
    return qemu.build().read_bytes()


@pytest.fixture
def authority(tmp_path):
    """The folder of Hobo's certificate authority, and its context for TLS."""
    folder = tmp_path / "hobo"
    folder.mkdir()
    return NS(folder=folder, tls=tls.server_context(folder, [HOBO_AT]))


def _flash(firmware: bytes, name: str, authority: Path, url: str, token: str = TOKEN) -> bytes:
    settings = Config()
    settings.server.token = token
    values = board.settings(settings, authority, bindle=name, room="Kitchen",
                            wifi="QEMU's Ethernet", url=url)
    values["wifi_pass"] = ""
    return board.flash_image(firmware, values, board.chime_image())


@asynccontextmanager
async def _board(flash: bytes, folder: Path):
    folder.mkdir()
    run = await asyncio.create_subprocess_exec(*qemu.machine(flash, folder), stdin=PIPE,
                                               stdout=PIPE, stderr=STDOUT)
    try:
        yield Board(run)
    finally:
        run.kill()  # it has nothing to save, and a board stuck at startup ignores less
        await run.wait()


def _hobo(hears=("",), voice=VOICE, **conversation) -> NS:
    """Hobo's engine, hearing `hears` one text after another, and the last again for
    anything said after: `heard` is what it was given to hear, `asked` what it took for
    commands."""
    cfg = Config()
    cfg.server.token = TOKEN
    for key, value in conversation.items():
        setattr(cfg.conversation, key, value)
    heard, texts, assistant = [], iter(hears), Assistant()

    def transcribe(pcm):
        heard.append(pcm)
        return next(texts, hears[-1])

    engine = Engine(
        cfg=cfg,
        stt=NS(transcribe=transcribe),
        tts=NS(sample_rate=24000, synthesize=lambda text: voice),
        # Hobo's own end-of-speech logic, told what is speech by the frames' content.
        new_endpointer=lambda: Endpointer(cfg.vad, lambda chunk: float(any(chunk)),
                                          len(SILENCE)),
        new_assistant=lambda: assistant,
    )
    return NS(engine=engine, asked=assistant.asked, heard=heard)


async def _with_hobo(firmware, tmp_path, authority, name, scenario, hears, **hobo_has):
    """Run `scenario(board, hobo)` with a board called `name`, against a Hobo of its own
    (`_hobo`)."""
    hobo = _hobo(hears, **hobo_has)
    async with listen(hobo.engine, "127.0.0.1", 0, authority.tls) as server:
        url = f"wss://{HOBO_AT}:{server.sockets[0].getsockname()[1]}"
        async with _board(_flash(firmware, name, authority.folder, url),
                          tmp_path / name) as on_board:
            await on_board.until("bindle: idle")  # Hobo is there
            await scenario(on_board, hobo)
    return on_board, hobo


async def _a_turn_and_a_timer(on_board, hobo):
    await on_board.type("wake")
    await on_board.until("stand-in: heard the wake word and the command")
    await on_board.until("bindle: listening")
    await on_board.until("bindle: waiting")
    await on_board.until("bindle: speaking")
    await on_board.until("the speaker played 0.10 s at 24000 Hz")
    await on_board.until("bindle: idle")
    # A timer runs out, and Hobo says so unasked.
    [session] = hobo.engine.sessions.values()
    assert await asyncio.wait_for(session.announce("Your egg timer is done."), 30)
    await on_board.until("bindle: speaking")
    await on_board.until("bindle: idle")


async def _a_question_and_its_answer(on_board, hobo):
    await on_board.type("wake")
    await on_board.until("bindle: speaking")
    await on_board.until("bindle: listening")  # on, for the answer, without the wake word
    await on_board.type("say")
    await on_board.until("bindle: heard: lights off")
    await on_board.until("bindle: speaking")
    await on_board.until("bindle: listening")
    await on_board.until("bindle: idle")  # nothing more was said


async def _a_stop_and_the_wake_word_over_replies(on_board, hobo):
    await on_board.type("wake")
    await on_board.until("bindle: speaking")
    await on_board.type("say")  # heard as "stop", over the reply
    await on_board.until("bindle: stopped")
    await on_board.until("bindle: idle")
    # What the speaker had played of it when stopped: said as it falls quiet, in a task of
    # its own, so before the bindle is idle or after.
    if "the speaker played" not in on_board.since("bindle: speaking"):
        await on_board.until("the speaker played")
    await on_board.type("wake")
    await on_board.until("bindle: speaking")
    await on_board.type("wake")  # and another command, over that reply
    await on_board.until("bindle: interrupted")
    await on_board.until("bindle: heard: lights off")
    await on_board.until("bindle: speaking")
    await on_board.until("the speaker played 3.00 s")
    await on_board.until("bindle: idle")


async def _a_reply_held_while_the_room_talks(on_board, hobo):
    await on_board.type("wake")
    await on_board.until("bindle: speaking")
    await on_board.type("say")  # not for Hobo
    await on_board.until("bindle: holding the reply")
    await on_board.until("bindle: playing on")
    await on_board.until("the speaker played 3.00 s")  # all of it
    await on_board.until("bindle: idle")


async def test_a_board_takes_turns_with_hobo(firmware, tmp_path, authority, caplog):
    caplog.set_level(logging.INFO)
    run = partial(_with_hobo, firmware, tmp_path, authority)
    (turn, turn_hobo), (asks, asks_hobo), (cut, cut_hobo), (held, held_hobo) = (
        await asyncio.gather(
            run("qemu-turn", _a_turn_and_a_timer, ["what time is it"]),
            run("qemu-asks", _a_question_and_its_answer, ["what time is it", "lights off"],
                keep_listening=True),
            run("qemu-cut", _a_stop_and_the_wake_word_over_replies,
                ["what time is it", "Stop.", "what is the weather", "lights off"],
                voice=LONG),
            run("qemu-held", _a_reply_held_while_the_room_talks,
                ["what time is it", "Not now, darling."], voice=LONG, pause_on_speech=True)))

    # Its hello carried its name and room, and Hobo let it in.
    assert "[qemu-turn] connected, in Kitchen" in caplog.text, turn.log
    # The command reached Hobo whole and in order, frame by frame, and Hobo heard it out;
    # the wake word, which the board heard itself, did not.
    assert len(turn_hobo.heard) == 1 and COMMAND in turn_hobo.heard[0], turn.log
    assert turn_hobo.asked == ["what time is it"]
    assert "bindle: heard: what time is it" in turn.log
    # The timer was said without a command, and nothing was listened for after it.
    assert turn.log.count("bindle: listening") == 1
    assert "turn 1:" not in turn.log  # no trouble

    # The answer was heard without the wake word, and Hobo took it as the next command.
    assert asks_hobo.asked == ["what time is it", "lights off"], asks.log
    assert asks.log.count("stand-in: heard") == 2

    # "Stop" was obeyed, not answered, and cut the reply short; the wake word over the
    # next reply cut that one off for the command that followed it.
    assert cut_hobo.asked == ["what time is it", "what is the weather", "lights off"], cut.log
    stopped = float(re.search(r"played (\S+) s", cut.between("bindle: speaking",
                                                             "the speaker played")).group(1))
    assert stopped < 3
    assert cut.log.count("the speaker played 3.00 s") == 1  # the last reply alone

    # Held while someone talked over it who was not talking to Hobo, and then played on to
    # its end, unanswered.
    assert held_hobo.asked == ["what time is it"], held.log
    assert "bindle: stopped" not in held.log


async def test_a_board_that_should_not_be_let_in_is_not(firmware, tmp_path, authority, caplog):
    caplog.set_level(logging.INFO)
    stranger = tmp_path / "stranger"
    stranger.mkdir()
    tls.server_context(stranger, [HOBO_AT])  # an authority of its own, not Hobo's
    async with listen(_hobo().engine, "127.0.0.1", 0, authority.tls) as server:
        url = f"wss://{HOBO_AT}:{server.sockets[0].getsockname()[1]}"

        async def run(name, authority, token, until):
            async with _board(_flash(firmware, name, authority, url, token),
                              tmp_path / name) as on_board:
                await on_board.until(until)
            return on_board.log

        with socket.socket() as nobody:  # an address where nothing listens, as before Hobo starts
            nobody.bind(("127.0.0.1", 0))
            early_url = f"wss://{HOBO_AT}:{nobody.getsockname()[1]}"
        early = partial(_flash, name="qemu-early", authority=authority.folder, url=early_url)
        wrong_token, wrong_authority, too_early = await asyncio.gather(
            run("qemu-token", authority.folder, "not Hobo's token", "turned away"),
            run("qemu-authority", stranger, TOKEN, "vouches for"),
            _early(firmware, early, tmp_path / "qemu-early"))

    # A wrong token: Hobo said so, and the board stopped, as the Python bindle does.
    assert "bindle: Hobo: not authorized" in wrong_token
    assert "bindle: turned away" in wrong_token
    # Another authority: the board would not connect, so Hobo never had its hello.
    assert "is not one its hobo-ca.pem vouches for" in wrong_authority
    assert "connected to wss://" not in wrong_authority
    assert "[qemu-token] connected" not in caplog.text
    assert "[qemu-authority]" not in caplog.text
    # Nothing there yet: it says it will try again, and blames no certificate.
    assert "vouches for" not in too_early


async def _early(firmware, flash, folder):
    async with _board(flash(firmware), folder) as on_board:
        await on_board.until("not connected to Hobo: trying again")
        await on_board.until("not connected to Hobo: trying again")
    return on_board.log


def test_qemu_reaches_hobo_here_by_this_machines_address():
    here = "192.168.0.29"
    assert qemu.hobo_url("", 8765, here) == "wss://192.168.0.29:8765"
    # To the board, these are the board itself, or a name it cannot look up.
    for name in ("127.0.0.1", "localhost", "[::1]", tls.local_name()):
        assert qemu.hobo_url(f"wss://{name}:9000", 8765, here) == "wss://192.168.0.29:9000"
    assert qemu.hobo_url("wss://localhost", 8765, here) == "wss://192.168.0.29:8765"
    # Another machine is as given.
    for url in ("wss://192.168.0.40:8765", "wss://hobo.lan:8765"):
        assert qemu.hobo_url(url, 8765, here) == url

