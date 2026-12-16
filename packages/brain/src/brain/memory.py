"""Long-term memory: notes the user asked to have remembered, kept across restarts."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from .config import write_private
from .tools.base import Tool, ToolError, match_name

log = logging.getLogger(__name__)

MEMORY_FILE = "memory.json"
MAX_NOTES = 50  # every note is in every prompt, so the list has to stay short


class Memory:
    """Shared by all satellites. Without a path nothing is written to disk."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.notes: list[str] = []
        self._load()

    def _load(self) -> None:
        """Read the notes from disk. Done again before each change, because brain-cli
        running beside the brain keeps its own copy and may have changed the file."""
        if not self.path or not self.path.exists():
            return
        try:
            notes = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(notes, list):
                raise TypeError("not a list of notes")
        except (OSError, ValueError, TypeError) as e:
            self._set_aside(e)
            return
        self.notes = [str(n) for n in notes]

    def _set_aside(self, problem: Exception) -> None:
        # A file that cannot be read must not stop the brain, nor be overwritten by the
        # next note: it is kept under another name for the person to look at.
        aside = self.path.with_name(f"{self.path.name}.damaged-{time.strftime('%Y%m%d-%H%M%S')}")
        try:
            self.path.replace(aside)
        except OSError:
            log.warning("%s cannot be read (%s) nor moved aside; new notes will not be saved",
                        self.path, problem)
            self.path = None
            return
        log.warning("%s cannot be read (%s); kept as %s, carrying on with the notes known",
                    self.path, problem, aside.name)

    def _save(self) -> None:
        if self.path:
            write_private(self.path, json.dumps(self.notes, ensure_ascii=False, indent=1))

    async def remember(self, note: str) -> str:
        note = " ".join(note.split())
        if not note:
            raise ToolError("Nothing to remember: give the note.")
        self._load()
        if note.casefold() in (n.casefold() for n in self.notes):
            return f"OK: already remembered: {note}"
        if len(self.notes) >= MAX_NOTES:
            raise ToolError("Memory is full. Ask the user which note to forget first.", final=True)
        self.notes.append(note)
        self._save()
        return f"OK: remembered: {note}"

    async def forget(self, note: str) -> str:
        self._load()
        found = match_name(note, self.notes, str)
        if found is None:
            known = "; ".join(self.notes) or "none"
            raise ToolError(f"No remembered note like '{note}'. Remembered notes: {known}")
        self.notes.remove(found)
        self._save()
        return f"OK: forgot: {found}"

    def describe(self) -> str:
        """The notes, for the system prompt."""
        if not self.notes:
            return ""
        return "\n".join(["Notes the user asked you to remember:", *(f"- {n}" for n in self.notes)])

    def tools(self) -> list[Tool]:
        return [
            Tool(
                "remember",
                "Save a note for later conversations. Only when the user asks you to "
                "remember something.",
                {
                    "type": "object",
                    "properties": {"note": {"type": "string",
                                            "description": "The fact as one full sentence"}},
                    "required": ["note"],
                },
                self.remember,
            ),
            Tool(
                "forget",
                "Delete a remembered note. Only when the user asks you to forget it.",
                {
                    "type": "object",
                    "properties": {"note": {"type": "string",
                                            "description": "The note as listed"}},
                    "required": ["note"],
                },
                self.forget,
            ),
        ]
