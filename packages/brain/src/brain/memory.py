"""Long-term memory: notes the user asked to have remembered, kept across restarts."""

from __future__ import annotations

import json
from pathlib import Path

from .config import write_private
from .tools.base import Tool, ToolError, match_name

MEMORY_FILE = "memory.json"
MAX_NOTES = 50  # every note is in every prompt, so the list has to stay short


class Memory:
    """Shared by all satellites. Without a path nothing is written to disk."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.notes: list[str] = []
        if path and path.exists():
            self.notes = [str(n) for n in json.loads(path.read_text())]

    def _save(self) -> None:
        if self.path:
            write_private(self.path, json.dumps(self.notes, ensure_ascii=False, indent=1))

    async def remember(self, note: str) -> str:
        note = " ".join(note.split())
        if not note:
            raise ToolError("Nothing to remember: give the note.")
        if note.casefold() in (n.casefold() for n in self.notes):
            return f"OK: already remembered: {note}"
        if len(self.notes) >= MAX_NOTES:
            raise ToolError("Memory is full. Ask the user which note to forget first.", final=True)
        self.notes.append(note)
        self._save()
        return f"OK: remembered: {note}"

    async def forget(self, note: str) -> str:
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
