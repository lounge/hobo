"""The firmware under ESP-IDF's QEMU, against Hobo's own server over TLS, with stand-ins
for the speech models and the LLM: for the board, what `test_bindle_with_hobo.py` is for
the Python bindle. A change to the protocol, or to what Hobo asks of a bindle, that the
firmware does not follow fails here rather than on a board.

Each board is typed on as its stand-in microphone hears it (`main/stand_in.c`): `wake` is
"Hey Hobo" and the recorded command, `say` the command alone. The board's own wake word,
the Mac bindle's microWakeWord model, is to hear the first. Its log says what it did. The
boards of a test run side by side, each against a Hobo of its own.

Skipped without ESP-IDF and its QEMU (`firmware/README.md`). It builds the firmware first,
which takes minutes the first time and a second or two after. `-m "not qemu"` leaves these
out."""

import asyncio
import contextlib
import hashlib
import logging
import re
import shutil
import socket
import subprocess
import sys
from contextlib import asynccontextmanager
from functools import partial
from itertools import pairwise
from pathlib import Path
from subprocess import PIPE, STDOUT
from types import SimpleNamespace as NS

import numpy as np
import pytest
import websockets
from hobo import board, tls
from hobo.config import Config
from hobo.firmware import ELF_SHA_AT, VERSION_AT, Firmware, seal
from hobo.llm import Answer
from hobo.pipeline import Engine
from hobo.server import listen
from hobo.vad import Endpointer
from protocol import MIC_FRAME_SAMPLES, Msg, decode, encode
from protocol.cases import (
    CASES,
    PIECE_SECONDS,
    RATE,
    Becomes,
    Hobo,
    Sends,
    Shows,
    Speech,
    Wait,
    Wake,
    matches,
    resolved,
)
from websockets.exceptions import ConnectionClosed

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import qemu  # firmware/qemu.py, beside the firmware it runs

# A build for QEMU, the first test's, takes minutes; each board's turns another.
pytestmark = [pytest.mark.qemu, pytest.mark.skipif(bool(qemu.missing()), reason=qemu.missing()),
              pytest.mark.timeout(1800)]

COMMAND = (qemu.HERE / "main" / "command.pcm").read_bytes()
HEY_HOBO = (qemu.HERE / "main" / "wake.pcm").read_bytes()
FRAME_BYTES = MIC_FRAME_SAMPLES * 2
SILENCE = bytes(FRAME_BYTES)
VOICE = b"\x01\x00" * 2400  # what the stand-in for the voice says for any sentence: 0.1 s
LONG = b"\x01\x00" * 24000 * 3  # or, for a reply to talk over, 3 s
LONGER = b"\x01\x00" * 24000 * 6  # or, for one longer than Hobo sends ahead, 6 s
# A reply still coming when the board's way up stalls and the link is lost for it, some 30 s
# in: what the board sends fills QEMU's buffers and this machine's for some 25 s before a send
# of its own is held up. 120 s, with time to spare.
LONGEST = b"\x01\x00" * 24000 * 120
TOKEN = "the test Hobo's token"
COLOURS = re.compile(r"\x1b\[[0-9;]*m")
STATE = re.compile(r"bindle: (offline|idle|listening|waiting|speaking)\s*$")
MEMORY = re.compile(r"memory free: (\d+) bytes inside, \d+ at the least, and (\d+) in PSRAM; "
                    r"stacks never used:(.*)")
TASKS = {"main", "websocket_task", "sender", "speaker", "microphone", "lights"}  # sized by hand
HOLDS = re.compile(r"\((\d+)\) bindle: holding the reply")
# QEMU's network reaches this machine's 127.0.0.1 at 10.0.2.2, so Hobo listens on this
# machine alone, with a certificate for that address.
HOBO_AT = "10.0.2.2"


class Assistant:
    def __init__(self, replies=None, thinks=0.0):
        self.asked = []
        self.replies = replies or {}  # what it says to a command, if not "Done."
        self.thinks = thinks  # seconds before it answers

    async def ask(self, text, on_text=None, **told):
        self.asked.append(text)
        await asyncio.sleep(self.thinks)
        reply = self.replies.get(text, "Done.")
        on_text(reply)
        return Answer(reply=reply)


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

    async def read_for(self, seconds: float) -> None:
        """Take in what the board says for `seconds`."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while line := await self.run.stdout.readline():
                    self.lines.append(COLOURS.sub("", line.decode(errors="replace")))

    async def type(self, line: str) -> None:
        self.run.stdin.write(f"{line}\r".encode())
        await self.run.stdin.drain()

    async def line_after(self, at: int, wanted, seconds: float = 30) -> int:
        """Which line of the log after line `at` is the first that `wanted` is true of,
        looking on in what the board says as long as there is none."""
        i = at + 1
        try:
            async with asyncio.timeout(seconds):
                while True:
                    while i < len(self.lines):
                        if wanted(self.lines[i]):
                            return i
                        i += 1
                    if not (line := await self.run.stdout.readline()):
                        break
                    self.lines.append(COLOURS.sub("", line.decode(errors="replace")))
        except TimeoutError:
            pass
        raise AssertionError(f"the board never said it:\n{''.join(self.lines[at + 1:])}")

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


def _flash(firmware: bytes, name: str, authority: Path, url: str, token: str = TOKEN,
           **written) -> bytes:
    """A board's flash, set up as hobo-board-setup would, but for Hobo's address, `url`,
    and what is `written` over that: settings it would refuse. Hobo is at HOBO_AT, which is
    this machine to a board under QEMU alone, and its certificate is made for it here."""
    settings = Config()
    settings.server.token = token
    values = board.settings(settings, authority, bindle=name, room="Kitchen",
                            wifi="QEMU's Ethernet", token=token)
    values.update(wifi_pass="", hobo_url=url)
    values.update(written)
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


def _hobo(hears=("",), voice=VOICE, replies=None, rate=24000, thinks=0.0, offers=None,
          **conversation) -> NS:
    """Hobo's engine, hearing `hears` one text after another, and the last again for
    anything said after, and answering as `replies` says, `thinks` seconds after it is asked,
    in `voice` at `rate`, and offering the boards the firmware built at `offers`: `heard` is
    what it was given to hear, `asked` what it took for commands."""
    cfg = Config()
    cfg.server.token = TOKEN
    for key, value in conversation.items():
        setattr(cfg.conversation, key, value)
    heard, texts, assistant = [], iter(hears), Assistant(replies, thinks)

    def transcribe(pcm):
        heard.append(pcm)
        return next(texts, hears[-1])

    engine = Engine(
        cfg=cfg,
        stt=NS(transcribe=transcribe),
        tts=NS(sample_rate=rate, synthesize=lambda text: voice),
        # Hobo's own end-of-speech logic, told what is speech by the frames' content.
        new_endpointer=lambda: Endpointer(cfg.vad, lambda chunk: float(any(chunk)),
                                          len(SILENCE)),
        new_assistant=lambda: assistant,
        firmware=Firmware(offers) if offers else None,
    )
    return NS(engine=engine, asked=assistant.asked, heard=heard)


async def _with_hobo(firmware, tmp_path, authority, name, scenario, hears, written=None,
                     **hobo_has):
    """Run `scenario(board, hobo)` with a board called `name`, its settings as `_flash`
    has them but for what is `written`, against a Hobo of its own (`_hobo`)."""
    hobo = _hobo(hears, **hobo_has)
    async with listen(hobo.engine, "127.0.0.1", 0, authority.tls) as server:
        url = f"wss://{HOBO_AT}:{server.sockets[0].getsockname()[1]}"
        async with _board(_flash(firmware, name, authority.folder, url, **(written or {})),
                          tmp_path / name) as on_board:
            await on_board.until("bindle: idle")  # Hobo is there
            await scenario(on_board, hobo)
    return on_board, hobo


async def _a_turn_and_a_timer(on_board, hobo):
    await on_board.type("say")  # the command without "Hey Hobo": not for the bindle
    await on_board.until("stand-in: said the command")
    await on_board.type("wake")
    await on_board.until('stand-in: hears "Hey Hobo" and the command')
    await on_board.until("wake_word: heard")
    await on_board.until("bindle: listening")
    await on_board.until("bindle: waiting")
    await on_board.until("bindle: speaking")
    await on_board.until("the speaker played 0.10 s at 24000 Hz")
    await on_board.until("bindle: idle")
    await on_board.until("lights: idle")
    # A timer runs out, and Hobo says so unasked.
    [session] = hobo.engine.sessions.values()
    hobo.wake_word = session.wake_word  # from its hello
    assert await asyncio.wait_for(session.announce("Your egg timer is done."), 30)
    await on_board.until("bindle: speaking")
    await on_board.until("bindle: idle")
    await on_board.until("lights: idle")
    # And what one was to do could not be done.
    assert await asyncio.wait_for(
        session.announce("I could not turn off the lights.", failed=True), 30)
    await on_board.until("lights: trouble")
    await on_board.until("bindle: idle")
    await on_board.until("lights: idle", 10)


async def _a_question_and_its_answer(on_board, hobo):
    await on_board.type("wake")
    await on_board.until("bindle: speaking")
    await on_board.until("bindle: listening")  # on, for the answer, without the wake word
    await on_board.until("lights: answer")
    await on_board.type("say")
    await on_board.until("bindle: heard: lights off")
    await on_board.until("bindle: speaking")
    await on_board.until("bindle: listening")  # on, as Hobo keeps listening: nothing asked
    await on_board.until("lights: listening")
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
    await on_board.until("lights: held")
    await on_board.until("bindle: playing on")
    await on_board.until("lights: speaking")
    await on_board.until("the speaker played 3.00 s")  # all of it
    await on_board.until("bindle: idle")


async def _a_reply_held_before_it_comes(on_board, hobo):
    await on_board.type("wake")
    await on_board.until("bindle: waiting")  # and Hobo thinks for a while
    await on_board.type("say")  # not for Hobo
    await on_board.until("bindle: holding the reply")
    await on_board.until("bindle: speaking")
    await on_board.until("bindle: idle")


async def _a_reply_it_cannot_play(on_board, hobo):
    await on_board.type("wake")
    await on_board.until("bindle: speaking")
    await on_board.until("bindle: idle")


async def test_a_board_takes_turns_with_hobo(firmware, tmp_path, authority, caplog):
    caplog.set_level(logging.INFO)
    run = partial(_with_hobo, firmware, tmp_path, authority)
    (turn, turn_hobo), (asks, asks_hobo), (cut, cut_hobo), (held, held_hobo), \
        (early, early_hobo), (unplayable, _) = await asyncio.gather(
            run("qemu-turn", _a_turn_and_a_timer, ["what time is it"],
                written={"mic_gain": 24, "loopback_gain": 18, "volume": 75, "lights": 50,
                         "lights_order": "RGB"}),
            run("qemu-asks", _a_question_and_its_answer, ["what time is it", "lights off"],
                replies={"what time is it": "In which city?"}, keep_listening=True),
            run("qemu-cut", _a_stop_and_the_wake_word_over_replies,
                ["what time is it", "Stop.", "what is the weather", "lights off"],
                voice=LONG),
            run("qemu-held", _a_reply_held_while_the_room_talks,
                ["what time is it", "Not now, darling."], voice=LONG, pause_on_speech=True),
            run("qemu-thinking", _a_reply_held_before_it_comes,
                ["what time is it", "Not now, darling."], pause_on_speech=True, thinks=6),
            # Settings hobo-board-setup refuses, as something else could write them.
            run("qemu-rate", _a_reply_it_cannot_play, ["what time is it"], rate=60000,
                written={"mic_gain": 99, "volume": 150, "lights_order": "RRG"}))

    # Its hello carried its name, room and wake word, and Hobo let it in.
    assert "[qemu-turn] connected, in Kitchen" in caplog.text, turn.log
    assert turn_hobo.wake_word == "hey_hobo.tflite"
    # It woke to "Hey Hobo", not to the command alone, and on the frame the Mac's bindle
    # wakes on, or the next: the model takes three slices of features at a time, and the
    # board's threes began elsewhere. It sent what was said after it woke, the end of "Hey
    # Hobo" and the command, whole and in order, frame by frame, and Hobo heard it out.
    [heard] = turn_hobo.heard
    assert COMMAND in heard, turn.log
    before = heard[:heard.index(COMMAND)]
    assert HEY_HOBO.endswith(before)
    woke_on = (len(HEY_HOBO) - len(before)) // FRAME_BYTES - 1
    assert woke_on - _mac_wakes_on(HEY_HOBO + COMMAND) in (-1, 0, 1), turn.log
    assert turn_hobo.asked == ["what time is it"]
    assert "bindle: heard: what time is it" in turn.log
    # The timer was said without a command, and nothing was listened for after it.
    assert turn.log.count("bindle: listening") == 1
    assert "turn 1:" not in turn.log  # no trouble
    # Its lights showed the turn as it went, at once, and nothing amiss, until Hobo said what
    # the last timer could not do: amber as it said so, and for three seconds after.
    first = turn.between("bindle: listening", "lights: idle")
    assert "lights: listening" in first and "lights: speaking" in first, turn.log
    shown = turn.between("lights: trouble", "lights: idle")
    assert turn.log.count("lights: trouble") == 1 and "lights: speaking" not in shown
    idle, dark = (int(ms) for ms in re.findall(r"\((\d+)\) (?:bindle|lights): idle", shown))
    assert 3000 <= dark - idle < 4000, shown

    # The answer was heard without the wake word, and Hobo took it as the next command. The
    # lights showed that it was an answer that was listened for, and then only listening.
    assert asks_hobo.asked == ["what time is it", "lights off"], asks.log
    assert asks.log.count("lights: answer") == 1
    assert asks.log.count("stand-in: hears") == 2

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
    # And held from its start, talked over while Hobo was still working on it: the lights
    # said so then, as they do over a reply, and as the dashboard does.
    assert early_hobo.asked == ["what time is it"], early.log
    assert "lights: held" in early.between("bindle: waiting", "bindle: speaking"), early.log
    assert "bindle: stopped" not in early.log
    # A reply at a rate the board cannot play: not played, said once rather than for each
    # piece of it, and the turn went on to its end.
    assert unplayable.log.count("a reply at a rate that cannot be played") == 1, unplayable.log
    assert "60000 Hz" not in unplayable.log

    # Its sound and lights as they were tuned, and as far as they can be where the settings
    # ask for more, or for an order of colours that is none.
    assert "main: the microphones at 24 dB, the loopback at 18 dB, the speaker at 75 of 100; " \
           "the lights 50% bright, in RGB" in turn.log, turn.log
    assert "main: the microphones at 37 dB, the loopback at 30 dB, the speaker at 100 of 100; " \
           "the lights 30% bright, in GRB" in unplayable.log, unplayable.log
    assert "mic_gain 99 is more than 37: taken as 37" in unplayable.log
    assert "lights_order is not R, G and B, each once: taken as GRB" in unplayable.log


async def test_a_board_that_should_not_be_let_in_is_not(firmware, tmp_path, authority, caplog):
    caplog.set_level(logging.INFO)
    stranger = tmp_path / "stranger"
    stranger.mkdir()
    tls.server_context(stranger, [HOBO_AT])  # an authority of its own, not Hobo's
    async with listen(_hobo().engine, "127.0.0.1", 0, authority.tls) as server:
        url = f"wss://{HOBO_AT}:{server.sockets[0].getsockname()[1]}"

        async def run(name, authority, token, until, **written):
            async with _board(_flash(firmware, name, authority, url, token, **written),
                              tmp_path / name) as on_board:
                await on_board.until(until)
                await on_board.read_for(3)  # and stays so
            return on_board.log

        with socket.socket() as nobody:  # an address where nothing listens, as before Hobo starts
            nobody.bind(("127.0.0.1", 0))
            early_url = f"wss://{HOBO_AT}:{nobody.getsockname()[1]}"
        early = partial(_flash, name="qemu-early", authority=authority.folder, url=early_url)
        wrong_token, wrong_authority, too_early, later, no_address = await asyncio.gather(
            run("qemu-token", authority.folder, "not Hobo's token", "lights: broken"),
            run("qemu-authority", stranger, TOKEN, "lights: broken"),
            _early(firmware, early, tmp_path / "qemu-early"),
            _turned_away_later(firmware, tmp_path, authority),
            # One hobo-board-setup now refuses, written by an older one.
            run("qemu-address", authority.folder, TOKEN, "lights: broken",
                hobo_url=f"wss://{HOBO_AT}:99999"))

    # A wrong token: Hobo said so, and the board stopped, as the Python bindle does.
    assert "bindle: Hobo: not authorized" in wrong_token
    assert "bindle: turned away" in wrong_token
    # Turned away by a Hobo whose token has changed since it let the board in: stopped there
    # too, without returning from app_main, whose task ESP-IDF then deletes while the
    # microphone's task, started once Hobo was there, goes on telling it of each frame.
    assert "bindle: turned away" in later and "lights: broken" in later
    assert "Returned from app_main" not in later
    assert "Guru Meditation" not in later and later.count("ESP-ROM:") == 1, later
    # Another authority: the board would not connect, so Hobo never had its hello.
    assert "is not one its hobo-ca.pem vouches for" in wrong_authority
    assert "connected to wss://" not in wrong_authority
    assert "[qemu-token] connected" not in caplog.text
    assert "[qemu-authority]" not in caplog.text
    # Nothing there yet: it says it will try again, and blames no certificate. Its lights
    # say it is offline, not that a person must set it up again, as they do for the others.
    assert "vouches for" not in too_early
    assert "lights: offline" in too_early and "lights: broken" not in too_early
    # An address the board cannot use: it says what to do, and stops there, as for settings
    # it cannot read, rather than starting again and again.
    assert "set the board up again with hobo-board-setup" in no_address
    assert "Guru Meditation" not in no_address and no_address.count("ESP-ROM:") == 1, no_address


async def _turned_away_later(firmware, tmp_path, authority):
    """A board let in by Hobo, and turned away when Hobo starts again with a new token: its
    log, for a few seconds after."""
    with socket.socket() as free:  # one port for both Hobos
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    flash = _flash(firmware, "qemu-later", authority.folder, f"wss://{HOBO_AT}:{port}")
    async with _board(flash, tmp_path / "qemu-later") as on_board:
        async with listen(_hobo().engine, "127.0.0.1", port, authority.tls):
            await on_board.until("bindle: idle")  # let in, and hearing
        await on_board.until("Hobo closed the connection: trying again")
        changed = _hobo()
        changed.engine.cfg.server.token = "Hobo's new token"
        async with listen(changed.engine, "127.0.0.1", port, authority.tls):
            await on_board.until("turned away")
            await on_board.read_for(3)
    return on_board.log


async def _early(firmware, flash, folder):
    async with _board(flash(firmware), folder) as on_board:
        await on_board.until("not connected to Hobo: trying again")
        await on_board.until("not connected to Hobo: trying again")
    return on_board.log


async def test_a_board_lasts_through_long_replies_and_hobo_going_away(firmware, tmp_path,
                                                                     authority, monkeypatch):
    # A reply longer than what Hobo sends ahead, without a test minutes long.
    monkeypatch.setattr("hobo.pipeline.REPLY_AHEAD_SECONDS", 1.0)
    (long, long_hobo), (away, memory), stalled = await asyncio.gather(
        _with_hobo(firmware, tmp_path, authority, "qemu-long", _a_long_reply,
                   ["tell me about africa"], voice=LONGER),
        _hobo_going_away(firmware, tmp_path, authority, times=3),
        _a_way_up_that_stalls(firmware, tmp_path, authority))

    # All of the reply was said, and no more of it waited on the board than Hobo sends
    # ahead: Hobo kept pace with the board's speaker.
    assert float(re.search(r"at most (\S+) s", long_hobo.queued).group(1)) <= 1.5, long.log
    assert "queue is full" not in long.log

    # Hobo went away three times half-way through a reply, and each time the board gave up
    # the turn, came back to the next Hobo, and at the end took a turn whole; and once more
    # after it, to be looked at as it was each time it came back.
    assert away.count("the connection to Hobo was lost") == 3
    # It kept nothing of what it allocated for a turn or a connection: what was free once
    # it had first reconnected is free after three more turns and three more connections.
    # Each at the same point, idle on a new connection: idle straight after a turn, up to
    # 3 KB more can be in use, which failed this one time in two on Linux, with nothing kept.
    free = [MEMORY.search(line).groups() for line in memory]
    inside, psram = [int(f[0]) for f in free], [int(f[1]) for f in free]
    assert inside[1] - inside[-1] < 512 and psram[1] - psram[-1] < 512, "\n".join(memory)
    # And no task's stack came within half a kilobyte of overflowing, by the last, which
    # holds the most each had ever used (the reply heard out among it); nor, below, the
    # sender's when a send of its own failed and it said that the link was lost.
    stacks = _stacks(free[-1][2])
    assert TASKS <= stacks.keys()
    assert min(stacks.values()) >= 512, stacks

    # Its way up stalled while the reply kept coming. What the bindle said waited for the
    # sender (link.c), whose last send the network held up for as long as a send is waited
    # for (2 s): more of the microphone's audio came meanwhile than is kept for it, and that
    # was dropped, said once, and no message. Then the send failed, rather than waiting for
    # ever, the link was taken for lost, and the board came back over a new connection.
    lost = stalled.index("the connection to Hobo was lost")
    assert "dropping the microphone's audio" in stalled[:lost]
    assert "a message is lost" not in stalled
    assert "esp_transport_write() returned" in stalled
    assert stalled.count("the connection to Hobo was lost") == 1
    assert stalled.count("link: connected to") == 2
    # The bindle's own task waited for none of it, where it once waited in each send of its
    # own: it took each frame the microphone heard in time (audio.c says when it does not),
    # and all Hobo sent, none of which was dropped (link.c says when it is).
    assert "the bindle is not taking what the microphone hears" not in stalled[:lost], stalled
    assert "the bindle is not taking what Hobo sends" not in stalled
    # And what Hobo said besides the reply went on reaching the bindle until the link was
    # lost, all of it: each `pause` with the `resume` after it, the last of them in the
    # seconds before. The client's own task, which reads what Hobo sends, can wait as long as
    # a send does for the lock the sender holds, to ping, and reads nothing meanwhile.
    said = re.findall(r"holding the reply|playing on", stalled[:lost])
    assert all(one != next_ for one, next_ in pairwise(said)), said
    lost_at = int(re.search(r"\((\d+)\) bindle: turn \d+: the connection to Hobo was lost",
                            stalled).group(1))
    assert lost_at - int(HOLDS.findall(stalled[:lost])[-1]) < 3000, stalled
    stacks = _stacks(MEMORY.findall(stalled)[-1][2])
    assert TASKS <= stacks.keys() and min(stacks.values()) >= 512, stacks


def _stacks(never_used: str) -> dict[str, int]:
    """What the log says of each task's stack that it never used, in bytes, by task."""
    return {task: int(left) for task, left in re.findall(r" (\S+) (\d+)", never_used)}


@asynccontextmanager
async def _relay(port: int):
    """A TCP relay to Hobo at `port` on this machine, for a board to connect through.
    `stall()` stops it taking what the board sends on the connections open then, as when a
    board's way up stalls, while what Hobo sends goes on reaching the board. Later
    connections go through."""
    open_, pumps = [], set()

    async def pump(reader, writer):
        with contextlib.suppress(ConnectionError, OSError):
            while data := await reader.read(2**16):
                writer.write(data)
                await writer.drain()

    async def relay(board_reader, board_writer):
        hobo_reader, hobo_writer = await asyncio.open_connection("127.0.0.1", port)
        open_.append(board_writer.transport)
        both = {asyncio.create_task(pump(board_reader, hobo_writer)),
                asyncio.create_task(pump(hobo_reader, board_writer))}
        pumps.update(both)
        try:
            await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in both:
                task.cancel()
            board_writer.close()
            hobo_writer.close()

    def stall():
        for transport in open_:
            transport.pause_reading()
        open_.clear()

    sock = socket.socket()
    # Little kept here of what the board sends once it is not taken, so that the board's own
    # buffers fill soon after.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    if sys.platform == "linux":
        # And pieces of 4 KB: Linux sizes a sender's buffer by them, and by loopback's 64 KB
        # QEMU's took in more than half a minute of the board's audio, and the board never
        # felt the stall. By 536 bytes its own pings stalled the WebSocket's task before
        # the reply could fill its inbox. 4 KB leaves about the Mac's buffers, which are
        # small anyway: it refuses this on a socket not yet connected.
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_MAXSEG, 4096)
    sock.bind(("127.0.0.1", 0))
    server = await asyncio.start_server(relay, sock=sock)
    try:
        yield NS(port=sock.getsockname()[1], stall=stall)
    finally:
        server.close()
        for task in pumps:
            task.cancel()


async def _a_way_up_that_stalls(firmware, tmp_path, authority):
    """A board whose way up to Hobo stalls during a long reply, while the reply goes on
    coming: a send of its own is held up, and fails, and the link is lost. Its log, until it
    is back and idle."""
    hobo = _hobo(["what time is it"], voice=LONGEST)
    async with (listen(hobo.engine, "127.0.0.1", 0, authority.tls) as server,
                _relay(server.sockets[0].getsockname()[1]) as relay):
        flash = _flash(firmware, "qemu-stall", authority.folder, f"wss://{HOBO_AT}:{relay.port}")
        async with _board(flash, tmp_path / "qemu-stall") as on_board:
            await on_board.until("bindle: idle")  # Hobo is there
            await on_board.type("wake")
            await on_board.until("bindle: speaking")
            relay.stall()
            # Hobo says more than the reply meanwhile, as when someone talks over it: none of
            # it is to be dropped, nor to wait for the board's own sends.
            [session] = hobo.engine.sessions.values()
            talking = asyncio.create_task(_talking_over(session))
            try:
                await on_board.until("the connection to Hobo was lost", 90)
            finally:
                talking.cancel()
            await on_board.until("memory free", 60)  # back and idle, over a new connection
    return on_board.log


async def _talking_over(session):
    """Have the bindle hold the reply and play on, each moment, as long as it is there."""
    with contextlib.suppress(ConnectionError, ConnectionClosed):
        while not session.closed:
            await session._tell(Msg.PAUSE, session._turn_no)
            await session._tell(Msg.RESUME, session._turn_no)
            await asyncio.sleep(0.1)


def _another_build(folder: Path) -> Path:
    """The firmware for QEMU as another build of it would be: another version, and another
    SHA-256 for its ELF, sealed anew as esptool seals one. A board takes it as it would that
    build, and runs what it ran before."""
    data = bytearray((qemu.BUILD / "hobo-bindle.bin").read_bytes())
    data[VERSION_AT:VERSION_AT + 32] = b"another".ljust(32, b"\0")
    data[ELF_SHA_AT:ELF_SHA_AT + 32] = hashlib.sha256(b"another").digest()
    path = folder / "another.bin"
    path.write_bytes(seal(bytes(data)))
    return path


async def _an_update_taken(on_board, hobo):
    """Offered the other build as it came: it fetched it, started it on trial, and kept it
    once Hobo let it in."""
    await on_board.until("update: fetched firmware another", 40)
    await on_board.until("from ota_1: on trial")
    await on_board.until("update: kept: Hobo let it in")
    await on_board.until("bindle: idle")


async def _an_update_given_up(on_board, hobo):
    """Offered the other build as it came: it fetched it, and the new firmware was turned
    away, so it went back to the one before. Hobo, started again, offered it once more, and
    the board did not take it."""
    await on_board.until("update: fetching the firmware Hobo has for this board")
    hobo.engine.cfg.server.token = "not the board's"
    await on_board.until("this firmware cannot go on: going back to the one before", 40)
    hobo.engine.cfg.server.token = TOKEN
    hobo.engine.firmware = Firmware(hobo.engine.firmware.path)  # as when Hobo starts again
    await on_board.until("was tried here, and given up: not again")
    await on_board.until("bindle: idle")


async def test_a_board_takes_new_firmware_from_hobo_and_gives_up_one_that_fails(
        firmware, tmp_path, authority, caplog):
    caplog.set_level(logging.INFO)
    offers = _another_build(tmp_path)
    run = partial(_with_hobo, firmware, tmp_path, authority)
    (taken, _), (given_up, _) = await asyncio.gather(
        run("qemu-update", _an_update_taken, ["what time is it"], offers=offers),
        run("qemu-given-up", _an_update_given_up, ["what time is it"], offers=offers))
    # Taken: started again once, with the new firmware, which Hobo took it to be running.
    assert taken.log.count("ESP-ROM:") == 2 and "Guru Meditation" not in taken.log, taken.log
    assert "bindle: updating" in taken.log
    assert "[qemu-update] runs firmware another now" in caplog.text
    # TLS ran on the bindle's own task's stack, which it did not come within half a kilobyte
    # of overflowing.
    [main] = re.findall(r"update: in [\d.]+ s; stacks never used: main (\d+)", taken.log)
    assert int(main) >= 512, taken.log
    # Given up: started with the new firmware, which went back to the old, which was offered
    # it again and did not fetch it, starting again as it was. Hobo, which offers each once
    # while it runs, offered it no more, and said so.
    assert given_up.log.count("ESP-ROM:") == 4, given_up.log
    assert "Guru Meditation" not in given_up.log
    assert given_up.log.count("fetched firmware another") == 1
    back = given_up.since("going back to the one before")
    assert "from ota_0" in back and "on trial" not in back, given_up.log
    assert "[qemu-given-up] did not take firmware another" in caplog.text


def test_qemu_reaches_hobo_here_by_this_machines_address():
    here = "192.168.0.29"
    assert qemu.hobo_url("", 8765, here) == "wss://192.168.0.29:8765"
    # To the board, these are the board itself, or a name it cannot look up.
    for name in ("127.0.0.1", "localhost", "[::1]", tls.local_name()):
        assert qemu.hobo_url(f"wss://{name}:9000", 8765, here) == "wss://192.168.0.29:9000"
    assert qemu.hobo_url("wss://localhost", 8765, here) == "wss://192.168.0.29:8765"
    # Any other is as given, for hobo-board-setup to take or refuse.
    for url in ("wss://192.168.0.40:8765", "wss://hobo.lan:8765"):
        assert qemu.hobo_url(url, 8765, here) == url


async def _a_long_reply(on_board, hobo):
    await on_board.type("wake")
    await on_board.until("bindle: speaking")
    await on_board.until("the speaker played 6.00 s")  # all of it
    hobo.queued = await on_board.until("waited to be played")
    if "bindle: idle" not in on_board.since("bindle: speaking"):
        await on_board.until("bindle: idle")


async def _hobo_going_away(firmware, tmp_path, authority, times):
    """A board whose Hobo goes away half-way through a reply, `times` over, and comes back
    each time, then hears a reply out, and comes back once more after it: its log, and
    what it said of its memory each time it fell idle on a new connection."""
    with socket.socket() as free:  # one port for each Hobo after another
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    flash = _flash(firmware, "qemu-away", authority.folder, f"wss://{HOBO_AT}:{port}")
    memory = []
    async with _board(flash, tmp_path / "qemu-away") as on_board:
        for time in range(times + 2):
            hobo = _hobo(["what time is it"], voice=LONG)
            async with listen(hobo.engine, "127.0.0.1", port, authority.tls):
                memory.append(await on_board.until("memory free"))  # idle, Hobo is there
                if time > times:
                    break  # back after the reply it heard out
                await on_board.type("wake")
                await on_board.until("bindle: speaking")
                if time == times:  # the last, which it hears out
                    await on_board.until("the speaker played 3.00 s")
                    await on_board.until("memory free")  # idle after it: not yet comparable
            await on_board.until("Hobo closed the connection: trying again")
            if time < times:
                await on_board.until("the connection to Hobo was lost")  # with the turn
    return on_board.log, memory


def _mac_wakes_on(said: bytes) -> int:
    """The frame of `said` the Mac's bindle wakes on, with its micro model, after quiet."""
    from bindle.wakeword import load

    model = load("hey_hobo.tflite")
    for _ in range(12):
        assert not model.detect(SILENCE)
    frames = [said[at:at + FRAME_BYTES] for at in range(0, len(said), FRAME_BYTES)]
    return next(i for i, frame in enumerate(frames)
                if model.detect(frame.ljust(FRAME_BYTES, b"\0")))


def test_the_board_hears_in_sound_what_the_mac_hears(firmware, tmp_path):
    """The wake word's features of sound, the firmware's own (`main/features.c`) built for
    this machine, are the Mac bindle's (pymicro_features) value for value: what the model
    was trained on. The rest of the wake word is TensorFlow Lite Micro's, and the boards
    above wake to "Hey Hobo"."""
    from pymicro_features import MicroFrontend

    if not (cc := shutil.which("cc")):
        pytest.skip("no C compiler for this machine")
    front = qemu.HERE / "managed_components" / "esphome__esp-micro-speech-features"
    on_host = tmp_path / "features_on_host"
    # By -iquote, as all of it includes its own headers by quotes: with -I, glibc's
    # <features.h> was main/features.h. gnu11, as ESP-IDF builds it gnu17, for `alloca`.
    subprocess.run([cc, "-std=gnu11", "-O2", "-w", f"-iquote{qemu.HERE / 'main'}",
                    f"-iquote{front / 'include'}", f"-iquote{front / 'src'}",
                    str(qemu.HERE / "tests" / "features_on_host.c"),
                    str(qemu.HERE / "main" / "features.c"), *map(str, front.glob("src/*.c")),
                    "-lm", "-o", str(on_host)], check=True)
    # Quiet, as a room is before anyone speaks, and then someone wakes the bindle.
    said = bytes(16000 * 2) + HEY_HOBO + COMMAND
    (tmp_path / "said.pcm").write_bytes(said)
    ours = np.frombuffer(subprocess.run([on_host, tmp_path / "said.pcm", "10"],
                                        capture_output=True, check=True).stdout, np.uint16)
    mac, mac_front = [], MicroFrontend()
    for at in range(0, len(said) - 319, 320):  # 10 ms at a time, as the Mac's bindle does
        mac += mac_front.process_samples(said[at:at + 320]).features
    assert len(ours) == len(mac) > 10000
    assert np.array_equal(ours / 25.6, np.array(mac))


async def test_a_board_takes_the_turns_of_the_protocol(firmware, tmp_path, authority):
    """The protocol's turns (`protocol.cases`), as the Python bindle takes them too
    (`packages/bindle/tests/test_bindle_cases.py`), one board through all of them, against
    a Hobo that says what each case says."""
    connected: asyncio.Queue = asyncio.Queue()

    async def hobo(ws):
        await connected.put(ws)
        await ws.wait_closed()

    async with websockets.serve(hobo, "127.0.0.1", 0, ssl=authority.tls) as server:
        url = f"wss://{HOBO_AT}:{server.sockets[0].getsockname()[1]}"
        async with _board(_flash(firmware, "qemu-cases", authority.folder, url),
                          tmp_path / "qemu-cases") as on_board:
            ws = await asyncio.wait_for(connected.get(), 30)
            kind, hello = decode(await ws.recv())
            assert kind is Msg.HELLO and hello["played"] is True
            await ws.send(encode(Msg.READY))
            said: asyncio.Queue = asyncio.Queue()
            # All it sends is taken as it comes, the microphone's audio too, which a Hobo
            # that left it would hold the board up on.
            hearing = asyncio.create_task(_hear(ws, said))
            try:
                at = await on_board.line_after(-1, STATE.search)
                for case in CASES:
                    at = await _take(case, on_board, ws, said, at)
                await _what_hobo_does_not_send(on_board, ws)
            finally:
                hearing.cancel()
    # Each turn Hobo broke off on was said to have failed, once: not again at the end of what
    # Hobo said after it unasked, which answers no command, as a board did, amber.
    broke_off = sum(isinstance(step, Hobo) and step.kind is Msg.ERROR
                    for case in CASES for step in case.steps)
    assert on_board.log.count("Hobo failed: ") == broke_off, on_board.log
    # None of it overflowed a stack, or restarted the board, which went on to the end.
    assert "stack overflow" not in on_board.log and "Guru Meditation" not in on_board.log
    assert on_board.log.count("ESP-ROM:") == 1, on_board.log
    stacks = _stacks(MEMORY.findall(on_board.log)[-1][2])
    assert min(stacks[task] for task in TASKS) >= 512, stacks


async def _what_hobo_does_not_send(on_board, ws):
    """What no Hobo sends today, which a WebSocket may carry all the same: the board takes
    it as the Python bindle does, or turns it down and goes on."""
    # Nested as deep as cJSON reads (../CMakeLists.txt), and deeper: as deep as a message the
    # board takes can be, which once overflowed the stack it is read on.
    await ws.send('{"type": "transcript", "text": "deep", "more": [[[[[[[0]]]]]]]}')
    await on_board.until("bindle: heard: deep")
    await ws.send('{"type": "transcript", "text": "deeper", "more": [[[[[[[[0]]]]]]]]}')
    await on_board.until('not a protocol message: {"type": "transcript", "text": "deeper"')
    deepest = 4096 // 2  # LINK_MOST (link.h)
    await ws.send("[" * deepest + "]" * deepest)
    await on_board.until("not a protocol message: [[[[")
    # A key in another case is not the protocol's, as to the Python bindle, which reads
    # Python's dicts.
    await ws.send('{"type": "transcript", "Text": "loud", "TEXT": "louder"}')
    await on_board.until("bindle: heard: (nothing)")
    await ws.send('{"Type": "transcript"}')
    await on_board.until('not a protocol message: {"Type"')
    # Nor with more after it, which json.loads refuses.
    await ws.send('{"type": "transcript", "text": "and"} more')
    await on_board.until('not a protocol message: {"type": "transcript", "text": "and"} more')
    # In pieces, RFC 6455's fragments, as websockets sends what it is given in pieces: a
    # message whole once its last has come, and a reply's audio split between two samples,
    # unasked, as a timer is said.
    await ws.send(['{"type": "transcript", ', '"text": "in pieces"}'])
    await on_board.until("bindle: heard: in pieces")
    if "the speaker played" not in on_board.since("bindle: listening"):
        await on_board.until("the speaker played")  # the chime it listened with, before
    await ws.send(encode(Msg.SPEAK_START))
    half = int(RATE * 0.5) * 2  # bytes
    await ws.send([bytes(half + 1), bytes(half - 1), bytes(half)])
    await ws.send(encode(Msg.SPEAK_END))
    await on_board.until(f"the speaker played 1.50 s at {RATE} Hz")
    await on_board.until("memory free")  # idle again, as it was before any of it


async def _hear(ws, said):
    async for message in ws:
        if isinstance(message, str):
            said.put_nowait(decode(message))


async def _take(case, on_board, ws, said, at: int) -> int:
    """Take the board through `case` from line `at` of its log; returns the line it is at
    after."""
    turns: list[int] = []

    async def sent(kind, fields):
        try:
            async with asyncio.timeout(30):
                while True:
                    got, data = await said.get()
                    if got is Msg.WAKE:
                        turns.append(data["turn"])
                    if got is kind and matches(fields, data, turns):
                        return
        except TimeoutError:
            raise AssertionError(f"{case.name}: it never sent {kind} {fields}") from None

    for step in case.steps:
        if isinstance(step, Wake):
            await on_board.type("wake")
            await sent(Msg.WAKE, step.fields)
        elif isinstance(step, Hobo):
            await ws.send(encode(step.kind, **resolved(step.fields, turns)))
        elif isinstance(step, Speech):
            piece = bytes(int(RATE * PIECE_SECONDS) * 2)
            for _ in range(round(step.seconds / PIECE_SECONDS)):
                await ws.send(piece)
        elif isinstance(step, Becomes):
            at = await on_board.line_after(at, STATE.search)
            came = STATE.search(on_board.lines[at]).group(1)
            assert came == step.state, (case.name, step, "".join(on_board.lines[-40:]))
        elif isinstance(step, Shows):
            at = await on_board.line_after(
                at, lambda line, shows=step.lights: line.rstrip().endswith(f"lights: {shows}"))
        elif isinstance(step, Sends):
            await sent(step.kind, step.fields)
        elif isinstance(step, Wait):
            await asyncio.sleep(step.seconds)
        else:
            raise TypeError(f"a step it cannot take: {step}")
    return at
