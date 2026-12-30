"""The board's turns (`main/bindle.c`) built for this machine, with stand-ins for the rest of
the firmware (`bindle_on_host.c`, `on_host/`), and put through the protocol's turns
(`protocol.cases`) as the Python bindle is (`test_bindle_cases.py`) and the whole firmware
is under QEMU (`test_firmware.py`): in milliseconds where QEMU takes minutes, so that a
change to what a bindle does shows at once. Time passes only as the test says: where a case
waits for the board, its clock is moved on until it does, as a board's goes on by itself.

Needs a C compiler for this machine, and cJSON, which ESP-IDF has (`firmware/README.md`):
skipped without either."""

import re
import shutil
import subprocess
import sys
from pathlib import Path
from subprocess import PIPE

import pytest
from protocol import Msg, decode, encode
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import qemu  # firmware/qemu.py, which knows where ESP-IDF is

MAIN = qemu.HERE / "main"
CJSON = qemu.IDF / "components" / "json" / "cJSON"
STATE = re.compile(r"bindle: (offline|idle|listening|waiting|speaking)$")
# A tick is the longest the bindle waits for something to do (LOOK_EVERY), and the board's
# clock is moved on by as many as a test under QEMU waits for it: 30 s.
TICK_S = int(re.search(r"#define LOOK_EVERY pdMS_TO_TICKS\((\d+)\)",
                       (MAIN / "bindle.c").read_text())[1]) / 1000
TICKS = round(30 / TICK_S)
# lights_t's names, in its order, as lights.c names them in its log.
LIGHTS = [name.lower() for name in re.findall(r"^\s+LIGHTS_(\w+),",
                                             (MAIN / "lights.h").read_text(), re.MULTILINE)]


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    if not (cc := shutil.which("cc")):
        pytest.skip("no C compiler for this machine")
    if not (CJSON / "cJSON.c").is_file():
        pytest.skip(f"no cJSON at {CJSON}: ESP-IDF has it (firmware/README.md)")
    out = tmp_path_factory.mktemp("on_host")
    # As deep as the board's cJSON reads (../CMakeLists.txt).
    limit = re.search(r"CJSON_NESTING_LIMIT=(\d+)", (qemu.HERE / "CMakeLists.txt").read_text())
    nesting = f"-DCJSON_NESTING_LIMIT={limit[1]}"
    # gnu17, as ESP-IDF builds it. Its warnings are the board build's to fail on, with the
    # compiler that builds for the board.
    subprocess.run([cc, "-std=gnu17", "-O1", "-w", nesting, "-c", str(CJSON / "cJSON.c"),
                    "-o", str(out / "cJSON.o")], check=True)
    # By -iquote, as main/ includes its own headers by quotes: its features.h is not glibc's.
    subprocess.run([cc, "-std=gnu17", "-O1", "-Wall", nesting, f"-iquote{MAIN}",
                    f"-I{qemu.HERE / 'tests' / 'on_host'}", f"-I{CJSON}",
                    str(qemu.HERE / "tests" / "bindle_on_host.c"), str(MAIN / "bindle.c"),
                    str(out / "cJSON.o"), "-o", str(out / "bindle")], check=True)
    return out / "bindle"


class OnHost:
    """bindle.c, running here, told what happens a line at a time (`bindle_on_host.c`): all
    it has logged so far, and what it has sent."""

    def __init__(self, built: Path):
        self.run = subprocess.Popen([built], stdin=PIPE, stdout=PIPE, text=True,
                                    errors="replace")
        self.lines: list[str] = []
        self.sent: list[tuple[Msg, dict]] = []
        self._taken()

    def say(self, line: str) -> None:
        self.run.stdin.write(f"{line}\n")
        self.run.stdin.flush()
        self._taken()

    def hobo(self, kind: Msg, **fields) -> None:
        self.say(f"message {encode(kind, **fields)}")

    def ready(self) -> None:
        """Hobo has let it in: it is idle, as each case begins."""
        self.hobo(Msg.READY)
        assert self.state() == "idle", self.log

    def until(self, found, what: str):
        """What `found` gives other than None, the board's clock moved on until it does."""
        for _ in range(TICKS):
            if (got := found()) is not None:
                return got
            self.say("tick")
        raise AssertionError(f"it never {what}:\n{self.log}")

    def state(self) -> str:
        return [m[1] for line in self.lines if (m := STATE.search(line))][-1]

    @property
    def log(self) -> str:
        return "\n".join(self.lines[-60:])

    def close(self) -> None:
        self.run.stdin.close()
        assert self.run.wait(5) == 0, self.log

    def _taken(self) -> None:
        while (line := self.run.stdout.readline()) != ".\n":
            if not line:
                raise AssertionError(f"it stopped:\n{self.log}")
            line = line.rstrip("\n")
            if shown := re.fullmatch(r"lights: (\d+)", line):
                line = f"lights: {LIGHTS[int(shown[1])]}"
            elif line.startswith("sends: "):
                self.sent.append(decode(line.removeprefix("sends: ")))
            self.lines.append(line)


@pytest.fixture
def board(built):
    on_host = OnHost(built)
    on_host.ready()
    yield on_host
    on_host.close()


def _take(case, board: OnHost) -> None:
    """Take the board through `case`, as test_firmware.py takes one under QEMU."""
    turns: list[int] = []
    at = len(board.lines) - 1  # the last line of the log looked at
    said = len(board.sent)  # what it sent, looked at

    def sent(kind: Msg, fields: dict) -> None:
        def found():
            nonlocal said
            while said < len(board.sent):
                got, data = board.sent[said]
                said += 1
                if got is Msg.WAKE:
                    turns.append(data["turn"])
                if got is kind and matches(fields, data, turns):
                    return True
            return None

        board.until(found, f"sent {kind} {fields} ({case.name})")

    def next_line(wanted):
        return next((i for i in range(at + 1, len(board.lines)) if wanted(board.lines[i])),
                    None)

    for step in case.steps:
        if isinstance(step, Wake):
            board.say("wake")
            sent(Msg.WAKE, step.fields)
        elif isinstance(step, Hobo):
            board.hobo(step.kind, **resolved(step.fields, turns))
        elif isinstance(step, Speech):
            for _ in range(round(step.seconds / PIECE_SECONDS)):
                board.say(f"audio {int(RATE * PIECE_SECONDS) * 2}")
        elif isinstance(step, Becomes):
            at = board.until(lambda: next_line(STATE.search), f"came to {step.state}")
            came = STATE.search(board.lines[at])[1]
            assert came == step.state, (case.name, step, board.log)
        elif isinstance(step, Shows):
            at = board.until(lambda shows=step.lights: next_line(
                lambda line: line == f"lights: {shows}"), f"showed {step.lights} ({case.name})")
        elif isinstance(step, Sends):
            sent(step.kind, step.fields)
        elif isinstance(step, Wait):
            for _ in range(round(step.seconds / TICK_S)):
                board.say("tick")
        else:
            raise TypeError(f"a step it cannot take: {step}")


@pytest.mark.parametrize("case", CASES, ids=[case.name for case in CASES])
def test_a_turn_of_the_protocol(case, board):
    _take(case, board)
    assert board.state() == "idle", board.log


def test_the_turns_of_the_protocol_one_after_another(board):
    # As one board takes them all under QEMU: what one leaves is what the next begins with.
    for case in CASES:
        _take(case, board)
    # Each turn Hobo broke off on was said to have failed, once: not again at the end of what
    # Hobo said unasked after it.
    broke_off = sum(isinstance(step, Hobo) and step.kind is Msg.ERROR
                    for case in CASES for step in case.steps)
    assert sum("Hobo failed: " in line for line in board.lines) == broke_off, board.log


def test_what_it_logs_of_its_memory_is_whole(board):
    # With none of the tasks it looks for there, as here, it printed what was on the stack.
    memory = [line for line in board.lines if "memory free" in line]
    assert memory and memory[-1].endswith("stacks never used:"), memory


def _listening(board: OnHost) -> None:
    board.say("wake")
    assert board.state() == "listening" and board.sent[-1] == (Msg.WAKE, {"turn": 1})


def test_a_message_with_more_after_it_is_not_taken(board):
    # As json.loads refuses it, for the Python bindle.
    _listening(board)
    board.say('message {"type": "listening_end", "turn": 1} and more')
    assert board.state() == "listening"
    assert "not a protocol message" in board.lines[-1], board.log


@pytest.mark.parametrize("turn, taken", [
    ('"1"', False),  # not a number: of no turn it took, as to the Python bindle
    ("[1]", False),
    ("2", False),
    ("1.0", True),  # 1.0 == 1, in Python too
    ("null", True),  # of none, as one left out
])
def test_a_message_is_taken_only_for_this_turn_or_none(board, turn, taken):
    _listening(board)
    board.say(f'message {{"type": "listening_end", "turn": {turn}}}')
    assert board.state() == ("waiting" if taken else "listening"), board.log


def test_it_updates_when_hobo_says_so_between_turns(board):
    board.hobo(Msg.UPDATE, path="/firmware/one-fetch")
    assert board.lines[-3:] == ["lights: waiting", "link: stopped",
                                "update: fetching /firmware/one-fetch"], board.log


@pytest.mark.parametrize("path", [
    "firmware/one-fetch",  # not one on Hobo's address
    "/" + "x" * 200,  # longer than any Hobo gives
    None,
])
def test_an_update_that_is_not_one_is_let_pass(board, path):
    board.hobo(Msg.UPDATE, path=path)
    assert "not a path to fetch" in board.log and "update: fetching" not in board.log, board.log
    assert board.state() == "idle"


def test_an_update_in_a_turn_is_let_pass(board):
    # Hobo sends it before any turn: what came in one would cut it off.
    _listening(board)
    board.hobo(Msg.UPDATE, path="/firmware/one-fetch")
    assert "not updating in the middle of a turn" in board.log, board.log
    assert "update: fetching" not in board.log and board.state() == "listening"
