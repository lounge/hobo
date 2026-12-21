"""Sending to the user's phone: "send that to my phone", "text me the door code 4411".

An iMessage, through Messages on the Mac Hobo runs on: iCloud has no way in for messages
from elsewhere. It goes to one address alone, [icloud] phone, so that nothing the model
reads (a calendar invitation, a web page) can have it sent anywhere else.

"That" is the reply before, as it was given (`answered`): copied by the model into an
argument it took a second or more, and came out in its own words. With the address of the
page or article it was about, if it was about one (`Info.read_last`).

The picture the camera took (`Vision.taken`) goes too: one taken in this command ("take a
picture and send it to my phone"), or in the one before, when "that" points at what was
seen or a picture is asked for by name.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from .base import Tool, ToolError, answered, called, utterance

log = logging.getLogger(__name__)

# The text and the address come in as arguments, never written into the script: a quote in
# either would otherwise end the string, and what came after it would be run.
# A picture is the file named third, sent before the text, which reads as its caption.
SCRIPT = """on run argv
    set thePicture to missing value
    if (count of argv) > 2 then set thePicture to (item 3 of argv) as POSIX file
    tell application "Messages"
        set theService to 1st account whose service type = iMessage
        set theBuddy to participant (item 2 of argv) of theService
        if thePicture is not missing value then send thePicture to theBuddy
        if (item 1 of argv) is not "" then send (item 1 of argv) to theBuddy
    end tell
end run"""
WAIT_S = 20  # the first send waits for Messages to start
# Where a picture is put for Messages to send. Messages has been known to give up on a file
# sent by a script from elsewhere ("Not Delivered"), and to send one from the Pictures
# folder. Deleted once Messages has had time to copy it to its own (`FORGET_S`).
PICTURES = Path.home() / "Pictures" / "Hobo"
FORGET_S = 120
# A picture asked for by name: "send the picture to my phone".
PICTURE_WORDS = re.compile(r"\b(picture|photo|photograph|pic|image|snapshot|selfie)s?\b",
                           re.IGNORECASE)
# Passed as the text, these mean the reply before: "send that to my phone".
POINTING = {"that", "this", "it", "the answer", "your answer", "the last answer",
            "your last answer", "the reply", "the recipe", "the link", "the article"}


class SendFailed(Exception):
    """Messages would not send it: what osascript said."""


def arguments(script: str, *argv: str) -> list[str]:
    """osascript's command line for `script` run with `argv`. Its options end at `--`: a
    text that began with "-" ("- milk", "-5 degrees") was otherwise taken for one, and
    with "-e" for more script, which could run anything (`do shell script`)."""
    return ["osascript", "-e", script, "--", *argv]


async def osascript(text: str, to: str, picture: bytes = b"") -> None:
    files = []
    if picture:
        files.append(_put(picture))
    process = await asyncio.create_subprocess_exec(
        *arguments(SCRIPT, text, to, *map(str, files)),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _, said = await asyncio.wait_for(process.communicate(), WAIT_S)
    except TimeoutError:
        process.kill()
        raise
    finally:
        # Messages copies the file when it sends it, after the script has returned.
        for file in files:
            asyncio.get_running_loop().call_later(FORGET_S, file.unlink, True)
    if process.returncode:
        raise SendFailed(said.decode(errors="replace").strip())


def _put(picture: bytes) -> Path:
    """The picture, as a file of its own in `PICTURES`; and any left there by a Hobo that
    stopped before it deleted them, deleted."""
    from ..vision import picture_type

    PICTURES.mkdir(parents=True, exist_ok=True)
    for old in PICTURES.glob("hobo-*"):
        if time.time() - old.stat().st_mtime > FORGET_S:
            old.unlink(missing_ok=True)
    suffix = ".png" if picture_type(picture) == "image/png" else ".jpg"
    file = PICTURES / f"hobo-{time.time_ns()}{suffix}"
    file.write_bytes(picture)
    file.chmod(0o600)
    return file


def why(said: str) -> str:
    """What osascript said, in words that say what to do."""
    if "-1743" in said or "Not authorized" in said:
        return ("Hobo may not use Messages yet. On the Mac, in System Settings, Privacy & "
                "Security, Automation, let what runs Hobo control Messages.")
    if "-1728" in said or "account" in said.lower():
        return "Messages on the Mac is not signed in to iMessage."
    return f"Messages could not send it ({said or 'no reason given'})."


class Phone:
    """`send` sends a text, and a picture if there is one, to an address: `osascript`, or a
    stand-in. `link` gives the address of what the reply before was about, or "".
    `pictures` gives the camera's last picture (`Vision.taken`); set where there is one."""

    def __init__(self, address: str,
                 send: Callable[[str, str, bytes], Awaitable[None]] = osascript,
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
        except SendFailed as e:
            log.warning("could not send to the phone: %s", e)
            raise ToolError(why(str(e)), final=True) from e
        except TimeoutError as e:
            raise ToolError("Messages did not answer.", final=True) from e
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
        )]
