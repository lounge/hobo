"""What is said over a reply without the wake word, and what of it is carried on as a
command (`heard.cuts_in`), the reply's own voice in it taken out first (`own_voice`,
`past_own`): a table each, each case with what went wrong without it."""

import pytest
from hobo.heard import cuts_in

# What was heard, and what `cuts_in` makes of it: None, not for the assistant; "", quiet
# and nothing more; otherwise the command carried on.
CUTS_IN = [
    # Quiet, and nothing more.
    ("Stop.", ""), ("Shut up!", ""), ("Okay, stop.", ""), ("Stop, stop.", ""), ("No.", ""),
    ("Be quiet", ""), ("No, thanks.", ""), ("No, no.", ""),
    # "Wait" said longer is a "wait", and what comes after it the command. Cut at the
    # "wait", "Wait a minute." was "a minute." for the model, which could set a timer of it.
    ("Wait a minute.", ""), ("Wait a second!", ""),
    ("Wait a minute, what's the time?", "what's the time?"),
    # Said apart from the lead-in, what follows is a command, or a correction.
    ("No, I meant Gothenburg.", "I meant Gothenburg."),
    ("Stop, what is the weather?", "what is the weather?"),
    ("Okay, never mind, turn on the lights", "turn on the lights"),
    ("No, the kitchen.", "the kitchen."),
    ("Stop—what's the time?", "what's the time?"),
    ("No, no, the kitchen", "the kitchen"),
    # A lead-in run straight into what follows is a word of what is said. Of "stop" and
    # "cancel", a command, all of it: it was "the music" that the model was asked, and
    # "the timer".
    ("Stop the music.", "Stop the music."), ("Cancel my alarm", "Cancel my alarm"),
    ("Okay, stop playing music", "Okay, stop playing music"),
    ("Stop the music at 7:30", "Stop the music at 7:30"),
    # Said apart, the lead-in is still only that; and "stop stop" is no command.
    ("Cancel. Play some jazz.", "Play some jazz."), ("Stop stop.", ""), ("Cancel, stop.", ""),
    # Of the others, said to someone in the room: cut at the "no", "way!" and "problem."
    # were commands for the model, and a list of such phrases grew by one each time.
    ("No way!", None), ("No problem.", None), ("Okay, no worries, I'll do it.", None),
    ("No kidding.", None), ("No rush.", None), ("No problem at all, take your time.", None),
    ("No idea what he meant.", None), ("Wait for me!", None), ("Wait up.", None),
    ("Never mind him.", None),
    # As often said to someone in the room ("coffee?") as to the assistant, which "stop"
    # still stops.
    ("No thanks.", None),
    # Talk in the room is not for the assistant.
    ("I think it lies on islands.", None), ("Stockholm", None), ("Nobody stop me", None),
    ("Notable.", None),
    # What follows a lead-in is cut where its words end, not at a space: "7:30" is two
    # words, as "AC/DC" and "twenty-five" are. Counted by the spaces, it was cut from the
    # wrong place, or looked at again for ever: "no, make it 7:30" broke the turn.
    ("No, make it 7:30.", "make it 7:30."),
    ("Wait, it's 3.5 degrees", "it's 3.5 degrees"),
    ("Stop, play AC/DC", "play AC/DC"),
    ("No, set alarms at 7:30 and 8:15.", "set alarms at 7:30 and 8:15."),
    ("No, wait, the twenty-five minute timer", "the twenty-five minute timer"),
    # The assistant's name first: what follows is for it, run straight in or not.
    ("Hobo, stop the music.", "stop the music."),
    ("Hobo, no, set it to 7:30", "set it to 7:30"),
    ("Okay,Hobo, turn on the lights", "turn on the lights"),
    ("Hobo, no way.", "no way."),
]


@pytest.mark.parametrize("text, expected", CUTS_IN)
def test_what_cuts_in_on_a_reply_and_what_is_carried_on(text, expected):
    assert cuts_in(text) == expected


SAYING = "Svalbard is a remote Arctic island group. It is not raining there now."

# What was heard over the reply above, where the bindle left some of its voice in what it
# heard, and what is made of it, as `Session._make_out` makes it: None, the reply's own
# voice or not for the assistant; "", quiet; otherwise the command carried on.
OVER_OWN_VOICE = [
    # All of it the reply's, by its words: "no" is in "not" and "now", but is no word of it.
    ("Arctic island group.", None), ("It is not raining", None), ("No.", ""),
    # Whisper made a "no" of the reply's "is a remote", which cut it off and was asked
    # "Arctic island." as a command.
    ("No, Arctic island.", None), ("Wait, remote Arctic island group.", None),
    # A "no" with words of the person's own is a "no", and a call for quiet is the
    # person's, whatever follows.
    ("No, the kitchen.", "the kitchen."), ("No, stop.", ""),
    ("Wait a minute, raining there now", ""),
    # After a lead-in Whisper makes of nothing else, or the assistant's name, the reply's
    # words are no command.
    ("Stop, a remote Arctic island.", ""), ("Hobo, Arctic island group.", ""),
    ("Never mind, Arctic island group", ""),
    # The reply's words heard before what the person said kept it from cutting in at all.
    ("Remote Arctic island. No, the kitchen.", "the kitchen."),
    ("It is not raining there now. Stop.", ""),
    # Not when run straight into them, as the reply's own words go on: Whisper writes a
    # pause where one voice gives way to another.
    ("Arctic island group no the kitchen", None),
]


@pytest.mark.parametrize("text, expected", OVER_OWN_VOICE)
def test_the_replys_own_voice_heard_over_it_is_not_the_persons(text, expected):
    from hobo.heard import own_voice, past_own

    said = past_own(text, SAYING)
    assert (None if own_voice(said, SAYING) else cuts_in(said, saying=SAYING)) == expected


ROOMS = ["Bedroom", "Living Room", "Kitchen", "Hall"]


@pytest.mark.parametrize("text, room", [
    ("What do you see in the bedroom?", "Bedroom"),
    ("look in the living room", "Living Room"), ("look in the livingroom", "Living Room"),
    # Typed in the Telegram chat, wrong: the look went through no camera at all.
    ("tack a picture from the bedrrom camera and send it to me", "Bedroom"),
    ("is anyone in the kitchen?", "Kitchen"),  # no word for looking: all of it, then
    # The room of something else said with it is not where to look.
    ("turn off the bedroom lights and tell me what you see", None),
    ("what do you see", None), ("what do you see in the attic", None),
    ("take a picture in the hall", "Hall"), ("look at all of it", None),  # "all" is no hall
])
def test_the_room_whose_camera_is_meant(text, room):
    from hobo.heard import rooms_to_look_in

    assert rooms_to_look_in(text, ROOMS) == ([room] if room else [])


@pytest.mark.parametrize("text, rooms", [
    # Digits went from what was said, not from the names: each was Bedroom 2's camera.
    ("what do you see in bedroom 1", ["Bedroom 1"]), ("look in bedroom 2", ["Bedroom 2"]),
    ("look in bedroom one", ["Bedroom 1"]),
    # Named alike, for the user to be asked which: it was the last of them, by its name.
    ("what do you see in the bedroom", ["Bedroom 1", "Bedroom 2"]),
    ("what do you see in the kök", ["Kök"]),  # as were letters not in English
])
def test_rooms_with_numbers_or_named_alike(text, rooms):
    from hobo.heard import rooms_to_look_in

    assert rooms_to_look_in(text, ["Bedroom 1", "Bedroom 2", "Kök", "Kitchen"]) == rooms


@pytest.mark.parametrize("text, points", [
    ("What was in the photo I sent?", True), ("I sent you a picture, what is it?", True),
    ("what is in the image on telegram", True), ("what's in the picture I just texted", True),
    ("describe the photo from my phone", True),
    # Not "send", as Whisper hears it at times: that is the shortcut to send, after this.
    ("Sent the picture to my phone.", False), ("send the picture to my phone", False),
    ("what do you see", False), ("take a photo", False),
])
def test_a_picture_sent_from_the_phone_pointed_at(text, points):
    from hobo.heard import asks_about_sent

    assert asks_about_sent(text) == points


@pytest.mark.parametrize("text, asks", [
    ("Take a picture and send it to me.", True), ("take a picture and send it", True),
    ("Take a picture from bedroom and send it to me.", True),
    ("Take a photo in the kitchen and send it to my phone.", True),
    ("Take a picture and send it to me from the bedroom.", True),
    ("Can you snap a pic and text it to me?", True), ("Take a picture, then send it.", True),
    ("Send me a picture from the bedroom.", True), ("send me a photo", True),
    ("send a picture to my phone", True),
    # The one taken before (`asks_to_send`), or one that is not to be sent.
    ("send me the picture", False), ("send that to my phone", False), ("take a picture", False),
    # Someone else's phone, or more to do, or later: the model's, or a timer's.
    ("take a picture and send it to Anna", False), ("send a picture to Anna", False),
    ("take a picture and turn off the lights and send it to me", False),
    ("take a picture and send it to me and turn off the lights", False),
    ("What do you see in the bedroom? Take a picture and send it to me.", False),
    ("take a picture at 7 and send it to me", False),
    ("take a picture in 5 minutes and send it to me", False),
    ("send me a picture tomorrow morning", False),
    ("take a picture and send it to me every hour", False),
    ("what was in the photo I sent?", False),
])
def test_a_picture_asked_to_be_taken_and_sent(text, asks):
    from hobo.heard import asks_for_a_picture

    assert asks_for_a_picture(text) == asks


@pytest.mark.parametrize("text, day", [
    # As it was asked: the model told the time, the weather and the news, and nothing of the
    # calendar.
    ("Run the morning summary.", "today"),
    ("What's my day like?", "today"), ("What does my day look like tomorrow?", "tomorrow"),
    ("How's my day looking?", "today"), ("Give me my daily briefing", "today"),
    ("Hobo, summary of the day please", "today"), ("What will my day be like tomorrow", "tomorrow"),
    # The past, the calendar alone, and the day it is, are the model's.
    ("How was my day?", ""), ("What's on today?", ""), ("What day is it?", ""),
    ("My day was long.", ""),
])
def test_what_plainly_asks_what_the_day_holds(text, day):
    from hobo.heard import asks_about_the_day

    assert asks_about_the_day(text) == day
