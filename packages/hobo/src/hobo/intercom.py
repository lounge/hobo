"""Words said in another room, through the bindle there: "tell the kitchen dinner is ready".

They are said as a timer is when it runs out (`Session.announce`): after the chime, once
nobody is talking to that bindle and its speaker is quiet. So the tool does not wait for
them: someone in the kitchen may be asking for music, and the one who asked would wait
in silence meanwhile."""

from __future__ import annotations

import logging
from collections.abc import Callable

from .tools.base import Tool, ToolError, asker, here, match_name

log = logging.getLogger(__name__)

# Said for a room, these mean every room with a bindle in it but the one asked.
EVERYWHERE = {"all", "all rooms", "all the rooms", "every room", "everywhere", "everyone",
              "everybody", "whole home", "whole house", "the whole house", "home", "house"}


class Intercom:
    def __init__(self) -> None:
        # The bindles connected now, by name, each with the room it is in ("" if it has
        # not said). Set by whoever has the bindles (`Engine`).
        self.bindles: Callable[[], dict[str, str]] = dict
        # Has the bindle of that name say the text, when it can, and returns at once.
        self.tell: Callable[[str, str], None] | None = None

    async def announce(self, message: str = "", room: str = "") -> str:
        message = " ".join(str(message).split()).strip("\"' ")
        if not message:
            raise ToolError("Nothing to say was given: ask the user what to say.")
        bindles = self.bindles()
        if self.tell is None or not bindles:
            raise ToolError("There is no bindle connected to say it on.", final=True)
        # A bindle that has not said its room goes by its own name.
        where = {name: room_ or name for name, room_ in bindles.items()}
        if " ".join(str(room).lower().split()) in EVERYWHERE:
            to = [name for name in bindles if name != asker.get()]
            if not to:
                raise ToolError("There is no bindle in another room to say it on.",
                                final=True)
        else:
            found = match_name(str(room), set(where.values()), lambda r: r)
            if found is None:
                rooms = ", ".join(sorted(set(where.values())))
                raise ToolError(f"There is no bindle in {room or 'that room'}. "
                                f"There is one in: {rooms}.", final=True)
            # Every bindle there, if a room has more than one.
            to = [name for name, r in where.items() if r == found]
        # Who it is from, so far as Hobo knows: the room of the bindle it was asked of.
        text = f"From the {here.get()}: {message}" if here.get() else message
        for name in to:
            self.tell(name, text)
        rooms = sorted({where[name] for name in to})
        log.info("to be said in %s: %r", ", ".join(rooms), text)
        return f"OK: it will be said in {', '.join(rooms)} as soon as nobody is talking there"

    def tools(self) -> list[Tool]:
        return [Tool(
            "announce",
            "Say a message aloud to the people in another room, through the speaker "
            "there: \"tell the kitchen dinner is ready\", \"tell everyone we are leaving\".",
            {
                "type": "object",
                "properties": {
                    "room": {"type": "string",
                             "description": "The room to say it in, or 'everywhere'"},
                    "message": {"type": "string",
                                "description": "What to say there, as the user would say "
                                               "it to them: 'dinner is ready'"},
                },
                "required": ["room", "message"],
            },
            self.announce,
        )]
