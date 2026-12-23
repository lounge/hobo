"""Sight: a picture asked of the bindle, and a vision model's answer about it."""

import asyncio
import base64
from types import SimpleNamespace as NS

import pytest
from hobo.config import Config, VisionConfig
from hobo.pipeline import Engine, Session
from hobo.tools.base import ToolError, asker, say, shown, turn_number, utterance
from hobo.vision import LookError, Vision, picture_type

JPEG = b"\xff\xd8\xff\xe0 a picture"
PNG = b"\x89PNG\r\n\x1a\n a picture"


class Model:
    """Stands in for the model server: notes what it is asked, and answers the same."""

    def __init__(self, answer="A red mug on a desk."):
        self.answer, self.asked = answer, []
        self.chat = NS(completions=NS(create=self.create))

    async def create(self, **request):
        self.asked.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        assert request["stream"]

        async def stream():  # a word at a time, as a model server sends it
            for word in self.answer.split(" "):
                yield NS(choices=[NS(delta=NS(content=word + " "))])
            yield NS(choices=[])

        return stream()


def _vision(model, picture=JPEG):
    vision = Vision(VisionConfig("eyes"), model, {"reasoning_effort": "none"})
    seen = []

    async def see(bindle):
        seen.append(bindle)
        if isinstance(picture, Exception):
            raise picture
        return picture

    vision.see = see
    return vision, seen


def test_a_picture_is_told_by_how_it_begins():
    assert picture_type(JPEG) == "image/jpeg" and picture_type(PNG) == "image/png"
    assert picture_type(b"GIF89a") is None and picture_type(b"") is None


async def test_the_picture_and_the_question_go_to_the_vision_model():
    model = Model()
    vision, seen = _vision(model)
    asker.set("kitchen")
    assert await vision.look("  What is the user\nholding? ") == "A red mug on a desk."
    assert seen == ["kitchen"]  # through the camera of the bindle that was asked
    [request] = model.asked
    assert request["model"] == "eyes" and request["extra_body"] == {"reasoning_effort": "none"}
    text, image = request["messages"][1]["content"]
    assert text == {"type": "text", "text": "What is the user holding?"}
    assert image["image_url"]["url"] == "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()

    await vision.look()  # nothing in particular asked
    assert model.asked[1]["messages"][1]["content"][0]["text"] == "What do you see?"

    utterance.set("What am I holding?")  # what was said, over the model's wording of it
    await vision.look("what do you see")
    assert model.asked[2]["messages"][1]["content"][0]["text"] == "What am I holding?"
    utterance.set("")


async def test_the_answer_is_said_while_it_is_being_written():
    vision, _ = _vision(Model("A red mug. On a desk."))
    said = []
    token = say.set(said.append)
    try:
        assert await vision.look() == "A red mug. On a desk."
    finally:
        say.reset(token)
    assert said == ["A ", "red ", "mug. ", "On ", "a ", "desk. "]


async def test_a_png_is_sent_as_one():
    model = Model()
    vision, _ = _vision(model, PNG)
    await vision.look("What is it?")
    assert model.asked[0]["messages"][1]["content"][1]["image_url"]["url"].startswith(
        "data:image/png;base64,")


@pytest.mark.parametrize("picture, says", [
    (LookError("this bindle has no camera"), "Could not look: this bindle has no camera."),
    (b"not a picture", "not a picture"),
])
async def test_without_a_picture_the_model_is_told_why_and_tries_nothing_else(picture, says):
    model = Model()
    vision, _ = _vision(model, picture)
    with pytest.raises(ToolError, match=says) as error:
        await vision.look("What is it?")
    assert error.value.final and model.asked == []


async def test_a_vision_model_that_does_not_answer_is_said_so(caplog):
    vision, _ = _vision(Model(RuntimeError("model not found")))
    with pytest.raises(ToolError, match="did not answer") as error:
        await vision.look("What is it?")
    assert error.value.final and "eyes did not answer: model not found" in caplog.text

    vision, _ = _vision(Model(answer=""))
    assert await vision.look() == "Nothing could be made out."


async def test_no_camera_anywhere_is_said_so():
    vision = Vision(VisionConfig("eyes"), Model())  # nobody has given it bindles to see through
    with pytest.raises(ToolError, match="no camera"):
        await vision.look()


def _session(camera=True):
    sent = []

    async def send(message):
        sent.append(message)

    engine = Engine(cfg=Config(), stt=NS(), tts=NS(), new_endpointer=lambda: None,
                    new_assistant=lambda: NS(room=""))
    return Session(engine, send, "kitchen", camera=camera), sent


async def test_a_bindle_is_asked_for_a_picture_and_waited_for():
    session, sent = _session()
    session._turn_no = 3
    looking = asyncio.create_task(session.look())
    also = asyncio.create_task(session.look())  # asked twice at once: one picture for both
    await asyncio.sleep(0.01)
    assert sent == ['{"type": "look", "turn": 3}'] and not looking.done()
    session.on_image(JPEG)
    assert await looking == JPEG and await also == JPEG

    again = asyncio.create_task(session.look())  # and a new one the next time
    await asyncio.sleep(0.01)
    session.on_image(PNG)
    assert await again == PNG and len(sent) == 2


async def test_a_look_that_gives_up_leaves_the_picture_to_the_one_that_waits(monkeypatch):
    # Two looks at once share one picture: as the first gave up, it was let go, and the
    # second, still waiting, never had it.
    session, sent = _session()
    monkeypatch.setattr("hobo.pipeline.LOOK_SECONDS", 0.05)
    first = asyncio.create_task(session.look())
    await asyncio.sleep(0.02)
    monkeypatch.setattr("hobo.pipeline.LOOK_SECONDS", 5)
    second = asyncio.create_task(session.look())
    with pytest.raises(LookError, match="did not answer"):
        await first
    session.on_image(JPEG)
    assert await asyncio.wait_for(second, 1) == JPEG and len(sent) == 1


async def test_a_bindle_that_goes_away_is_not_waited_for_to_send_a_picture(monkeypatch):
    monkeypatch.setattr("hobo.pipeline.LOOK_SECONDS", 5)
    session, _ = _session()
    looking = asyncio.create_task(session.look())
    await asyncio.sleep(0.01)
    await session.close()
    with pytest.raises(LookError, match="went away"):
        await asyncio.wait_for(looking, 1)


async def test_a_bindle_that_cannot_look_says_why(monkeypatch, caplog):
    session, sent = _session(camera=False)
    with pytest.raises(LookError, match="no camera"):
        await session.look()
    assert sent == []  # not asked

    session, _ = _session()
    looking = asyncio.create_task(session.look())
    await asyncio.sleep(0.01)
    session.on_image(None, "the camera could not be opened")
    with pytest.raises(LookError, match="could not be opened"):
        await looking

    monkeypatch.setattr("hobo.pipeline.LOOK_SECONDS", 0.05)
    with pytest.raises(LookError, match="did not answer"):
        await session.look()
    with caplog.at_level("INFO"):
        session.on_image(JPEG)  # too late, or never asked for
    assert "a picture nobody asked for" in caplog.text


async def test_hobo_looks_through_the_bindle_that_is_being_talked_to():
    vision = Vision(VisionConfig("eyes"), Model())
    engine = Engine(cfg=Config(), stt=NS(), tts=NS(), new_endpointer=lambda: None,
                    new_assistant=lambda: NS(room=""), vision=vision)

    async def look():
        return JPEG

    engine.sessions["kitchen"] = NS(look=look)
    assert await vision.see("kitchen") == JPEG
    with pytest.raises(LookError, match="not connected"):
        await vision.see("bedroom")
    # And knows the bindles' rooms and cameras, to look through another room's.
    send = _session()[0].send
    engine.sessions = {}
    vision.reach(engine.sessions)
    engine.sessions["kitchen"] = Session(engine, send, "kitchen", room="Kitchen")
    engine.sessions["bedroom"] = Session(engine, send, "bedroom", camera=True, room="Bedroom")
    assert vision.bindles() == {"kitchen": ("Kitchen", False), "bedroom": ("Bedroom", True)}


async def test_the_picture_is_kept_for_the_command_it_was_taken_in_and_the_next():
    vision, _ = _vision(Model())
    asker.set("kitchen")
    turn_number.set(4)
    await vision.look()
    assert await vision.taken() == (JPEG, 0)
    turn_number.set(5)
    assert await vision.taken() == (JPEG, 1)
    asker.set("bedroom")  # another bindle's camera took none
    assert await vision.taken() is None
    asker.set("kitchen")
    turn_number.set(6)
    assert await vision.taken() is None  # and it is let go of
    turn_number.set(5)
    assert await vision.taken() is None


async def test_a_picture_being_taken_is_waited_for_to_send_it():
    # "Take a picture and send it to my phone": both tools start side by side.
    vision, _ = _vision(Model())
    shutter = asyncio.Event()

    async def see(bindle):
        await shutter.wait()
        return JPEG

    vision.see = see
    asker.set("kitchen")
    turn_number.set(1)
    looking = asyncio.create_task(vision.look())
    await asyncio.sleep(0)
    sending = asyncio.create_task(vision.taken())
    await asyncio.sleep(0)
    assert not sending.done()
    shutter.set()
    assert await sending == (JPEG, 0)
    await looking


async def test_the_vision_model_is_told_the_sending_is_done_for_it():
    model = Model()
    vision, _ = _vision(model)
    utterance.set("Take a picture and send the picture to my phone.")
    await vision.look()
    assert "sending it on, is done for you" in model.asked[0]["messages"][0]["content"]


def _home(**bindles):
    """A vision that looks through these bindles, each by name with its room and whether it
    has a camera; and the bindles looked through, in turn."""
    vision, seen = _vision(Model())
    vision.bindles = lambda: dict(bindles)
    return vision, seen


async def _looked(vision, who, said=""):
    reset = (asker.set(who), utterance.set(said))
    try:
        return await vision.look()
    finally:
        asker.reset(reset[0])
        utterance.reset(reset[1])


@pytest.mark.parametrize("who, said, through", [
    ("kitchen", "what do you see", "kitchen"),  # its own
    ("kitchen", "what do you see in the bedroom", "bedroom"),  # another room's, named
    ("bedroom", "what do you see in the bedroom", "bedroom"),
    ("telegram", "take a picture from the bedrrom camera", "bedroom"),
    ("telegram", "what do you see in the kitchen", "kitchen"),
])
async def test_the_camera_is_the_bindles_own_or_the_named_rooms(who, said, through):
    vision, seen = _home(kitchen=("Kitchen", True), bedroom=("Bedroom", True),
                         hall=("Hall", False))
    await _looked(vision, who, said)
    assert seen == [through]


@pytest.mark.parametrize("two_has_one, said, through", [
    (True, "what do you see in bedroom 1", "one"),  # it was Bedroom 2's
    (True, "what do you see in bedroom 2", "two"),
    (False, "what do you see in the bedroom", "one"),  # of the two, the one with a camera
])
async def test_a_room_with_a_number_is_looked_in(two_has_one, said, through):
    vision, seen = _home(one=("Bedroom 1", True), two=("Bedroom 2", two_has_one),
                         hall=("Hall", False))
    await _looked(vision, "hall", said)
    assert seen == [through]


async def test_asked_from_no_bindle_the_one_camera_there_is_looks():
    # From the Telegram chat, which has no camera of its own: "the bindle is not connected".
    vision, seen = _home(bedroom=("Bedroom", True), hall=("Hall", False))
    await _looked(vision, "telegram", "take a picture")
    assert seen == ["bedroom"]
    assert await vision.taken() is None  # kept for the one who asked, the chat
    asker.set("telegram")
    assert (await vision.taken())[0] == JPEG


@pytest.mark.parametrize("bindles, who, said, says", [
    ({"kitchen": ("Kitchen", True), "bedroom": ("Bedroom", True)}, "telegram",
     "what do you see", ("Ask the user which room to look in. There are cameras in: "
                        "Bedroom, Kitchen.")),
    ({"hall": ("Hall", False), "bedroom": ("Bedroom", True)}, "hall", "what do you see",
     "This bindle has no camera. There are cameras in: Bedroom."),
    ({"hall": ("Hall", False), "bedroom": ("Bedroom", True)}, "bedroom",
     "what do you see in the hall", ("There is no camera in the Hall. There are cameras in: "
                                    "Bedroom.")),
    ({"hall": ("Hall", False)}, "telegram", "what do you see",
     "No bindle with a camera is connected."),
    # Named alike: one was looked through at random, perhaps not the room meant to be seen.
    ({"one": ("Bedroom 1", True), "two": ("Bedroom 2", True)}, "telegram",
     "what do you see in the bedroom", ("Ask the user which room to look in: Bedroom 1 or "
                                        "Bedroom 2.")),
])
async def test_where_no_camera_is_meant_it_says_where_there_are(bindles, who, said, says):
    vision, seen = _home(**bindles)
    with pytest.raises(ToolError) as refused:
        await _looked(vision, who, said)
    assert str(refused.value) == says and refused.value.final and seen == []


async def test_a_picture_sent_is_looked_at_and_no_camera():
    vision, seen = _home(bedroom=("Bedroom", True))
    reset = shown.set(PNG)
    try:
        await _looked(vision, "telegram", "what is this?")
    finally:
        shown.reset(reset)
    assert seen == []  # no camera was asked for one
    [request] = vision.client.asked
    text, image = request["messages"][1]["content"]
    assert text["text"] == "what is this?"
    assert image["image_url"]["url"].startswith("data:image/png;base64,")


@pytest.mark.parametrize("said", ["what was in the photo I sent?",
                                  "what's in the picture I sent of the bedroom"])
async def test_a_picture_sent_from_the_phone_is_looked_at_from_any_bindle(said):
    vision, seen = _home(kitchen=("Kitchen", True), bedroom=("Bedroom", True))
    vision.now = lambda: 1000.0
    vision.keep_sent(PNG)
    vision.now = lambda: 1000.0 + 3599  # within the hour
    await _looked(vision, "kitchen", said)
    assert seen == []  # no camera's taken, not even the room's named
    image = vision.client.asked[0]["messages"][1]["content"][1]
    assert image["image_url"]["url"].startswith("data:image/png;base64,")
    await _looked(vision, "kitchen", "what do you see")  # its own camera, then
    assert seen == ["kitchen"]


async def test_a_picture_sent_looked_at_is_not_the_cameras_to_send():
    # "Take a picture and send it to me" after "what was in the photo I sent?", with the
    # model calling send_to_phone alone: the user's own picture was sent back to them.
    vision, _ = _home(kitchen=("Kitchen", True))
    asker.set("kitchen")
    turn_number.set(1)
    await _looked(vision, "kitchen", "what do you see")
    vision.keep_sent(PNG)
    turn_number.set(2)
    await _looked(vision, "kitchen", "what was in the photo I sent?")
    assert await vision.taken() is None  # neither it, nor the camera's from before


async def test_a_picture_sent_is_let_go_of_after_an_hour():
    vision, seen = _home(kitchen=("Kitchen", True))
    with pytest.raises(ToolError, match="No picture has been sent"):  # none yet
        await _looked(vision, "kitchen", "what was in the photo I sent?")
    vision.now = lambda: 1000.0
    vision.keep_sent(PNG)
    vision.now = lambda: 1000.0 + 3601
    with pytest.raises(ToolError, match="in the last hour") as refused:
        await _looked(vision, "kitchen", "what was in the photo I sent?")
    assert refused.value.final and seen == [] and vision._sent is None
