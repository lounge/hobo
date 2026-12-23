"""Hobo's own Telegram bot: the user's texts answered as commands, and "send that to my
phone" (`tools/phone.py`).

Through the Bot API's long polling (`getUpdates`): Hobo asks Telegram, over HTTPS, what
has come, and Telegram answers once something has, or after `POLL_S`. So nothing comes in
to Hobo's machine: no port opened, no webhook, no certificate the world trusts.

It answers one person alone, `[telegram] user`, by the id Telegram gives the sender of
each message, which no one else can send as. Anyone else finds the bot by its name and
can write to it: they get no answer, so that the bot does not show whose it is, and each
is logged once. Nor is a group answered. Someone who has the bot's token can read what
the user sends it and write to them, but not give Hobo a command as them.

Bot chats are not end-to-end encrypted: Telegram keeps what passes through them, the
camera's pictures too. The token is in every address the API is called at, so it is taken
out of what is said of a failure (`Bot._call`), which goes to the log.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

import aiohttp

from . import opus
from .llm import BROKE_OFF
from .tools.base import reason
from .turns import kept_turn

if TYPE_CHECKING:
    from .llm import Answer, Assistant

log = logging.getLogger(__name__)

API = "https://api.telegram.org"
# The bindle the chat is to the rest of Hobo (`asker`): its conversation is kept by this
# name (`Engine.assistant_for`), and a timer set from it rings on whichever bindle is there.
BINDLE = "telegram"
POLL_S = 50  # how long Telegram holds a getUpdates open with nothing to give
SEND_S = 30  # the longest a send, or any other call, is waited for
MOST_TEXT = 4096  # characters in one message, as Telegram takes it
MOST_CAPTION = 1024  # under a picture
# A message older than this, which came while Hobo was away or its Mac asleep, is not done:
# "turn on the lights", sent three hours ago, is not meant now.
STALE_S = 60
STALE = "I was away when this came, so I did not do it. Say it again if you still want it."
TEXT_ONLY = "I can only take text, pictures and voice messages."
NO_SIGHT = "I cannot look at pictures: Hobo has no [vision] model set."
NO_PICTURE = "I could not get the picture from Telegram. Send it again?"
NOT_HEARD = "I could not make out the voice message. Say it again, or write it?"
# A voice message longer than this is not heard: it is a command, not a talk, and Whisper is
# the bindles' too, one at a time (`Engine.transcribe`), who would wait for all of it.
MOST_VOICE_S = 60
TOO_LONG = "That voice message is too long for me: say it in under a minute."
# What was heard of a voice message, over the reply: a mishearing is seen at once.
HEARD = "Heard: {}"
# What a picture sent without a word is asked.
ABOUT_IT = "What is this?"
# The size of a picture sent that is looked at, the longest side at most: the largest
# Telegram keeps that is no larger, its standard one. Its originals are a phone's, several
# times as many pixels for the model to read; a bindle's camera sends 768.
MOST_SIDE = 1280
HELLO = "Hobo here. Write to me as you would say it."
TYPING_EVERY_S = 4  # Telegram shows "typing" for 5 s
# After a failed poll; doubled each time it fails again, up to `MOST_RETRY_S`.
RETRY_S = 5
MOST_RETRY_S = 300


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

    async def file(self, file_id: str) -> bytes:
        """The file of that id, sent to the bot (a picture, a voice message): up to
        20 MB, as the Bot API gives them. Raises BotRefused, BotAway or TimeoutError."""
        found = await self._call("getFile", file_id=file_id)
        path = found.get("file_path") if isinstance(found, dict) else None
        if not path:
            raise BotAway("Telegram gave no path to the file")
        try:
            async with self._open().get(f"{self.api}/file/bot{self.token}/{path}",
                                        timeout=aiohttp.ClientTimeout(total=SEND_S)) as response:
                if response.status != 200:
                    raise BotRefused(response.status, "the file could not be fetched")
                return await response.read()
        except aiohttp.ClientError as e:
            raise self._away(e) from None

    async def typing(self, chat: int, action: str = "typing") -> None:
        """Show the chat that Hobo is at work: "typing", or "record_voice" while it
        makes a voice message."""
        await self._call("sendChatAction", chat_id=chat, action=action)

    async def send(self, text: str, to: int | str, picture: bytes = b"",
                   voice: bytes = b"", seconds: float = 0) -> None:
        """Send `text` to the chat `to`, and before it the picture and the voice message
        (Ogg Opus, `seconds` long), if there are, the text as the caption of the last of
        them when it fits. A text too long for one message goes as more than one.

        A picture or voice message Telegram refuses (too large, a format it will not take)
        is logged, and the text goes as a message of its own: the written reply was lost
        with it. Raises BotRefused for the text alone, and BotAway or TimeoutError for
        any: what cannot reach Telegram reaches it for nothing else."""
        caption = text if len(text) <= MOST_CAPTION else ""
        captioned, sending = False, "picture"
        try:
            if picture:
                from .vision import picture_type

                png = picture_type(picture) == "image/png"
                await self._upload("sendPhoto", to, "" if voice else caption, "photo",
                                   picture, "hobo.png" if png else "hobo.jpg",
                                   "image/png" if png else "image/jpeg")
                captioned = bool(caption) and not voice
            if voice:
                sending = "voice message"
                # Its length as Telegram shows it, which it may not read from the file.
                await self._upload("sendVoice", to, caption, "voice", voice, "hobo.ogg",
                                   "audio/ogg", duration=str(max(1, round(seconds))))
                captioned = bool(caption)
        except BotRefused as e:
            log.warning("[%s] Telegram refused the %s (%s): the reply goes as text", BINDLE,
                        sending, e)
        if captioned:
            return
        for piece in _pieces(text):
            await self._call("sendMessage", chat_id=to, text=piece,
                             link_preview_options={"is_disabled": True})

    async def _upload(self, method: str, to: int | str, caption: str, field: str,
                      data: bytes, name: str, kind: str, **more: str) -> None:
        form = aiohttp.FormData()
        form.add_field("chat_id", str(to))
        if caption:
            form.add_field("caption", caption)
        for key, value in more.items():
            form.add_field(key, value)
        form.add_field(field, data, filename=name, content_type=kind)
        await self._call(method, form=form)

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()


def _size(photo: list[dict]) -> dict:
    """Of the sizes Telegram keeps of a picture, the one to look at: the largest no larger
    than `MOST_SIDE`, or the smallest, if all are."""
    def side(size: dict) -> int:
        return max(int(size.get("width", 0)), int(size.get("height", 0)))

    fits = [size for size in photo if side(size) <= MOST_SIDE]
    return max(fits, key=side) if fits else min(photo, key=side)


class Chat:
    """The user's texts to the bot, each a command to Hobo, answered in the chat: in a
    conversation of its own, kept for as long as Hobo runs (`assistant_for(BINDLE)`).

    One at a time, in the order sent; the next is not asked for until one is answered.
    Text comes in, and pictures, with what is asked of them as their caption ("what is
    this?"), which `look` looks at (`shown`), and voice messages, heard by the bindles'
    Whisper (`hear`) and answered in Hobo's voice (`speak`), with what was heard and the
    reply written under it; a sticker is answered that it cannot be read. There is no room
    it is in, so "turn off the lights" is asked "which room?", and `look` takes the one
    camera there is, or the room's that is named. What it saw through a camera is sent
    with the picture (`pictures`, `Vision.taken`), unless `send_to_phone` sent it already.
    `pictures` is None where Hobo cannot see. Each picture sent is also kept (`keep`,
    `Vision.keep_sent`), for a bindle to ask about.

    Each turn answered goes to `record` (`Engine.turns`), as a bindle's does, for the
    dashboard, which also shows the chat beside the bindles (`Engine.chat`), with
    `trouble`."""

    name = BINDLE

    def __init__(self, bot: Bot, user: int, assistant_for: Callable[[str], Assistant],
                 now: Callable[[], float] = time.time,
                 pictures: Callable[[str, int], Awaitable[tuple[bytes, int] | None]]
                 | None = None,
                 keep: Callable[[bytes], None] = lambda picture: None,
                 record: Callable[[dict], None] = lambda turn: None,
                 hear: Callable[[bytes], Awaitable[str]] | None = None,
                 speak: Callable[[str], Awaitable[tuple[bytes, int]]] | None = None) -> None:
        """`hear` is what was said in 16 kHz PCM (`Engine.transcribe`), and `speak` text
        in Hobo's voice, as PCM and its rate (`Engine.synthesize`); without `hear` a voice
        message is not taken, and without `speak` it is answered in writing."""
        self.bot, self.user, self.assistant_for, self.now = bot, user, assistant_for, now
        self.pictures, self.keep, self.record = pictures, keep, record
        self.hear, self.speak = hear, speak
        self._offset = 0  # the first update not yet taken
        self._answering = False
        self._others: set[object] = set()  # those who wrote to the bot, said in the log
        self._away = False  # Telegram could not be reached the last time, as said
        # What keeps the chat from Telegram now, in words for the dashboard: "" while
        # what comes is read.
        self.trouble = ""

    def busy(self) -> bool:
        """A command from the chat is being answered: the models are in use."""
        return self._answering

    def shown(self) -> dict:
        """For the dashboard, beside the bindles: whether it is answering, what keeps it
        from Telegram if anything does, and its conversation's figures. Its turns are among
        the bindles' (`record`)."""
        return {"name": self.name, "doing": "thinking" if self.busy() else "idle",
                "trouble": self.trouble, "talk": self.assistant_for(self.name).status()}

    async def run(self) -> None:
        """Take what the user sends and answer it, for as long as Hobo runs; or until
        Telegram refuses the bot's token, which only a new one puts right."""
        failures = 0
        while True:
            try:
                updates = await self.bot.updates(self._offset)
            except BotRefused as e:
                if e.status in (401, 404):  # 404 for what is no token at all
                    log.error("Telegram refuses Hobo's bot token (%s): run `uv run "
                              "hobo-telegram-setup` again, and start Hobo again", e)
                    self.trouble = ("Telegram refuses the bot's token: run "
                                    "hobo-telegram-setup again, and start Hobo again.")
                    return
                failures += 1
                if e.status == 409:
                    said = ("something else reads this bot's messages: another Hobo, or a "
                            "webhook set for the bot (`deleteWebhook` takes it away)")
                else:
                    said = f"Telegram refused to say what has come ({e})"
                wait = e.retry_after or self._wait(failures)
                self._lost(said, wait)
                await asyncio.sleep(wait)
                continue
            except (BotAway, TimeoutError) as e:
                failures += 1
                wait = self._wait(failures)
                self._lost(f"Telegram cannot be reached ({str(e) or 'no answer'})", wait)
                await asyncio.sleep(wait)
                continue
            if self._away:
                self._away = False
                log.info("Telegram is reached again")
            self.trouble = ""
            failures = 0
            for update in updates if isinstance(updates, list) else []:
                # Let go of before it is answered: one that breaks Hobo is not taken again,
                # and again.
                self._offset = max(self._offset, int(update.get("update_id", 0)) + 1)
                if message := update.get("message"):
                    await self._take(message)

    @staticmethod
    def _wait(failures: int) -> float:
        return min(MOST_RETRY_S, RETRY_S * 2 ** min(failures - 1, 16))

    def _lost(self, said: str, wait: float) -> None:
        """Say once, of a run of failures, that what has come cannot be read; and on the
        dashboard, for as long as it lasts."""
        self.trouble = said[:1].upper() + said[1:] + "."
        if not self._away:
            self._away = True
            log.warning("%s; trying again, first in %.0f s", said, wait)

    async def _take(self, message: dict) -> None:
        sender = (message.get("from") or {}).get("id")
        chat = message.get("chat") or {}
        if sender != self.user or chat.get("type") != "private":
            if (sender, chat.get("id")) not in self._others:
                self._others.add((sender, chat.get("id")))
                log.warning("a message to Hobo's bot from Telegram user %s in a %s chat, not "
                            "[telegram] user: not answered", sender, chat.get("type"))
            return
        to = chat["id"]
        photo = message.get("photo")
        voice = message.get("voice") if self.hear else None
        text = message.get("caption" if photo else "text")
        text = text.strip() if isinstance(text, str) else ""
        if photo and not self.pictures:
            await self._send(NO_SIGHT, to=to)
            return
        if not photo and not voice and not text:
            await self._send(TEXT_ONLY, to=to)
            return
        if text.split("@")[0].split()[:1] == ["/start"]:  # pressing Start sends it
            await self._send(HELLO, to=to)
            return
        sent = message.get("date")
        if not isinstance(sent, int | float) or self.now() - sent > STALE_S:
            log.info("[%s] %r came while Hobo was away: not done", BINDLE, text)
            await self._send(STALE, to=to)
            return
        self._answering = True  # from hearing it to the reply sent: Whisper and the voice too
        try:
            await self._do(to, text, photo, voice)
        finally:
            self._answering = False

    async def _do(self, to: int, text: str, photo: list | None, voice: dict | None) -> None:
        """Answer what was sent, in writing, or in Hobo's voice to a voice message."""
        begun = time.perf_counter()
        if voice:
            text = await self._heard(voice, to)
            if not text:
                return
        picture = b""
        if photo:
            try:
                picture = await self.bot.file(_size(photo)["file_id"])
            except (BotAway, BotRefused, TimeoutError, KeyError, TypeError) as e:
                log.warning("[%s] could not get the picture sent: %s", BINDLE, reason(e))
                await self._send(NO_PICTURE, to=to)
                return
            self.keep(picture)
        asked = time.perf_counter()
        reply, back, turn = await self._answer(text or ABOUT_IT, to, picture)
        if voice:
            spoken, seconds = await self._spoken(reply, to)
            await self._send(f"{HEARD.format(text)}\n\n{reply}", back, spoken, seconds, to=to)
        else:
            await self._send(reply, back, to=to)
        if turn is not None:  # as a bindle's, one that broke is in the log alone
            self.record(kept_turn(
                BINDLE, f"(a picture) {text}".strip() if photo else text, turn, reply=reply,
                stt_ms=(asked - begun) * 1000, first_audio_ms=None,
                total_ms=(time.perf_counter() - begun) * 1000, chat=True))

    async def _heard(self, voice: dict, to: int) -> str:
        """What was said in the voice message, or "" where nothing could be made of it,
        which is said in the chat."""
        if (voice.get("duration") or 0) > MOST_VOICE_S:
            await self._send(TOO_LONG, to=to)
            return ""
        typing = asyncio.create_task(self._typing(to))  # it takes a second or two
        try:
            sound = await self.bot.file(voice["file_id"])
        except (BotAway, BotRefused, TimeoutError, KeyError, TypeError) as e:
            log.warning("[%s] could not get the voice message: %s", BINDLE, reason(e))
            sound = b""
        try:
            text = sound and await self.hear(await asyncio.to_thread(opus.decode, sound))
        except Exception as e:  # noqa: BLE001 - no sound in it, or Whisper failed
            log.warning("[%s] could not hear the voice message: %s", BINDLE, e)
            text = ""
        finally:
            typing.cancel()
        text = text.strip() if isinstance(text, str) else ""
        if not text:  # silence, or what could not be had
            await self._send(NOT_HEARD, to=to)
        return text

    async def _spoken(self, reply: str, to: int) -> tuple[bytes, float]:
        """The reply as a voice message, and how long it is; b"" where it cannot be made,
        and the reply goes in writing alone."""
        if self.speak is None:
            return b"", 0
        recording = asyncio.create_task(self._typing(to, "record_voice"))
        try:
            pcm, rate = await self.speak(reply)
            return await asyncio.to_thread(opus.encode, pcm, rate), len(pcm) / 2 / rate
        except Exception as e:  # noqa: BLE001 - the words still go
            log.warning("[%s] could not say the reply: %s", BINDLE, e)
            return b"", 0
        finally:
            recording.cancel()

    async def _answer(self, text: str, to: int,
                      sent: bytes = b"") -> tuple[str, bytes, Answer | None]:
        """The reply to `text`, and to the picture `sent` with it, if any, with "typing"
        shown meanwhile; the picture it looked at through a camera, or b"" for none; and
        the turn, or None where it broke."""
        typing = asyncio.create_task(self._typing(to))
        try:
            # Taken as said: what a tool that speaks found (`look`) is the reply as it is,
            # not put into the model's words in another request. What was `sent` is what
            # `look` looks at.
            turn = await self.assistant_for(BINDLE).ask(text, on_text=lambda piece: None,
                                                        asker=BINDLE, shown=sent)
            picture = b"" if sent else await self._picture(turn)  # not theirs back to them
        except Exception:  # the model server is away, for one
            log.exception("[%s] could not answer %r", BINDLE, text)
            return BROKE_OFF, b"", None
        finally:
            typing.cancel()
        log.info("[%s] %r -> %r [%s]", BINDLE, text, turn.reply, turn.timing())
        # Nothing said, and something done: the lights going out says it in the home.
        return turn.reply.strip() or ("Done." if turn.calls else BROKE_OFF), picture, turn

    async def _picture(self, turn) -> bytes:
        """The picture the turn looked at, to go with what was seen: not one sent already
        (`send_to_phone`), nor one from the turn before."""
        done = {call.name for call in turn.calls if call.ok}
        if not self.pictures or "look" not in done or "send_to_phone" in done:
            return b""
        taken = await self.pictures(BINDLE, turn.number)  # the chat's, in this turn
        return taken[0] if taken and taken[1] == 0 else b""

    async def _typing(self, to: int, action: str = "typing") -> None:
        while True:
            try:
                await self.bot.typing(to, action)
            except (BotAway, BotRefused, TimeoutError):
                pass  # the reply is what matters
            await asyncio.sleep(TYPING_EVERY_S)

    async def _send(self, text: str, picture: bytes = b"", voice: bytes = b"",
                    seconds: float = 0, *, to: int) -> None:
        try:
            await self.bot.send(text, to, picture, voice, seconds)
        except (BotAway, BotRefused, TimeoutError) as e:
            log.warning("[%s] could not send the reply: %s", BINDLE, why(e))
