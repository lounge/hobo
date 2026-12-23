"""The last turns heard and answered, kept in a file so that the dashboard still has
them, and its chart something to draw, after Hobo has been started again."""

from __future__ import annotations

import json
import logging
import os
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING

from .config import write_private

if TYPE_CHECKING:
    from .llm import Answer

log = logging.getLogger(__name__)

TURNS_FILE = "turns.jsonl"
KEPT_TURNS = 50  # the last commands answered, which the dashboard shows
KEPT_RESULT = 2000  # characters of what each tool gave, as the dashboard shows it


def kept_turn(bindle: str, heard: str, turn: Answer, *, stt_ms: float,
              first_audio_ms: float | None, total_ms: float, reply: str | None = None,
              chat: bool = False) -> dict:
    """A turn as the dashboard shows it, and `KeptTurns` keeps it: what was heard and
    answered (`reply`, where that is not the turn's own), each tool with what it gave, and
    how long each step took, in ms from the end of what was said. For the Telegram chat
    (`chat`), from the message's coming, which has nothing to hear and no voice:
    `stt_ms` is what taking it in took (a picture's download), and `first_audio_ms`
    None."""
    kept = {
        "at": time.time(), "bindle": bindle, "heard": heard,
        "reply": turn.reply if reply is None else reply,
        # The reply as the conversation keeps it, where rude mode said it otherwise.
        "kept": turn.kept if turn.kept != turn.reply else "",
        "tools": [{"name": c.name, "ok": c.ok, "arguments": c.arguments,
                   "result": c.result[:KEPT_RESULT], "ms": c.took * 1000}
                  for c in turn.calls],
        "stt_ms": stt_ms,
        "tool_ms": None if turn.first_tool_at is None else stt_ms + turn.first_tool_at * 1000,
        "done_ms": None if turn.done_at is None else stt_ms + turn.done_at * 1000,
        "first_audio_ms": first_audio_ms, "total_ms": total_ms,
    }
    if chat:  # a bindle's turn leaves it out, as one kept before it was sent does
        kept["chat"] = True
    return kept


class KeptTurns(deque):
    """The last turns, each also written to `path` as a line of JSON when it is added
    (`append`). The file is added to, and written anew with the last of them once it
    holds twice as many, so that it does not grow for ever. A file that cannot be
    written costs the turns after a restart and nothing else.

    It holds what was said in the home, so it is its owner's alone to read, as the
    other files Hobo keeps are."""

    def __init__(self, path: Path, kept: int = KEPT_TURNS) -> None:
        turns, lines = self._read(path)
        super().__init__(turns, maxlen=kept)
        self.path = path
        # The lines in the file, not the turns kept from it: counted from those, it was
        # only tidied after one run of Hobo had added twice as many, and a run that
        # added fewer left it longer for the next.
        self._lines = lines
        self._failed = False
        try:
            os.chmod(path, 0o600)  # one written before it was kept private
        except OSError:
            pass  # not there yet; or not ours to change, and then it is only read

    @staticmethod
    def _read(path: Path) -> tuple[list[dict], int]:
        """The turns in the file, and how many lines it has."""
        turns, count = [], 0
        try:
            with path.open(encoding="utf-8") as lines:
                for line in lines:
                    count += 1
                    try:
                        turn = json.loads(line)
                    except ValueError:
                        continue  # cut off half-way when Hobo was stopped: the rest is good
                    if isinstance(turn, dict):
                        turns.append(turn)
        except FileNotFoundError:
            pass
        except OSError as e:
            log.warning("the turns kept in %s cannot be read (%s)", path, e)
        return turns, count

    def append(self, turn: dict) -> None:
        super().append(turn)
        try:
            if self._lines >= 2 * (self.maxlen or KEPT_TURNS):
                self._tidy()
            else:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                made = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                with open(made, "a", encoding="utf-8") as out:
                    out.write(json.dumps(turn, ensure_ascii=False) + "\n")
                self._lines += 1
            self._failed = False
        except (OSError, TypeError, ValueError) as e:
            if not self._failed:  # said once, not at every turn
                log.warning("turns are not kept in %s (%s)", self.path, e)
            self._failed = True

    def _tidy(self) -> None:
        """Write the file anew with the turns held here, the latest included."""
        write_private(self.path, "".join(json.dumps(turn, ensure_ascii=False) + "\n"
                                         for turn in self))
        self._lines = len(self)
