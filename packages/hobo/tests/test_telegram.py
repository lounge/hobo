"""Hobo's Telegram bot: the user's texts answered, against a stand-in for the Bot API."""

import asyncio
import logging
from types import SimpleNamespace as NS

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from hobo import opus, telegram
from hobo.llm import BROKE_OFF, Answer, ToolCall
from hobo.telegram import (
    ABOUT_IT,
    HELLO,
    MOST_TEXT,
    MOST_VOICE_S,
    NO_PICTURE,
    NO_SIGHT,
    NOT_HEARD,
    STALE,
    TEXT_ONLY,
    TOO_LONG,
    Bot,
    BotAway,
    BotRefused,
    Chat,
    _pieces,
    _size,
)
from hobo.tools.base import shown

TOKEN = "123456:ABC-hobos-own-bot"
ME = 4242  # the user's Telegram id
NOW = 1_800_000_000
JPEG = b"\xff\xd8\xff\xe0 a picture"
SAID = opus.encode(b"\x00\x01" * 16000, 16000)  # a voice message, a second long


class Telegram:
    """Stands in for the Bot API: hands out `coming`, one list of updates for each
    getUpdates, after any `answers` given first (refusals, or what is no answer at all);
    and notes every call. `drained` is set once there is nothing more to hand out."""

    def __init__(self) -> None:
        self.coming: list[list[dict]] = []
        self.answers: list[web.Response] = []
        self.calls: list[tuple[str, dict]] = []
        self.drained = asyncio.Event()
        # What was sent to the bot, by its file id.
        self.files = {"big": JPEG, "said": SAID, "junk": b"no sound in it"}
        # The methods refused, with what Telegram says of each.
        self.refused: dict[str, str] = {}

    async def file(self, request: web.Request) -> web.Response:
        if request.match_info["token"] != TOKEN:
            return web.Response(status=401)
        name = request.match_info["path"].removeprefix("photos/")
        if name not in self.files:
            return web.Response(status=404)
        return web.Response(body=self.files[name], content_type="image/jpeg")

    async def handle(self, request: web.Request) -> web.Response:
        if request.match_info["token"] != TOKEN:
            return web.json_response({"ok": False, "error_code": 401,
                                      "description": "Unauthorized"}, status=401)
        method = request.match_info["method"]
        if request.content_type == "multipart/form-data":
            form = await request.post()
            fields = {k: (v.file.read() if hasattr(v, "file") else v) for k, v in form.items()}
        else:
            fields = await request.json()
        self.calls.append((method, fields))
        if method in self.refused:
            return web.json_response({"ok": False, "error_code": 400,
                                      "description": self.refused[method]}, status=400)
        if method == "getFile":
            if fields["file_id"] not in self.files:
                return web.json_response({"ok": False, "error_code": 400,
                                          "description": "Bad Request: invalid file_id"},
                                         status=400)
            return web.json_response({"ok": True, "result": {
                "file_id": fields["file_id"], "file_path": f"photos/{fields['file_id']}"}})
        if method != "getUpdates":
            return web.json_response({"ok": True, "result": True})
        if self.answers:
            return self.answers.pop(0)
        if self.coming:
            return web.json_response({"ok": True, "result": self.coming.pop(0)})
        self.drained.set()
        await asyncio.sleep(0.01)  # as a long poll with nothing to give, but short
        return web.json_response({"ok": True, "result": []})

    def sent(self) -> list[tuple[str, dict]]:
        return [(m, f) for m, f in self.calls if m in ("sendMessage", "sendPhoto", "sendVoice")]

    def offsets(self) -> list[int]:
        return [f["offset"] for m, f in self.calls if m == "getUpdates"]


@pytest.fixture
async def api():
    """The stand-in, and the address it is at."""
    stand_in = Telegram()
    app = web.Application()
    app.router.add_post("/bot{token}/{method}", stand_in.handle)
    app.router.add_get("/file/bot{token}/{path:.+}", stand_in.file)
    server = TestServer(app)
    await server.start_server()
    try:
        yield stand_in, str(server.make_url("")).rstrip("/")
    finally:
        await server.close()


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(telegram, "RETRY_S", 0.01)


class Assistant:
    """Stands in for a conversation: notes what it is asked, and by whom, and replies."""

    def __init__(self, reply: str = "", fails: bool = False, calls=()) -> None:
        self.reply, self.fails, self.calls = reply, fails, list(calls)
        self.asked: list[str] = []
        self.askers: list[str] = []
        self.chat: Chat | None = None
        self.busy: list[bool] = []
        self.shown: list[bytes] = []

    async def ask(self, text: str, on_text=None, *, asker="", shown=b"") -> Answer:
        self.asked.append(text)
        self.askers.append(asker)
        if self.chat:
            self.busy.append(self.chat.busy())
        self.shown.append(shown)
        await asyncio.sleep(0.05)  # as long as "typing" takes to be sent
        if self.fails:
            raise RuntimeError("the model server is away")
        return Answer(reply=self.reply or f"You said: {text}", calls=self.calls,
                      number=len(self.asked))  # its turns, counted, as an Assistant's


class Ears:
    """Stands in for Whisper and Hobo's voice: hears `said` in what it is given, and says
    each reply as a second of silence, at 24 kHz; noting whether the chat was busy."""

    def __init__(self, said: str = "turn on the kitchen lights", fails: bool = False) -> None:
        self.said, self.fails = said, fails
        self.heard: list[bytes] = []
        self.spoken: list[str] = []
        self.busy: list[bool] = []
        self.chat: Chat | None = None

    async def hear(self, pcm: bytes) -> str:
        self.heard.append(pcm)
        self.busy.append(self.chat.busy())
        await asyncio.sleep(0.05)  # as long as "typing" takes to be sent
        return self.said

    async def speak(self, text: str) -> tuple[bytes, int]:
        self.spoken.append(text)
        await asyncio.sleep(0.05)  # and "recording a voice message"
        if self.fails:
            raise RuntimeError("the voice model is away")
        return b"\x00\x00" * 24000, 24000


def said(update_id: int, seconds: int = 1, file_id: str = "said") -> dict:
    """A voice message, as Telegram gives it."""
    return message(update_id, text=None, voice={"file_id": file_id, "duration": seconds,
                                                "mime_type": "audio/ogg"})


def message(update_id: int, text: str | None = "turn on the kitchen lights", sender: int = ME,
            chat: str = "private", date: int = NOW, **more) -> dict:
    said = {"text": text} if text is not None else {}
    return {"update_id": update_id, "message": {
        "message_id": update_id, "date": date, **said, **more,
        "from": {"id": sender, "is_bot": False, "first_name": "Someone"},
        "chat": {"id": sender if chat == "private" else -100, "type": chat}}}


async def chatted(api, assistant: Assistant, *updates: dict, pictures=None,
                  kept: list | None = None, recorded: list | None = None,
                  ears: Ears | None = None) -> Telegram:
    """Run the chat until the stand-in has handed out each of `updates`, in turn; noting in
    `kept` each picture sent that is kept for the bindles, and in `recorded` each turn
    for the dashboard. Without `ears` it takes no voice messages."""
    stand_in, address = api
    stand_in.coming += [[u] for u in updates]
    bot = Bot(TOKEN, address)
    chat = Chat(bot, ME, lambda name: assistant, now=lambda: NOW + 5, pictures=pictures,
                keep=(kept if kept is not None else []).append,
                record=(recorded if recorded is not None else []).append,
                hear=ears.hear if ears else None, speak=ears.speak if ears else None)
    if ears:
        ears.chat = chat
    assistant.chat = chat
    running = asyncio.create_task(chat.run())
    try:
        await asyncio.wait_for(stand_in.drained.wait(), 5)
    finally:
        running.cancel()
        await bot.close()
    assert not chat.busy()
    return stand_in


async def test_the_users_text_is_answered_in_their_chat(api):
    assistant = Assistant()
    stand_in = await chatted(api, assistant, message(41), message(42, "  and the hall  "))
    assert assistant.asked == ["turn on the kitchen lights", "and the hall"]
    # As a bindle of its own, for the tools; busy, for `Engine.idle`, while it is asked.
    assert assistant.askers == ["telegram"] * 2 and assistant.busy == [True, True]
    assert [(m, f["chat_id"], f["text"]) for m, f in stand_in.sent()] == [
        ("sendMessage", ME, "You said: turn on the kitchen lights"),
        ("sendMessage", ME, "You said: and the hall")]
    assert stand_in.offsets()[:3] == [0, 42, 43]  # each let go of once taken
    assert ("sendChatAction", {"chat_id": ME, "action": "typing"}) in stand_in.calls


async def test_each_turn_answered_is_kept_for_the_dashboard(api):
    # As a bindle's are: it was in the log alone.
    recorded = []
    assistant = Assistant(calls=[ToolCall("set_lights", {"target": "kitchen"}, "OK", True,
                                          took=0.01)])
    await chatted(api, assistant, message(1), recorded=recorded)
    [turn] = recorded
    assert (turn["bindle"], turn["chat"]) == ("telegram", True)
    assert (turn["heard"], turn["reply"]) == (
        "turn on the kitchen lights", "You said: turn on the kitchen lights")
    assert [(c["name"], c["ok"]) for c in turn["tools"]] == [("set_lights", True)]
    # Nothing spoken, and nothing to hear: from the message's coming to the reply sent.
    assert turn["first_audio_ms"] is None and turn["stt_ms"] < 50
    assert turn["total_ms"] >= 50  # the stand-in takes 0.05 s to answer


async def test_someone_else_gets_no_answer(api, caplog):
    assistant = Assistant()
    with caplog.at_level(logging.WARNING, logger="hobo.telegram"):
        stand_in = await chatted(api, assistant, message(1, sender=999),
                                 message(2, "again", sender=999), message(3, chat="group"))
    assert assistant.asked == [] and stand_in.sent() == []
    told = [r.getMessage() for r in caplog.records if "not answered" in r.getMessage()]
    assert len(told) == 2  # each once: the stranger, and the user in a group
    assert "999" in told[0]


@pytest.mark.parametrize("update, answer", [
    (message(1, date=NOW - 3600), STALE),  # came while Hobo was away
    (message(1, text=None, sticker={"file_id": "x"}), TEXT_ONLY),
    (said(1), TEXT_ONLY),  # without Whisper to hear it
    (message(1, text=None, photo=[{"file_id": "big", "width": 800, "height": 600}]),
     NO_SIGHT),  # and no [vision] model to look with
    (message(1, text="/start"), HELLO),  # pressing Start
])
async def test_what_is_not_a_command_now_is_answered_so(api, update, answer):
    assistant, recorded = Assistant(), []
    stand_in = await chatted(api, assistant, update, recorded=recorded)
    assert assistant.asked == [] and recorded == []  # no turn of the model's
    assert [f["text"] for _, f in stand_in.sent()] == [answer]


async def test_a_turn_that_breaks_off_says_so(api, caplog):
    recorded = []
    stand_in = await chatted(api, Assistant(fails=True), message(1), recorded=recorded)
    assert [f["text"] for _, f in stand_in.sent()] == [BROKE_OFF]
    # In the log alone, as a bindle's turn that breaks is.
    assert "could not answer" in caplog.text and recorded == []


async def test_what_cannot_be_read_is_tried_again_and_said_once(api, caplog):
    stand_in, _ = api
    stand_in.answers += [
        web.Response(status=502, text="Bad Gateway"),  # no answer of the API's
        web.json_response({"ok": False, "error_code": 429, "description": "Too Many Requests",
                           "parameters": {"retry_after": 0.01}}, status=429),
    ]
    assistant = Assistant()
    with caplog.at_level(logging.INFO, logger="hobo.telegram"):
        await chatted(api, assistant, message(1))
    assert assistant.asked == ["turn on the kitchen lights"]
    said = [r.getMessage() for r in caplog.records]
    assert sum("trying again" in s for s in said) == 1
    assert any("reached again" in s for s in said)
    assert assistant.chat.trouble == ""  # on the dashboard, while it lasted


def test_what_keeps_the_chat_from_telegram_is_said_for_the_dashboard():
    chat = Chat(NS(), ME, lambda name: Assistant())
    chat._lost("telegram cannot be reached (no answer)", 5)
    assert chat.trouble == "Telegram cannot be reached (no answer)."


async def test_telegram_that_does_not_answer_is_said_to_give_no_answer():
    # A timeout says nothing of itself: it was "Telegram cannot be reached ()".
    polls = 0

    async def updates(offset):
        nonlocal polls
        polls += 1
        if polls == 1:
            raise TimeoutError
        await asyncio.Event().wait()

    chat = Chat(NS(updates=updates), ME, lambda name: Assistant())
    running = asyncio.create_task(chat.run())
    try:
        async with asyncio.timeout(5):
            while not chat.trouble:
                await asyncio.sleep(0.01)
    finally:
        running.cancel()
    assert chat.trouble == "Telegram cannot be reached (no answer)."


async def test_a_refused_token_stops_reading(api, caplog):
    _, address = api
    bot = Bot("654321:not-hobos", address)
    chat = Chat(bot, ME, lambda name: Assistant())
    try:
        await asyncio.wait_for(chat.run(), 5)
    finally:
        await bot.close()
    assert "hobo-telegram-setup" in caplog.text and "hobo-telegram-setup" in chat.trouble


async def test_a_picture_goes_with_its_caption_or_before_a_long_text(api):
    stand_in, address = api
    bot = Bot(TOKEN, address)
    try:
        await bot.send("A red mug.", ME, JPEG)
        await bot.send("x " * 600, ME, JPEG)  # too long to go under it
    finally:
        await bot.close()
    [(m1, first), (m2, second), (m3, after)] = stand_in.sent()
    assert (m1, first["chat_id"], first["caption"], first["photo"]) == (
        "sendPhoto", str(ME), "A red mug.", JPEG)
    assert (m2, "caption" in second, m3) == ("sendPhoto", False, "sendMessage")
    assert after["text"] == ("x " * 600).strip()


async def test_a_voice_message_goes_with_its_caption_or_before_a_long_text(api):
    stand_in, address = api
    bot = Bot(TOKEN, address)
    try:
        await bot.send("Done.", ME, voice=SAID, seconds=2.4)
        await bot.send("x " * 600, ME, JPEG, voice=SAID, seconds=0.2)
    finally:
        await bot.close()
    [(m1, first), (m2, photo), (m3, second), (m4, after)] = stand_in.sent()
    assert (m1, first["caption"], first["voice"], first["duration"]) == (
        "sendVoice", "Done.", SAID, "2")
    # The picture, then the voice under which the words go, here too long to.
    assert (m2, "caption" in photo, m3, "caption" in second, m4) == (
        "sendPhoto", False, "sendVoice", False, "sendMessage")
    assert second["duration"] == "1"  # Telegram shows no voice message 0 s long
    assert after["text"] == ("x " * 600).strip()


@pytest.mark.parametrize("refused", ["sendPhoto", "sendVoice"])
async def test_the_reply_goes_as_text_when_its_picture_or_voice_is_refused(api, refused, caplog):
    # The text went as the refused upload's caption, and was lost with it.
    stand_in, address = api
    stand_in.refused[refused] = "Bad Request: wrong file"
    bot = Bot(TOKEN, address)
    try:
        await bot.send("A red mug.", ME, JPEG if refused == "sendPhoto" else b"",
                       voice=SAID if refused == "sendVoice" else b"")
    finally:
        await bot.close()
    assert [m for m, _ in stand_in.sent()] == [refused, "sendMessage"]
    assert stand_in.sent()[-1][1]["text"] == "A red mug."
    assert "Telegram refused the" in caplog.text and "wrong file" in caplog.text


async def test_a_text_telegram_refuses_is_still_a_failure(api):
    stand_in, address = api
    stand_in.refused["sendMessage"] = "Bad Request: chat not found"
    bot = Bot(TOKEN, address)
    try:
        with pytest.raises(BotRefused):  # too long to go as the picture's caption
            await bot.send("x " * 600, ME, JPEG)
    finally:
        await bot.close()


def test_a_long_text_goes_in_pieces_cut_between_words():
    text = "word " * 2000
    pieces = _pieces(text)
    assert len(pieces) == 3 and all(len(p) <= MOST_TEXT for p in pieces)
    assert " ".join(pieces) == text.strip()
    assert _pieces("a" * (MOST_TEXT + 1)) == ["a" * MOST_TEXT, "a"]  # no space to cut at
    assert _pieces("") == []


async def test_the_token_is_not_in_what_is_said_of_a_failure():
    bot = Bot(TOKEN, "http://[not an address")
    try:
        with pytest.raises(BotAway) as away:
            await bot.me()
    finally:
        await bot.close()
    assert TOKEN not in str(away.value) and "<token>" in str(away.value)


async def test_a_refusal_carries_what_telegram_said(api):
    stand_in, address = api
    stand_in.answers.append(web.json_response(
        {"ok": False, "error_code": 409, "description": "Conflict: terminated by other "
                                                         "getUpdates request"}, status=409))
    bot = Bot(TOKEN, address)
    try:
        with pytest.raises(BotRefused) as refused:
            await bot.updates(0, wait=0)
    finally:
        await bot.close()
    assert refused.value.status == 409 and "Conflict" in refused.value.said


def _looked(*names: str) -> list[ToolCall]:
    return [ToolCall(name, {}, "OK", True) for name in names]


def _taken(ago: int):
    """Stands in for `Vision.taken`, as it is asked by the chat: the picture's turn."""
    async def taken(who, turn):
        assert (who, turn) == ("telegram", 1)  # the chat's first turn
        return JPEG, ago
    return taken


@pytest.mark.parametrize("calls, ago, photo", [
    (("look",), 0, True),  # what was seen, under the picture it was seen in
    (("look", "send_to_phone"), 0, False),  # sent already, with its picture
    (("get_weather",), 1, False),  # nothing looked at this turn
])
async def test_what_was_seen_comes_with_its_picture(api, calls, ago, photo):
    assistant = Assistant("A red mug on a desk.", calls=_looked(*calls))
    stand_in = await chatted(api, assistant, message(1, "what do you see in the bedroom"),
                             pictures=_taken(ago))
    [(method, sent)] = stand_in.sent()
    if photo:
        assert (method, sent["caption"], sent["photo"]) == (
            "sendPhoto", "A red mug on a desk.", JPEG)
    else:
        assert (method, sent["text"]) == ("sendMessage", "A red mug on a desk.")


# As Telegram keeps a picture sent from a phone: in sizes, the largest its original.
PHOTO = [{"file_id": "tiny", "width": 90, "height": 68},
         {"file_id": "small", "width": 320, "height": 240},
         {"file_id": "big", "width": 1280, "height": 960},
         {"file_id": "original", "width": 2560, "height": 1920}]


@pytest.mark.parametrize("caption, asked", [
    ("what is this?", "what is this?"),
    (None, ABOUT_IT),  # sent without a word
])
async def test_a_picture_sent_is_looked_at_and_answered_in_words(api, caption, asked):
    # "I can only read text for now."
    assistant = Assistant("A Toyota's steering wheel, on a grey day.", calls=_looked("look"))
    more, kept, recorded = {"caption": caption} if caption else {}, [], []
    stand_in = await chatted(api, assistant, message(1, text=None, photo=PHOTO, **more),
                             pictures=_taken(0), kept=kept, recorded=recorded)
    assert assistant.asked == [asked] and assistant.shown == [JPEG]
    assert kept == [JPEG]  # for a bindle to ask about ("what was in the photo I sent?")
    # On the dashboard, as what was sent: a picture, with its caption if it had one.
    assert recorded[0]["heard"] == f"(a picture) {caption or ''}".strip()
    assert ("getFile", {"file_id": "big"}) in stand_in.calls  # no larger than it needs
    # In words alone: their own picture is not sent back to them.
    assert [(m, f["text"]) for m, f in stand_in.sent()] == [
        ("sendMessage", "A Toyota's steering wheel, on a grey day.")]
    assert shown.get() == b""  # for that turn alone


async def test_a_voice_message_is_heard_and_answered_in_hobos_voice(api):
    # "Voice messages, by Hobo's own speech-to-text"
    ears, recorded, assistant = Ears(), [], Assistant()
    stand_in = await chatted(api, assistant, said(1), ears=ears, recorded=recorded)
    assert abs(len(ears.heard[0]) - 2 * 16000) < 800  # a second, at the 16 kHz Whisper hears
    assert assistant.asked == ["turn on the kitchen lights"]
    assert ears.spoken == ["You said: turn on the kitchen lights"]
    # Busy for all of it, Whisper's and the voice's part too: `Engine.idle`.
    assert ears.busy == [True] and assistant.busy == [True]
    [(method, sent)] = stand_in.sent()
    assert (method, sent["voice"][:4], sent["duration"]) == ("sendVoice", b"OggS", "1")
    # With the words under it, and what was heard over them: a mishearing is seen.
    assert sent["caption"] == (
        "Heard: turn on the kitchen lights\n\nYou said: turn on the kitchen lights")
    shown = [f["action"] for m, f in stand_in.calls if m == "sendChatAction"]
    assert "typing" in shown and "record_voice" in shown
    assert [turn["heard"] for turn in recorded] == ["turn on the kitchen lights"]


@pytest.mark.parametrize("voice, ears, answer, listened", [
    (said(1, seconds=MOST_VOICE_S + 1), Ears(), TOO_LONG, False),  # not even fetched
    (said(1, file_id="gone"), Ears(), NOT_HEARD, False),  # Telegram has it no longer
    (said(1, file_id="junk"), Ears(), NOT_HEARD, False),  # no sound in it
    (said(1), Ears(said=""), NOT_HEARD, True),  # silence
])
async def test_a_voice_message_that_cannot_be_heard_is_said_so(api, voice, ears, answer,
                                                              listened):
    assistant, recorded = Assistant(), []
    stand_in = await chatted(api, assistant, voice, ears=ears, recorded=recorded)
    assert assistant.asked == [] and recorded == []
    assert [(m, f["text"]) for m, f in stand_in.sent()] == [("sendMessage", answer)]
    assert bool(ears.heard) == listened


async def test_a_reply_that_cannot_be_said_goes_in_writing(api):
    stand_in = await chatted(api, Assistant("Done."), said(1), ears=Ears(fails=True))
    assert [(m, f["text"]) for m, f in stand_in.sent()] == [
        ("sendMessage", "Heard: turn on the kitchen lights\n\nDone.")]


async def test_a_picture_that_cannot_be_had_is_said_so(api):
    stand_in, _ = api
    stand_in.files = {}
    assistant = Assistant()
    stand_in = await chatted(api, assistant, message(1, text=None, photo=PHOTO),
                             pictures=_taken(0))
    assert assistant.asked == [] and [f["text"] for _, f in stand_in.sent()] == [NO_PICTURE]


def test_the_size_looked_at_is_the_largest_that_is_not_too_large():
    assert _size(PHOTO)["file_id"] == "big"
    assert _size(PHOTO[:2])["file_id"] == "small"
    assert _size(PHOTO[3:])["file_id"] == "original"  # the only one there is
