"""Hobo's own Telegram bot, which "send that to my phone" sends through (`tools/phone.py`),
to one person alone, `[telegram] user`.

Bot chats are not end-to-end encrypted: Telegram keeps what passes through them, the
camera's pictures too. The token is in every address the API is called at, so it is taken
out of what is said of a failure (`Bot._call`), which goes to the log.
"""

from __future__ import annotations

from typing import Any

import aiohttp

API = "https://api.telegram.org"
POLL_S = 50  # how long Telegram holds a getUpdates open with nothing to give
SEND_S = 30  # the longest a send, or any other call, is waited for
MOST_TEXT = 4096  # characters in one message, as Telegram takes it
MOST_CAPTION = 1024  # under a picture


class BotAway(Exception):
    """Telegram could not be reached, or answered with what is no answer of the API's."""


class BotRefused(Exception):
    """Telegram refused the call: `status` is its HTTP status, `said` its description.
    `retry_after` is how long it asks to be left, for too many calls."""

    def __init__(self, status: int, said: str, retry_after: float = 0.0) -> None:
        super().__init__(f"{status} {said}".strip())
        self.status, self.said, self.retry_after = status, said, retry_after


def why(e: Exception) -> str:
    """What a failed send means, in words that say what to do."""
    if isinstance(e, BotRefused):
        if e.status == 401:
            return ("Telegram refused Hobo's bot token: run `uv run hobo-telegram-setup` "
                    "again.")
        if e.status == 403:
            return ("The user has stopped Hobo's bot in Telegram: they are to open it and "
                    "press Start again.")
        if "chat not found" in e.said.lower():
            return ("Telegram does not know the user's chat with the bot: run `uv run "
                    "hobo-telegram-setup` again.")
        return f"Telegram did not send it ({e.said or e.status})."
    if isinstance(e, TimeoutError):
        return "Telegram did not answer."
    return "Telegram could not be reached."


def _pieces(text: str, most: int = MOST_TEXT) -> list[str]:
    """`text` in messages Telegram takes: cut at a line's end, else at a space, before the
    most it takes in one."""
    text, pieces = text.strip(), []
    while len(text) > most:
        cut = text.rfind("\n", 0, most + 1)
        if cut <= 0:
            cut = text.rfind(" ", 0, most + 1)
        if cut <= 0:
            cut = most
        pieces.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return [*pieces, text] if text else pieces


class Bot:
    """The Bot API, for Hobo's bot, by its `token`: the few calls Hobo makes, on aiohttp,
    which Hobo has already. `close` closes its connections."""

    def __init__(self, token: str, api: str = API) -> None:
        self.token, self.api = token, api
        self._session: aiohttp.ClientSession | None = None

    def _open(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    def _away(self, e: Exception) -> BotAway:
        # What aiohttp says of a failure may hold the address, and in it the token.
        return BotAway(f"{type(e).__name__}: {e}".replace(self.token, "<token>"))

    async def _call(self, method: str, wait: float = SEND_S, form: aiohttp.FormData | None = None,
                    **fields: Any) -> Any:
        """Call `method` with `fields` (as JSON) or `form` (a picture's upload), and return
        its result. Raises BotRefused, BotAway or TimeoutError."""
        try:
            async with self._open().post(
                    f"{self.api}/bot{self.token}/{method}",
                    json=None if form else fields, data=form,
                    timeout=aiohttp.ClientTimeout(total=wait)) as response:
                answer = await response.json(content_type=None)
                status = response.status
        except (aiohttp.ClientError, ValueError) as e:
            raise self._away(e) from None
        if not isinstance(answer, dict):
            raise BotAway(f"answered {status} with no answer of the API's")
        if not answer.get("ok"):
            asks = answer.get("parameters") or {}
            raise BotRefused(status, str(answer.get("description") or ""),
                             float(asks.get("retry_after") or 0))
        return answer.get("result")

    async def me(self) -> dict:
        """The bot, as Telegram has it: its `username` among the rest."""
        return await self._call("getMe")

    async def updates(self, offset: int, wait: float = POLL_S) -> list[dict]:
        """What has come since `offset`, waiting up to `wait` seconds for something. Those
        before `offset` are let go of by Telegram."""
        return await self._call("getUpdates", wait + SEND_S, offset=offset, timeout=wait,
                                allowed_updates=["message"])

    async def send(self, text: str, to: int | str, picture: bytes = b"") -> None:
        """Send `text` to the chat `to`, and the picture before it, if there is one, with
        the text as its caption when that fits. A text too long for one message goes as
        more than one."""
        if picture:
            from .vision import picture_type

            caption = text if len(text) <= MOST_CAPTION else ""
            form = aiohttp.FormData()
            form.add_field("chat_id", str(to))
            if caption:
                form.add_field("caption", caption)
            png = picture_type(picture) == "image/png"
            form.add_field("photo", picture, filename="hobo.png" if png else "hobo.jpg",
                           content_type="image/png" if png else "image/jpeg")
            await self._call("sendPhoto", form=form)
            if caption:
                return
        for piece in _pieces(text):
            await self._call("sendMessage", chat_id=to, text=piece,
                             link_preview_options={"is_disabled": True})

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
