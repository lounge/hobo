"""Sight: a picture from the bindle's camera, and a vision model's answer about it.

The model that takes the commands need not be one that sees, and the ones that do are
slower at the rest. So the picture goes to a model of its own (`[vision] model`), and
only its answer, as text, to the one that talks.

It looks through the camera of the bindle that is asked, or of the room named in what
was said ("what do you see in the bedroom"), from any bindle (`_camera`). Asked from no
bindle, as the Telegram chat is, the one camera there is, or the room's that is named; or,
with a picture sent from there (`shown`), at that.

The last picture each asker had taken is kept in memory, never on disk, for "send it to
my phone" (`taken`): in the command it was taken in, or the one after."""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING

from .config import VisionConfig
from .heard import room_to_look_in
from .tools.base import Tool, ToolError, asker, say, shown, turn_number, utterance

if TYPE_CHECKING:
    from .pipeline import Session

log = logging.getLogger(__name__)

SYSTEM = ("You are the eyes of a voice assistant in a home. You are shown a picture its camera "
          "has just taken. Answer the question about it in one or two short, plain sentences. "
          "No lists, no markdown. If the picture does not show it, say so. Taking the picture, "
          "and sending it on, is done for you: say only what it shows.")
MAX_TOKENS = 200  # it is spoken, so it is short
TAKING_S = 10  # the most a picture being taken is waited for, to send it


class LookError(Exception):
    """No picture: there is no camera, or it did not give one."""


def picture_type(picture: bytes) -> str | None:
    """What kind of picture the bytes are, as far as a model is sent it: JPEG or PNG."""
    if picture[:2] == b"\xff\xd8":
        return "image/jpeg"
    if picture[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    return None


class Vision:
    def __init__(self, cfg: VisionConfig, client, extra_body: dict | None = None,
                 describe: Callable[[bytes, str], Awaitable[str]] | None = None) -> None:
        self.cfg, self.client, self.extra_body = cfg, client, extra_body
        # Takes a picture through the bindle of that name; raises LookError. Set by
        # `reach`, or by a stand-in.
        self.see: Callable[[str], Awaitable[bytes]] | None = None
        # The bindles connected now, by name, each with its room ("" if it has not said)
        # and whether it has a camera: set by `reach`. Without, as for a stand-in of `see`,
        # the bindle asked is looked through.
        self.bindles: Callable[[], dict[str, tuple[str, bool]]] | None = None
        self._sessions: Mapping[str, Session] = {}  # the bindles, once `reach` has them
        self._describe = describe or self._ask_model  # a stand-in, in the pretend home
        # Each bindle's last picture, with the turn it was taken in; and the ones being
        # taken now, for "take a picture and send it to my phone", whose two tools start
        # side by side.
        self._taken: dict[str, tuple[int, bytes]] = {}
        self._taking: dict[str, asyncio.Event] = {}

    def reach(self, sessions: Mapping[str, Session]) -> None:
        """Look through the cameras of the bindles connected now, by their id, as whoever
        has them keeps them (`Engine.sessions`)."""
        self._sessions = sessions
        self.see = self._see
        self.bindles = lambda: {name: (s.room, s.camera) for name, s in sessions.items()}

    async def _see(self, bindle: str) -> bytes:
        """A picture through the camera of the bindle that is being talked to."""
        session = self._sessions.get(bindle)
        if session is None:
            raise LookError("the bindle is not connected")
        return await session.look()

    async def taken(self) -> tuple[bytes, int] | None:
        """The picture last taken for this asker, a bindle or the Telegram chat, through
        whichever camera, and how many of its turns ago: 0 in this one, 1 in the one
        before. None for none, or one older, which is let go of then. One being taken now
        is waited for."""
        who = asker.get()
        if (taking := self._taking.get(who)) is not None:
            try:
                await asyncio.wait_for(taking.wait(), TAKING_S)
            except TimeoutError:
                return None
        turn, picture = self._taken.get(who, (0, b""))
        ago = turn_number.get() - turn
        if not picture or not 0 <= ago <= 1:
            self._taken.pop(who, None)
            return None
        return picture, ago

    async def _ask_model(self, picture: bytes, question: str) -> str:
        kind = picture_type(picture)
        if kind is None:
            raise ToolError("The camera sent something that is not a picture.", final=True)
        url = f"data:{kind};base64,{base64.b64encode(picture).decode()}"
        aloud, answer = say.get(), ""
        try:
            # Streamed, so that the first sentence is spoken while the next is written.
            stream = await self.client.chat.completions.create(
                model=self.cfg.model, temperature=0.0, max_tokens=MAX_TOKENS,
                extra_body=self.extra_body or None, stream=True,
                messages=[
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": [
                        {"type": "text", "text": question},
                        {"type": "image_url", "image_url": {"url": url}}]},
                ])
            async for chunk in stream:
                piece = chunk.choices[0].delta.content if chunk.choices else None
                if piece:
                    answer += piece
                    if aloud:
                        aloud(piece)
        except Exception as e:  # noqa: BLE001 - whatever the model server made of it
            log.warning("the vision model %s did not answer: %s", self.cfg.model, e)
            if answer.strip():  # part of it has been said: that is the answer, then
                return answer.strip()
            raise ToolError("The model that looks at pictures did not answer.",
                            final=True) from None
        return answer.strip() or "Nothing could be made out."

    def _camera(self, who: str) -> str:
        """The bindle to look through for `who`, which asked: the one in the room named in
        what was said; or its own; or, for an asker that is no bindle (the Telegram chat),
        the one camera there is. Raises ToolError, saying where the cameras are."""
        if self.bindles is None:
            return who
        bindles = self.bindles()
        cameras = {name: room for name, (room, camera) in bindles.items() if camera}
        where = (f" There are cameras in: {', '.join(sorted(set(cameras.values())))}."
                 if any(cameras.values()) else "")
        room = room_to_look_in(utterance.get(), {room for room, _ in bindles.values()})
        if room:
            if cameras.get(who) == room:  # its own, of two in that room
                return who
            if there := [name for name, r in cameras.items() if r == room]:
                return there[0]
            raise ToolError(f"There is no camera in the {room}.{where}", final=True)
        if who in cameras:
            return who
        if who in bindles:
            raise ToolError(f"This bindle has no camera.{where}", final=True)
        if len(cameras) == 1:
            return next(iter(cameras))
        if not cameras:
            raise ToolError("No bindle with a camera is connected.", final=True)
        raise ToolError(f"Ask the user which room to look in.{where}", final=True)

    async def look(self, question: str | None = "") -> str:
        if self.see is None:
            raise ToolError("There is no camera to look through here.", final=True)
        who = asker.get()
        sent = shown.get()
        bindle = "the picture sent" if sent else self._camera(who)
        taking = self._taking[who] = asyncio.Event()
        try:
            picture = sent or await self.see(bindle)
        except LookError as e:
            raise ToolError(f"Could not look: {e}.", final=True) from None
        else:
            self._taken[who] = (turn_number.get(), picture)
        finally:
            if self._taking.get(who) is taking:
                del self._taking[who]
            taking.set()
        # What the person said, where it is known, and not the model's wording of it:
        # it turned "what am I holding?" into "what do you see".
        question = " ".join((utterance.get() or str(question or "")).split())
        question = question or "What do you see?"
        answer = await self._describe(picture, question)
        log.info("looked through %s (%d kB): %r -> %r", bindle, len(picture) // 1000,
                 question, answer)
        return answer

    def tools(self) -> list[Tool]:
        return [Tool(
            "look",
            "Look through the camera now: this is how you see. For \"what do you see\" or "
            "\"what are you seeing\", who is there, what the user is holding up. Never ask "
            "what to look for: call it.",
            {
                "type": "object",
                "properties": {"question": {"type": "string",
                                            "description": "What to find out from the picture"}},
            },
            self.look,
            speaks=True,
        )]
