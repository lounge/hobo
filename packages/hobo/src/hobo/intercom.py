"""Words said in another room, through the bindle there: "tell the kitchen dinner is ready".

They are said as a timer is when it runs out (`Session.announce`): after the chime, once
nobody is talking to that bindle and its speaker is quiet. So the tool does not wait for
them: someone in the kitchen may be asking for music, and the one who asked would wait
in silence meanwhile."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from .tools.base import Tool, ToolError, asker, here, match_name

if TYPE_CHECKING:
    from .bindles import Bindles

log = logging.getLogger(__name__)

# Said for a room, these mean every room with a bindle in it but the one asked.
EVERYWHERE = {"all", "all rooms", "all the rooms", "every room", "everywhere", "everyone",
              "everybody", "whole home", "whole house", "the whole house", "home", "house"}
# How long words for another room wait for its bindle to come back, should it go away
# before they were said: one on Wi-Fi is back within seconds, under a newer connection.
TELL_WITHIN_SECONDS = 60.0
TELL_LOOK_EVERY_SECONDS = 0.5


class Intercom:
    def __init__(self) -> None:
        # The bindles connected now, by name, each with the room it is in ("" if it has
        # not said). Set by `reach`, or by a stand-in.
        self.bindles: Callable[[], dict[str, str]] = dict
        # Has the bindle of that name say the text, when it can, and returns at once.
        self.tell: Callable[[str, str], None] | None = None
        self._sessions: Bindles = {}  # the bindles, once `reach` has them
        self._telling: set[asyncio.Task] = set()  # what is to be said on another bindle

    def reach(self, sessions: Bindles) -> None:
        """Say things on the bindles connected now, by their id, as whoever has them keeps
        them (`Engine.sessions`): looked at again each time, so that one that went away
        and came back under a newer connection is found there."""
        self._sessions = sessions
        self.bindles = lambda: {name: s.room for name, s in sessions.items()}
        self.tell = self._tell

    def _tell(self, bindle: str, text: str) -> None:
        """Have a bindle say what was asked of another, when it can: if it goes away
        first, when it comes back, unless that takes too long."""
        async def tell() -> None:
            give_up, tried = time.monotonic() + TELL_WITHIN_SECONDS, None
            while True:
                session = self._sessions.get(bindle)
                if session is not None and session is not tried:
                    if await session.announce(text):
                        return
                    if not session.closed:
                        return  # it could not say it, and said so (`announce`)
                    tried = session  # its next connection is to say it, not this one
                if time.monotonic() >= give_up:
                    log.warning("[%s] went away before %r was said", bindle, text)
                    return
                await asyncio.sleep(TELL_LOOK_EVERY_SECONDS)

        task = asyncio.create_task(tell())
        self._telling.add(task)  # kept, as the loop keeps only a weak reference
        task.add_done_callback(self._told)

    def _told(self, task: asyncio.Task) -> None:
        """A message for another room is through: one that failed says so now, and not as
        a line at exit about a task nobody looked at."""
        self._telling.discard(task)
        if not task.cancelled() and (e := task.exception()):
            log.error("could not say a message from another room", exc_info=e)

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
            found = match_name(str(room), set(where.values()), lambda r: r,
                               rooms=True)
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
            acts=True,
        )]
