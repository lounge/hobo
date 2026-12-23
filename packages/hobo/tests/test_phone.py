"""Sending to the user's phone, with Hobo's Telegram bot standing in."""

import pytest
from hobo.telegram import BotAway, BotRefused
from hobo.tools.base import ToolError, answered, called, utterance
from hobo.tools.phone import Phone

JPEG = b"\xff\xd8\xff\xe0 a picture"
ME = 4242  # the user's Telegram id


class Messages:
    """The bot, noting what it is asked to send, a picture after the text; or failing, as
    Telegram did."""

    def __init__(self, failure: Exception | None = None) -> None:
        self.sent: list[tuple] = []
        self.failure = failure

    async def __call__(self, text: str, to: int | str, picture: bytes = b"") -> None:
        if self.failure:
            raise self.failure
        self.sent.append((text, to, picture) if picture else (text, to))


def camera(ago: int | None):
    """Stands in for `Vision.taken`: a picture taken `ago` turns ago, or none."""
    async def taken():
        return None if ago is None else (JPEG, ago)
    return taken


async def sent_with(said: str, text: str = "", ago: int | None = None,
                    before: str = "A red mug on a desk.", tools=("send_to_phone",)) -> list:
    """What is sent when the user said `said`, the model gave `text`, and the camera had
    taken a picture `ago` turns ago."""
    sent = Messages()
    reset = (utterance.set(said), answered.set(before), called.set(list(tools)))
    try:
        phone = Phone(ME, send=sent)
        phone.pictures = camera(ago)
        await phone.send_to_phone(text)
    finally:
        for var, token in zip((utterance, answered, called), reset, strict=True):
            var.reset(token)
    return sent.sent


async def test_a_picture_taken_in_the_same_command_is_sent():
    said = "take a picture and send it to my phone"
    assert await sent_with(said, ago=0, tools=("look", "send_to_phone")) == [
        ("", ME, JPEG)]  # alone: what it shows is still being said
    assert await sent_with(said, "My desk.", ago=0, tools=("look", "send_to_phone")) == [
        ("My desk.", ME, JPEG)]


async def test_that_after_a_look_is_the_picture_and_what_was_seen():
    assert await sent_with("send that to my phone", ago=1) == [
        ("A red mug on a desk.", ME, JPEG)]
    assert await sent_with("send the photo to my phone", "A mug.", ago=1) == [
        ("A mug.", ME, JPEG)]


async def test_a_picture_is_not_sent_with_something_else():
    # Looked in the command before, then something else sent: the text alone.
    assert await sent_with("text me the door code 4411", "door code 4411", ago=1) == [
        ("door code 4411", ME)]
    # Two commands back is too long ago: "that" is the reply before.
    assert await sent_with("send that to my phone", ago=None) == [
        ("A red mug on a desk.", ME)]


async def test_a_picture_asked_for_with_none_taken_has_the_model_look_first():
    with pytest.raises(ToolError, match="call look") as refused:
        await sent_with("send a picture to my phone", ago=None)
    assert not refused.value.final


async def test_a_new_picture_asked_for_is_never_one_from_before():
    # "Take a picture and send it to me", with send_to_phone called alone: the picture of
    # the command before was sent as if just taken.
    with pytest.raises(ToolError, match="call look") as refused:
        await sent_with("take a picture and send it to me", ago=1)
    assert not refused.value.final
    assert await sent_with("send me that picture", ago=1) == [
        ("A red mug on a desk.", ME, JPEG)]


async def test_that_is_the_reply_before_as_it_was_given():
    sent = Messages()
    answered.set("Pasta carbonara: 200 g spaghetti, 2 eggs, 50 g pecorino.")
    phone = Phone(ME, send=sent)
    for text in ("", "that", "It."):  # left out, or pointed at
        assert await phone.send_to_phone(text) == "OK: sent to the user's phone."
    assert sent.sent == [("Pasta carbonara: 200 g spaghetti, 2 eggs, 50 g pecorino.",
                          ME)] * 3


async def test_with_something_found_this_turn_the_reply_before_is_not_sent():
    # "Look up Africa and send it to my phone": the model called both side by side, with no
    # text, before it had what was found.
    sent = Messages()
    answered.set("I cannot take pictures.")
    reset = called.set(["look_up", "send_to_phone"])
    try:
        phone = Phone(ME, send=sent)
        with pytest.raises(ToolError, match="look_up found") as refused:
            await phone.send_to_phone()
        assert not refused.value.final  # it may call again, with the text
        await phone.send_to_phone("Africa is the second-largest continent.")
    finally:
        called.reset(reset)
    assert sent.sent == [("Africa is the second-largest continent.", ME)]


async def test_what_the_user_said_to_send_is_sent_as_said():
    sent = Messages()
    answered.set("The kitchen lights are on.")
    await Phone(ME, send=sent).send_to_phone("The door code is 4411")
    assert sent.sent == [("The door code is 4411", ME)]


async def test_the_page_the_reply_was_about_goes_with_it():
    sent = Messages()
    answered.set("Ada Lovelace was an English mathematician.")
    phone = Phone(ME, send=sent,
                  link=lambda: "https://en.wikipedia.org/wiki/Ada_Lovelace")
    await phone.send_to_phone()
    assert sent.sent[0][0] == ("Ada Lovelace was an English mathematician.\n"
                               "https://en.wikipedia.org/wiki/Ada_Lovelace")
    await phone.send_to_phone("buy milk")  # not with what the user said
    assert sent.sent[1][0] == "buy milk"


async def test_nothing_said_before_is_nothing_to_send():
    answered.set("")
    with pytest.raises(ToolError, match="nothing said before"):
        await Phone(ME, send=Messages()).send_to_phone()


@pytest.mark.parametrize("failure, said", [
    (BotRefused(403, "Forbidden: bot was blocked by the user"), "press Start again"),
    (BotRefused(400, "Bad Request: chat not found"), "hobo-telegram-setup"),
    (BotRefused(401, "Unauthorized"), "refused Hobo's bot token"),
    (BotRefused(400, "Bad Request: something else"), "did not send it (Bad Request"),
    (BotAway("ClientConnectorError"), "could not be reached"),
    (TimeoutError(), "did not answer"),
])
async def test_a_failure_says_what_to_do(failure, said):
    answered.set("Hello.")
    with pytest.raises(ToolError, match=said.replace("(", r"\(")) as refused:
        await Phone(ME, send=Messages(failure)).send_to_phone()
    assert refused.value.final
