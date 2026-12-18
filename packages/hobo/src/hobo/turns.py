"""The last turns heard and answered, kept in a file so that the dashboard still has
them, and its chart something to draw, after Hobo has been started again."""

from __future__ import annotations

import json
import logging
import os
from collections import deque
from pathlib import Path

log = logging.getLogger(__name__)

TURNS_FILE = "turns.jsonl"
KEPT_TURNS = 50  # the last commands answered, which the dashboard shows


class KeptTurns(deque):
    """The last turns, each also written to `path` as a line of JSON when it is added
    (`append`). The file is added to, and written anew with the last of them once it
    holds twice as many, so that it does not grow for ever. A file that cannot be
    written costs the turns after a restart and nothing else."""

    def __init__(self, path: Path, kept: int = KEPT_TURNS) -> None:
        super().__init__(self._read(path), maxlen=kept)
        self.path = path
        self._lines = len(self)  # in the file, about: it is tidied when there are many
        self._failed = False

    @staticmethod
    def _read(path: Path) -> list[dict]:
        turns = []
        try:
            with path.open(encoding="utf-8") as lines:
                for line in lines:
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
        return turns

    def append(self, turn: dict) -> None:
        super().append(turn)
        try:
            if self._lines >= 2 * (self.maxlen or KEPT_TURNS):
                self._tidy()
            else:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as out:
                    out.write(json.dumps(turn, ensure_ascii=False) + "\n")
                self._lines += 1
            self._failed = False
        except (OSError, TypeError, ValueError) as e:
            if not self._failed:  # said once, not at every turn
                log.warning("turns are not kept in %s (%s)", self.path, e)
            self._failed = True

    def _tidy(self) -> None:
        """Write the file anew with the turns held here, the latest included."""
        new = self.path.with_name(f".{self.path.name}.tmp")
        with new.open("w", encoding="utf-8") as out:
            for turn in self:
                out.write(json.dumps(turn, ensure_ascii=False) + "\n")
        os.replace(new, self.path)
        self._lines = len(self)
