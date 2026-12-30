"""Sending to the user's phone: "send that to my phone", "text me the door code 4411".

A message from Hobo's Telegram bot (`telegram.Bot`), to its one user alone, [telegram]
user, so that nothing the model reads (a calendar invitation, a web page) can have it sent
anywhere else. It was an iMessage through Messages on the Mac, which sent to the user from
their own Apple ID, at times into another thread, and needed a script run on the Mac and
pictures put in ~/Pictures for it.

"That" is the reply before, as it was given (`answered`): copied by the model into an
argument it took a second or more, and came out in its own words. With the address of the
page or article it was about, if it was about one (`Info.read_last`).

The picture the camera took (`Vision.taken`) goes too: one taken in this command ("take a
picture and send it to my phone"), or in the one before, when "that" points at what was
seen or a picture is asked for by name. Not one from before when a new one is asked for
("take a picture"): it was sent as if just taken.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable

from ..telegram import BotAway, BotRefused, why
from .base import Tool, ToolError, answered, called, reason, utterance

log = logging.getLogger(__name__)

# A picture asked for by name: "send the picture to my phone".
PICTURE_WORDS = re.compile(r"\b(picture|photo|photograph|pic|image|snapshot|selfie)s?\b",
                           re.IGNORECASE)
# A new picture asked for: "take a picture and send it to me", "snap a photo".
TAKE_WORDS = re.compile(r"\b(take|snap|grab|shoot)\b", re.IGNORECASE)
# Passed as the text, these mean the reply before: "send that to my phone".
POINTING = {"that", "this", "it", "the answer", "your answer", "the last answer",
            "your last answer", "the reply", "the recipe", "the link", "the article"}


class Phone:
    """`send` sends a text, and a picture if there is one, to an address: `Bot.send`, to
    the user's chat with the bot, or a stand-in. `link` gives the address of what the reply
    before was about, or "". `pictures` gives the camera's last picture (`Vision.taken`);
    set where there is one."""

    def __init__(self, address: int | str,
                 send: Callable[[str, int | str, bytes], Awaitable[None]],
                 link: Callable[[], str] = str) -> None:
        self.address = address
        self.send = send
        self.link = link
        self.pictures: Callable[[], Awaitable[tuple[bytes, int] | None]] | None = None

    async def _picture(self, pointing: bool) -> tuple[bytes, int]:
        """The picture to send with the text, or b"" for none; and how many turns ago it was
        taken."""
        asked = bool(PICTURE_WORDS.search(utterance.get()))
        taken = await self.pictures() if self.pictures else None
        if taken is None:
            if asked:
                raise ToolError("No picture has been taken: call look, then send_to_phone "
                                "again.")
            return b"", 0
        picture, ago = taken
        if ago and asked and TAKE_WORDS.search(utterance.get()):
            raise ToolError("That picture was taken before: call look for a new one, then "
                            "send_to_phone again.")
        return (picture, ago) if ago == 0 or pointing or asked else (b"", 0)

    async def send_to_phone(self, text: str = "") -> str:
        text = str(text or "").strip()
        pointing = text.lower().strip(".!\"' ") in POINTING
        picture, ago = await self._picture(pointing or not text)
        if text and not pointing:
            message = text
        elif picture and ago == 0:
            message = ""  # the picture alone: what it shows is still being said
        elif others := [n for n in called.get() or [] if n != "send_to_phone"]:
            # The model called the look-up and this side by side, before it had what it
            # found: the reply before would be sent in its place.
            raise ToolError(f"Nothing was sent. Call send_to_phone again with text: what "
                            f"{', '.join(dict.fromkeys(others))} found that the user asked "
                            f"for, as they should read it.")
        else:
            message = answered.get().strip()
            if not message and not picture:
                raise ToolError("There is nothing said before to send: ask the user what to "
                                "send.", final=True)
            if message and (link := self.link()) and link not in message:
                message = f"{message}\n{link}"
        try:
            await self.send(message, self.address, picture)
        except (BotAway, BotRefused, TimeoutError) as e:
            log.warning("could not send to the phone: %s", reason(e))
            raise ToolError(why(e), final=True) from e
        log.info("sent to the phone: %r%s", message,
                 f", with a picture ({len(picture) // 1000} kB)" if picture else "")
        if picture:
            return ("OK: sent the picture" + (" and the text" if message else "")
                    + " to the user's phone.")
        return "OK: sent to the user's phone."

    def tools(self) -> list[Tool]:
        return [Tool(
            "send_to_phone",
            "Send a text message, or the camera's picture, to the user's own phone: \"send "
            "that to my phone\" (leave text out: your last answer is sent), \"text me the "
            "door code 4411\".",
            {
                "type": "object",
                "properties": {
                    "text": {"type": "string",
                             "description": "What to send, when the user said what or it "
                                            "is found this turn; leave out to send your "
                                            "last answer"},
                },
            },
            self.send_to_phone,
            acts=True,
        )]
