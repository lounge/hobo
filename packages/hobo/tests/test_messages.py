"""Sending to the user's phone, with Messages standing in."""

import os
import subprocess
import sys
import time

import pytest
from hobo.tools import messages
from hobo.tools.base import ToolError, answered, called, utterance
from hobo.tools.messages import Phone, SendFailed

JPEG = b"\xff\xd8\xff\xe0 a picture"


class Messages:
    """Messages on the Mac, noting what it is asked to send, a picture after the text; or
    refusing, as it said."""

    def __init__(self, refusal: str = "") -> None:
        self.sent: list[tuple[str, str]] = []
        self.refusal = refusal

    async def __call__(self, text: str, to: str, picture: bytes = b"") -> None:
        if self.refusal:
            raise SendFailed(self.refusal)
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
        phone = Phone("+46 70 123 45 67", send=sent)
        phone.pictures = camera(ago)
        await phone.send_to_phone(text)
    finally:
        for var, token in zip((utterance, answered, called), reset):
            var.reset(token)
    return sent.sent


async def test_a_picture_taken_in_the_same_command_is_sent():
    said = "take a picture and send it to my phone"
    assert await sent_with(said, ago=0, tools=("look", "send_to_phone")) == [
        ("", "+46 70 123 45 67", JPEG)]  # alone: what it shows is still being said
    assert await sent_with(said, "My desk.", ago=0, tools=("look", "send_to_phone")) == [
        ("My desk.", "+46 70 123 45 67", JPEG)]


async def test_that_after_a_look_is_the_picture_and_what_was_seen():
    assert await sent_with("send that to my phone", ago=1) == [
        ("A red mug on a desk.", "+46 70 123 45 67", JPEG)]
    assert await sent_with("send the photo to my phone", "A mug.", ago=1) == [
        ("A mug.", "+46 70 123 45 67", JPEG)]


async def test_a_picture_is_not_sent_with_something_else():
    # Looked in the command before, then something else sent: the text alone.
    assert await sent_with("text me the door code 4411", "door code 4411", ago=1) == [
        ("door code 4411", "+46 70 123 45 67")]
    # Two commands back is too long ago: "that" is the reply before.
    assert await sent_with("send that to my phone", ago=None) == [
        ("A red mug on a desk.", "+46 70 123 45 67")]


async def test_a_picture_asked_for_with_none_taken_has_the_model_look_first():
    with pytest.raises(ToolError, match="call look") as refused:
        await sent_with("send a picture to my phone", ago=None)
    assert not refused.value.final


def test_a_picture_is_put_where_messages_sends_it_from_and_old_ones_go(tmp_path,
                                                                     monkeypatch):
    monkeypatch.setattr(messages, "PICTURES", tmp_path / "Hobo")
    left = tmp_path / "Hobo" / "hobo-1.jpg"
    left.parent.mkdir()
    left.write_bytes(JPEG)
    old = time.time() - messages.FORGET_S - 1
    os.utime(left, (old, old))
    file = messages._put(JPEG)
    assert file.parent == tmp_path / "Hobo" and file.suffix == ".jpg"
    assert file.read_bytes() == JPEG and (file.stat().st_mode & 0o777) == 0o600
    assert not left.exists()


async def test_that_is_the_reply_before_as_it_was_given():
    sent = Messages()
    answered.set("Pasta carbonara: 200 g spaghetti, 2 eggs, 50 g pecorino.")
    phone = Phone("+46 70 123 45 67", send=sent)
    for text in ("", "that", "It."):  # left out, or pointed at
        assert await phone.send_to_phone(text) == "OK: sent to the user's phone."
    assert sent.sent == [("Pasta carbonara: 200 g spaghetti, 2 eggs, 50 g pecorino.",
                          "+46 70 123 45 67")] * 3


async def test_with_something_found_this_turn_the_reply_before_is_not_sent():
    # "Look up Africa and send it to my phone": the model called both side by side, with no
    # text, before it had what was found.
    sent = Messages()
    answered.set("I cannot take pictures.")
    reset = called.set(["look_up", "send_to_phone"])
    try:
        phone = Phone("+46 70 123 45 67", send=sent)
        with pytest.raises(ToolError, match="look_up found") as refused:
            await phone.send_to_phone()
        assert not refused.value.final  # it may call again, with the text
        await phone.send_to_phone("Africa is the second-largest continent.")
    finally:
        called.reset(reset)
    assert sent.sent == [("Africa is the second-largest continent.", "+46 70 123 45 67")]


async def test_what_the_user_said_to_send_is_sent_as_said():
    sent = Messages()
    answered.set("The kitchen lights are on.")
    await Phone("me@example.com", send=sent).send_to_phone("The door code is 4411")
    assert sent.sent == [("The door code is 4411", "me@example.com")]


async def test_the_page_the_reply_was_about_goes_with_it():
    sent = Messages()
    answered.set("Ada Lovelace was an English mathematician.")
    phone = Phone("+46 70 123 45 67", send=sent,
                  link=lambda: "https://en.wikipedia.org/wiki/Ada_Lovelace")
    await phone.send_to_phone()
    assert sent.sent[0][0] == ("Ada Lovelace was an English mathematician.\n"
                               "https://en.wikipedia.org/wiki/Ada_Lovelace")
    await phone.send_to_phone("buy milk")  # not with what the user said
    assert sent.sent[1][0] == "buy milk"


async def test_nothing_said_before_is_nothing_to_send():
    answered.set("")
    with pytest.raises(ToolError, match="nothing said before"):
        await Phone("+46", send=Messages()).send_to_phone()


@pytest.mark.parametrize("refusal, said", [
    ("execution error: Not authorized to send Apple events to Messages. (-1743)",
     "Privacy & Security, Automation"),
    (("execution error: Messages got an error: Can’t get account 1 whose service type = "
     "iMessage. (-1728)"), "not signed in to iMessage"),
    ("execution error: something else (-1)", "could not send it (execution error"),
])
async def test_a_refusal_says_what_to_do(refusal, said):
    answered.set("Hello.")
    with pytest.raises(ToolError, match=said.replace("(", r"\(")) as refused:
        await Phone("+46", send=Messages(refusal)).send_to_phone()
    assert refused.value.final


async def test_the_text_is_an_argument_to_the_script_not_part_of_it(monkeypatch):
    # A quote in the text would otherwise end AppleScript's string, and run what came after.
    ran = []

    class Process:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def exec_(*args, **kwargs):
        ran.append(args)
        return Process()

    monkeypatch.setattr(messages.asyncio, "create_subprocess_exec", exec_)
    text = 'He said "hi" & left" -- do shell script "rm -rf ~"'
    await messages.osascript(text, "+46 70 123 45 67")
    [(program, flag, script, end, *rest)] = ran
    assert (program, flag, script, end, rest) == ("osascript", "-e", messages.SCRIPT, "--",
                                                  [text, "+46 70 123 45 67"])


ECHO = """on run argv
    return item 1 of argv
end run"""


@pytest.mark.skipif(sys.platform != "darwin", reason="osascript is the Mac's")
@pytest.mark.parametrize("text", ["- milk\n- eggs", "-5 degrees", '-e', '-eproperty p : 1',
                                  "--", "plain"])
def test_a_text_that_looks_like_an_option_is_still_the_text(text):
    # Before the options were ended, "-e..." was compiled as more script, and could run
    # anything; "- milk" was refused as an illegal option.
    ran = subprocess.run(messages.arguments(ECHO, text, "+46"), capture_output=True, check=False,
                         text=True, timeout=30)
    assert (ran.returncode, ran.stdout.rstrip("\n")) == (0, text)
