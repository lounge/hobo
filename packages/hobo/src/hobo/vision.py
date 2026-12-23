"""Sight: a picture from the bindle's camera, and a vision model's answer about it.

The model that takes the commands need not be one that sees, and the ones that do are
slower at the rest. So the picture goes to a model of its own (`[vision] model`), and
only its answer, as text, to the one that talks.

It looks through the camera of the bindle that is asked, or of the room named in what
was said ("what do you see in the bedroom"), from any bindle (`_camera`). Asked from no
bindle, as the Telegram chat is, the one camera there is, or the room's that is named; or,
with a picture sent from there (`shown`), at that. The last picture sent is kept, in memory
alone, for `KEEP_SENT_S` (`keep_sent`): "what was in the photo I sent?" looks at it, from
any bindle.

The last picture each asker had taken is kept in memory, never on disk, for "send it to
my phone" (`taken`): in the command it was taken in, or the one after."""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING

from .config import VisionConfig
from .heard import asks_about_sent, rooms_to_look_in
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
KEEP_SENT_S = 3600  # how long a picture sent from the phone can be asked about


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
        # The last picture sent from the phone, with when (time.time(), which goes on while
        # a Mac sleeps): see `keep_sent`.
        self._sent: tuple[float, bytes] | None = None
        self.now: Callable[[], float] = time.time

    def keep_sent(self, picture: bytes) -> None:
        """Keep `picture`, sent from the phone, for `KEEP_SENT_S`, for a look from anywhere
        that points at it. In memory alone, and only the last one."""
        self._sent = (self.now(), picture)

    def _kept_sent(self) -> bytes:
        """The picture last sent from the phone, if it is not too old; b"" if not."""
        if self._sent and self.now() - self._sent[0] <= KEEP_SENT_S:
            return self._sent[1]
        self._sent = None  # let go of
        return b""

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

    async def taken(self, who: str | None = None,
                    turn: int | None = None) -> tuple[bytes, int] | None:
        """The picture last taken for `who`, a bindle or the Telegram chat, through
        whichever camera, and how many of its turns ago, from `turn`: 0 in this one, 1 in
        the one before. Both are the turn's being answered (`asker`, `turn_number`) unless
        given, as by the chat once its turn is over. None for none, or one older, which is
        let go of then. One being taken now is waited for."""
        who = asker.get() if who is None else who
        if (taking := self._taking.get(who)) is not None:
            try:
                await asyncio.wait_for(taking.wait(), TAKING_S)
            except TimeoutError:
                return None
        taken_in, picture = self._taken.get(who, (0, b""))
        ago = (turn_number.get() if turn is None else turn) - taken_in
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
        the one camera there is. Raises ToolError, saying where the cameras are, or which
        rooms were named alike ("the bedroom", of Bedroom 1 and Bedroom 2): one was taken
        at random, and it may not be the one the user meant to be seen."""
        if self.bindles is None:
            return who
        bindles = self.bindles()
        cameras = {name: room for name, (room, camera) in bindles.items() if camera}
        where = (f" There are cameras in: {', '.join(sorted(set(cameras.values())))}."
                 if any(cameras.values()) else "")
        named = rooms_to_look_in(utterance.get(), {room for room, _ in bindles.values()})
        if len(named) > 1:  # "the bedroom", of two: one of them with a camera is the one
            named = [room for room in named if room in cameras.values()] or named
        if len(named) > 1:
            raise ToolError(f"Ask the user which room to look in: {' or '.join(named)}.",
                            final=True)
        if named:
            room = named[0]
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
        if (not sent and asks_about_sent(utterance.get())
                and not (sent := self._kept_sent())):
            raise ToolError("No picture has been sent from the phone in the last hour.",
                            final=True)
        bindle = "the picture sent" if sent else self._camera(who)
        taking = self._taking[who] = asyncio.Event()
        try:
            picture = sent or await self.see(bindle)
        except LookError as e:
            raise ToolError(f"Could not look: {e}.", final=True) from None
        else:
            if sent:
                # Not the camera's, for `send_to_phone`: "take a picture and send it to me",
                # with the model calling that alone, sent the user's own picture back. Nor
                # is the camera's before it what "send that to my phone" now means.
                self._taken.pop(who, None)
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
