"""The tool loop, driven by a scripted stand-in for the model server."""

import asyncio
import dataclasses
import logging
from datetime import datetime
from types import SimpleNamespace as NS

import openai
import pytest
from hobo.config import ConversationConfig, LLMConfig
from hobo.devices import fake_home
from hobo.fakes import FAKE_PHONE
from hobo.heard import asks_to_look, asks_to_send, awaits_answer, leaves_rude, without_offer
from hobo.llm import (
    AS_IT_RINGS,
    GROANS,
    MAX_ROUNDS,
    NAMES,
    RUDE,
    SENT_PICTURE,
    THINKING_SHOWS,
    Answer,
    Assistant,
    Thinking,
    new_client,
    part_of_day,
    the_day_asked,
    with_the_hour,
)
from hobo.memory import Memory
from hobo.tools.base import Tool, ToolError, asker, here, shown, turn_number, utterance
from hobo_rig import REFUSED, ModelServer, Unpaired
from hobo_rig import chunk as _chunk
from hobo_rig import tool_call as _tool
from hobo_rig import unpaired as _unpaired


@pytest.fixture(autouse=True)
def every_call_has_its_result():
    """However a test drives the assistant, no request it sends leaves a call unpaired:
    one refused that the test then swallowed (a turn cut off) is found here."""
    REFUSED.clear()
    yield
    assert REFUSED == []


def _assistant(client, **kwargs):
    home, actions = fake_home()
    assistant = Assistant(LLMConfig(model="m"), home.tools, home.description, client=client,
                          now=lambda: datetime(2026, 12, 6, 7, 5), **kwargs)
    return assistant, actions


def _said(request):
    return [m["content"] for m in request["messages"] if m["role"] == "user"]


def _hearing(assistant, name: str) -> list[str]:
    """What the tool `name` is told was said (`utterance`), each time it is called: in the
    turn, as it is put back once the turn is over."""
    heard, tool = [], assistant.tools[name]

    async def noting(**arguments):
        heard.append(utterance.get())
        return await tool.handler(**arguments)

    assistant.tools[name] = dataclasses.replace(tool, handler=noting)
    return heard


async def test_tool_call_split_across_chunks_then_reply():
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target": "kit', "a")]),
         _chunk(tool_calls=[_tool(0, None, 'chen", "on": false}')])],
        [_chunk("Kitchen "), _chunk("is off.")],
    )
    assistant, actions = _assistant(client)
    spoken = []
    turn = await assistant.ask("kitchen off", on_text=spoken.append)

    assert actions == [("set_state", "Kitchen", {"on": False})]
    assert turn.reply == "Kitchen is off." and spoken == ["Kitchen ", "is off."]
    assert turn.first_tool_at is not None
    # Done once the tool has finished, which is before the reply's first word.
    assert turn.first_tool_at <= turn.done_at <= turn.first_text_at
    # The second request carries the tool result back to the model.
    assert client.requests[1]["messages"][-1] == {
        "role": "tool", "tool_call_id": "a", "content": "OK: Kitchen (room) on=False"}


async def test_the_reply_is_all_that_was_said_and_not_its_last_round_alone():
    # It was "Kitchen is off.": the Telegram chat, which sends the reply, the dashboard and
    # the turns kept lost what was said before the tool was called.
    client = ModelServer(
        [_chunk("Let me check the kitchen. "),
         _chunk(tool_calls=[_tool(0, "set_lights", '{"target": "kitchen", "on": false}',
                                  "a")])],
        [_chunk("Kitchen "), _chunk("is off.")],
    )
    assistant, _ = _assistant(client)
    spoken = []
    turn = await assistant.ask("kitchen off", on_text=spoken.append)
    assert turn.reply == "Let me check the kitchen. Kitchen is off."
    assert "".join(spoken) == "Let me check the kitchen. Kitchen is off."
    # The conversation keeps each round as it was: the first with its call.
    assert [m.get("content") for m in assistant.history if m["role"] == "assistant"] == [
        "Let me check the kitchen. ", "Kitchen is off."]


async def test_the_room_the_user_is_in_is_told_to_the_model_last_and_to_the_tools():
    seen = []

    async def where() -> str:
        seen.append(here.get())
        return "OK"

    client = ModelServer([_chunk(tool_calls=[_tool(0, "where", "{}", "a")])],
                            [_chunk(content="Done.")], [_chunk(content="Done.")])
    assistant, _ = _assistant(client)
    assistant.tools["where"] = Tool("where", "", {"type": "object", "properties": {}}, where)
    plain = assistant.system
    assistant.room = "Kitchen"
    await assistant.ask("turn on the lights")
    system = client.requests[0]["messages"][0]["content"]
    # After all that every bindle shares, which the model server then reads only once.
    assert system.startswith(plain) and "The user is in the Kitchen." in system[len(plain):]
    assert seen == ["Kitchen"]
    assistant.room = ""  # a bindle that has not said: the prompt is as it was
    await assistant.ask("turn on the lights")
    assert client.requests[-1]["messages"][0]["content"] == plain


async def test_what_the_home_has_now_is_offered_and_the_conversation_goes_on():
    # A light system or a speaker comes or goes while Hobo runs (`Home.follow`).
    client = ModelServer([_chunk(content="It is four.")], [_chunk(content="Done.")])
    assistant, _ = _assistant(client)
    await assistant.ask("what is the time")
    home, _ = fake_home()
    lights = [t for t in home.tools if not t.name.startswith("sonos")]
    assistant.offer(lights, "Light rooms: Kitchen")
    await assistant.ask("turn on the kitchen")
    request = client.requests[-1]
    names = [t["function"]["name"] for t in request["tools"]]
    assert "set_lights" in names and not any(n.startswith("sonos") for n in names)
    assert {"get_time", "set_mode"} <= set(names)  # its own stay
    assert request["messages"][0]["content"].endswith("\n\nLight rooms: Kitchen")
    assert _said(request) == ["what is the time", "turn on the kitchen"]


async def test_that_to_send_is_the_reply_before_as_it_was_given():
    client = ModelServer(
        [_chunk(content="It will be sunny, 4 degrees.")],
        [_chunk(content="Sent.")])
    assistant, actions = _assistant(client)
    await assistant.ask("what's the weather tomorrow")
    await assistant.ask("send that to my phone")
    assert actions[-1] == ("send_to_phone", FAKE_PHONE, "It will be sunny, 4 degrees.")
    # Sent by Hobo, not left to the model, which only says so.
    assert client.requests[-1]["tool_choice"] == "none"


async def test_send_with_nothing_said_before_is_not_said_to_be_sent():
    # First in a conversation, "Sent to my iPhone." was answered "I've sent the message to
    # your iPhone", with nothing called.
    client = ModelServer([_chunk(content="What should I send to your phone?")])
    assistant, actions = _assistant(client)
    turn = await assistant.ask("Sent to my iPhone.")
    assert actions == [] and [c.name for c in turn.calls] == ["send_to_phone"]
    told = client.requests[0]["messages"][-1]
    assert told["role"] == "tool" and "nothing said before" in told["content"]


@pytest.mark.parametrize("said", [
    "Send that to my phone.", "Sent to my iPhone.", "text it to me", "send it to my i phone",
    "Could you send the picture to my phone?",
])
def test_a_plain_send_is_sent_by_hobo(said):
    assert asks_to_send(said)


@pytest.mark.parametrize("said", [
    "text me the door code 4411", "send the weather to my phone", "send a message to Anna",
    "look up Africa and send it to my phone", "message me",
])
def test_a_send_with_more_to_it_is_left_to_the_model(said):
    assert not asks_to_send(said)


async def test_what_was_found_this_turn_is_sent_not_the_reply_before():
    # "Get tomorrow's weather and send it to my phone", with both called at once: the
    # reply before had been sent in place of the weather.
    client = ModelServer(
        [_chunk(content="The kitchen lights are on.")],
        [_chunk(tool_calls=[_tool(0, "get_weather", '{"when":"tomorrow"}', "a"),
                            _tool(1, "send_to_phone", "{}", "b")])],
        [_chunk(tool_calls=[_tool(0, "send_to_phone", '{"text":"Sunny tomorrow."}', "c")])],
        [_chunk(content="Sent.")])
    assistant, actions = _assistant(client)
    await assistant.ask("are the kitchen lights on")
    turn = await assistant.ask("get tomorrow's weather and send it to my phone")
    assert [a for a in actions if a[0] == "send_to_phone"] == [
        ("send_to_phone", FAKE_PHONE, "Sunny tomorrow.")]
    assert sorted(c.ok for c in turn.calls if c.name == "send_to_phone") == [False, True]
    # The turn after starts afresh: "send that" alone sends the reply before again.
    client.responses.append([_chunk(tool_calls=[_tool(0, "send_to_phone", "{}", "d")])])
    client.responses.append([_chunk(content="Sent.")])
    await assistant.ask("send that to my phone")
    assert actions[-1] == ("send_to_phone", FAKE_PHONE, "Sent.")


async def test_a_picture_taken_in_the_turn_is_sent_to_the_phone():
    # Asked in words of its own, which Hobo does not take for "take a picture and send it
    # to me" (`asks_for_a_picture`): the model calls both side by side.
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "look", "{}", "a"),
                            _tool(1, "send_to_phone", "{}", "b")])],
        [_chunk(content="Sent: a person at the door with a parcel.")])
    assistant, actions = _assistant(client)
    await assistant.ask("see who is at the door and send it to my phone")
    assert ("send_to_phone", FAKE_PHONE, "[picture]") in actions


async def test_two_tool_calls_in_one_response():
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target":"office","on":false}', "a")]),
         _chunk(tool_calls=[_tool(1, "sonos_control", '{"action":"pause"}', "b")])],
        [_chunk("Done.")],
    )
    assistant, actions = _assistant(client)
    turn = await assistant.ask("office off and pause")
    # Side by side: either may finish first.
    assert sorted(actions, key=str) == [("pause", "Kitchen"),
                                        ("set_state", "Office", {"on": False})]
    assert [c.ok for c in turn.calls] == [True, True]
    # Done when both had finished: neither started before the first.
    assert turn.done_at >= turn.first_tool_at + max(c.took for c in turn.calls)


@pytest.mark.parametrize("said, now", [
    # As it was said: the lights were put on the alarm, and turned on now as well, ten
    # times in ten in `hobo-eval`.
    (("Start a recurring alarm for 8 o'clock every day. Then you should start the bedroom "
      "lights and call it a wake up alarm."), False),
    # "And" alone is the lights now (`done_now`).
    ("set an alarm for 8 every day and turn on the bedroom lights", True)])
async def test_what_an_alarm_is_to_do_as_it_rings_is_not_done_now_as_well(said, now):
    # The lights first: they are held back by the words, before the alarm's call is seen.
    lights = '{"target": "bedroom", "on": true}'
    alarm = '{"at": "8:00", "repeat": "daily", "command": "start the bedroom lights"}'
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_lights", lights, "a")]),
         _chunk(tool_calls=[_tool(1, "set_timer", alarm, "b")])],
        [_chunk("Done.")],
    )
    assistant, actions = _assistant(client)
    turn = await assistant.ask(said)
    assert (("set_state", "Bedroom", {"on": True}) in actions) == now
    [timer] = [a for a in actions if a[1] == "set_timer"]
    assert timer[2]["command"] == ("" if now else "start the bedroom lights")
    # Not a call that failed, which a board shows amber: the model is told why, and what
    # to do if the alarm does not have it.
    assert [c.ok for c in turn.calls] == [True, True]
    assert (turn.calls[0].result == AS_IT_RINGS) != now


async def test_what_is_said_after_cancelling_an_alarm_is_done():
    # The lights stayed on, and the model was told to say that the alarm would do it.
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "cancel_timer", '{"name": "alarm"}', "a"),
                            _tool(1, "set_lights", '{"target":"kitchen","on":false}', "b")])],
        [_chunk("Done.")])
    assistant, actions = _assistant(client)
    turn = await assistant.ask("Cancel my alarm, then turn off the kitchen lights.")
    assert ("set_state", "Kitchen", {"on": False}) in actions
    assert AS_IT_RINGS not in [c.result for c in turn.calls]


async def test_quotes_as_a_phone_types_them_are_the_plain_ones_to_every_rule():
    client = ModelServer([_chunk("Quiet.")])
    assistant, _ = _assistant(client)
    await assistant.ask("What\u2019s my day like?")
    assert "What's my day like? (" in _said(client.requests[0])[-1]  # told what is meant


async def test_errors_are_reported_to_the_model_not_raised():
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target":"garage","on":true}', "a"),
                            _tool(1, "nope", "{}", "b"),
                            _tool(2, "set_lights", "{not json", "c")])],
        [_chunk("There is no garage.")],
    )
    assistant, actions = _assistant(client)
    turn = await assistant.ask("garage on")
    assert actions == []
    assert [c.ok for c in turn.calls] == [False, False, False]
    assert turn.done_at is None  # nothing was done
    assert "Known names" in turn.calls[0].result


async def test_no_tools_are_offered_after_a_final_error():
    async def play():
        raise ToolError("Music did NOT start.", final=True)

    client = ModelServer([_chunk(tool_calls=[_tool(0, "play", "{}", "a")])],
                            [_chunk("It did not start.")])
    assistant = Assistant(LLMConfig(model="m"), [Tool("play", "", {}, play)], "", client=client)
    turn = await assistant.ask("start the music")
    assert [r["tool_choice"] for r in client.requests] == ["auto", "none"]
    assert turn.reply == "It did not start." and turn.calls[0].final


async def test_the_model_can_ask_for_the_time():
    client = ModelServer([_chunk(tool_calls=[_tool(0, "get_time", "{}", "a")])],
                            [_chunk("Five past seven.")])
    assistant, _ = _assistant(client)
    turn = await assistant.ask("what time is it")
    assert turn.calls[0].result == "Sunday 6 December 2026, 07:05. Say the time as written."


async def test_a_long_conversation_loses_its_oldest_half_at_a_user_message():
    client = ModelServer(
        [_chunk("ok")],
        [_chunk(tool_calls=[_tool(0, "get_time", "{}", "a")])], [_chunk("Seven.")],
        [_chunk("ok")],
        [_chunk("ok")],
    )
    assistant, _ = _assistant(client, conversation=ConversationConfig(max_messages=8))
    for i in range(4):
        await assistant.ask(f"q{i}")
    # q0 (2 messages), q1 with a tool call and its result (4), q2 (2): 8, the limit.
    assert _said(client.requests[3]) == ["q0", "q1", "q2"]
    # Cut back to at most 4, but at a user message. Just the newest 4 would begin with
    # the tool result, cut off from the call it answers, which a model server refuses.
    kept = client.requests[4]["messages"][1:]
    assert _said(client.requests[4]) == ["q2", "q3"] and kept[0]["role"] == "user"
    called = {c["id"] for m in kept for c in m.get("tool_calls") or []}
    assert all(m["tool_call_id"] in called for m in kept if m["role"] == "tool")


async def test_a_conversation_starts_fresh_after_a_quiet_while():
    client = ModelServer(*[[_chunk("ok")] for _ in range(3)])
    assistant, _ = _assistant(client, conversation=ConversationConfig(quiet_reset_s=180))
    await assistant.ask("q0")
    assistant._last_turn -= 60
    await assistant.ask("q1")
    assistant._last_turn -= 200
    await assistant.ask("q2")
    assert _said(client.requests[1]) == ["q0", "q1"] and _said(client.requests[2]) == ["q2"]


async def test_rude_mode_is_switched_on_by_the_model_and_off_without_it():
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_mode", '{"mode": "rude"}', "a")])],
        [_chunk("Rude "), _chunk("mode is on.")],
        [_chunk("Rude mode is on, "), _chunk("dumbass. Happy now.")],
        [_chunk("You are welcome.")],
    )
    assistant, actions = _assistant(client, pick=lambda names: names[0])
    spoken = []
    turn = await assistant.ask("activate rude mode", on_text=spoken.append)
    # In force from the confirmation of the very turn that switched it. The reply the
    # model gives is not heard: a groan is, at once, and then the rude wording of it.
    assert spoken == [GROANS[0] + " ", "Rude mode is on, ", "dumbass. Happy now."]
    assert turn.reply == f"{GROANS[0]} Rude mode is on, dumbass. Happy now."
    # The rude wording is asked for on its own, away from the conversation and the tools.
    asked = client.requests[2]
    assert asked["messages"][0]["content"] == RUDE and "tools" not in asked
    assert asked["messages"][-1]["content"] == (
        f"Asked: activate rude mode\nReply: Rude mode is on.\nName: {NAMES[0]}")

    # The way out is not left to the model, which was not always found to take it.
    spoken.clear()
    turn = await assistant.ask("normal mode", on_text=spoken.append)
    assert not assistant.rude and len(client.requests) == 3
    assert turn.reply == "Okay, back to normal." and [c.name for c in turn.calls] == ["set_mode"]
    await assistant.ask("thanks", on_text=spoken.append)
    assert spoken == ["Okay, back to normal.", "You are welcome."] and actions == []
    # The prompt is the same in both modes, and the conversation never held an insult:
    # the model chooses its tools as ever, and has no roasting to carry on with. Nor,
    # once it is over, the curt replies of rude mode: it starts afresh from the way out.
    assert len({r["messages"][0]["content"] for r in client.requests if "tools" in r}) == 1
    assert _said(client.requests[3]) == ["normal mode", "thanks"]
    assert [m["content"] for m in client.requests[3]["messages"] if m["role"] == "assistant"
            and m["content"]] == ["Okay, back to normal."]
    # What it did is in the conversation as the model would have put it there itself: a
    # tool call with its result, which the model server insists on having together.
    call, result = client.requests[3]["messages"][-4:-2]
    assert call["tool_calls"][0]["function"] == {"name": "set_mode",
                                                 "arguments": '{"mode": "normal"}'}
    assert result == {"role": "tool", "tool_call_id": call["tool_calls"][0]["id"],
                      "content": "OK: normal mode"}


@pytest.mark.parametrize("said", [
    # As they were said to it, and heard, one night when it would not stop.
    "Deactivate Brood Mode", "Hey Hobb, stop rude mode.", "Hey, Hobot Stop Roadmood.",
    "Hey hobo, deactivate Rood Mode.", "Set yourself to standard mode.",
    "Yeah, stop being rude.", "Are you in normal mode now?", "switch to normal modes please",
    "Please turn to normal mode, please.",
    "normal mode", "turn off rude mode", "Rude mode off.", "Don't be so rude", "be nice",
    "Be polite, please.", "get out of rude mode", "stop insulting me", "exit this mode",
    "That's enough swearing.",
])
async def test_rude_mode_ends_when_asked_to_whatever_the_model_would_make_of_it(said):
    client = ModelServer()  # the model is not asked: it has nothing to answer with
    assistant, actions = _assistant(client)
    assistant.rude = True
    spoken = []
    turn = await assistant.ask(said, on_text=spoken.append)
    assert not assistant.rude and spoken == ["Okay, back to normal."] and actions == []
    assert turn.reply == "Okay, back to normal." and turn.calls[0].ok


@pytest.mark.parametrize("said", [
    "turn off the kitchen lights", "activate rude mode", "rude mode", "stop", "stop the music",
    "stop the music, I'm not in the mood", "that was rude", "how rude", "be rude",
    "it would be nice to have the lights on", "end the timer", "cancel the pasta timer",
    "set the relax scene in the bedroom", "movie time in the living room",
])
def test_what_does_not_end_rude_mode(said):
    assert not leaves_rude(said)


async def test_in_normal_mode_the_same_words_are_the_models_to_answer():
    client = ModelServer([_chunk("I am in normal mode.")])
    assistant, _ = _assistant(client)
    turn = await assistant.ask("normal mode")
    assert turn.reply == "I am in normal mode." and not turn.calls


async def test_rude_mode_ended_in_the_same_breath_as_a_command_leaves_that_to_the_model():
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target": "kitchen", "on": true}', "a")])],
        [_chunk("The kitchen lights are on.")],
    )
    assistant, actions = _assistant(client)
    assistant.rude = True
    spoken = []
    turn = await assistant.ask("stop being rude and turn on the lights in the kitchen",
                               on_text=spoken.append)
    assert not assistant.rude and actions == [("set_state", "Kitchen", {"on": True})]
    # Said as it is: no groan, and no request for a rude wording of it.
    assert spoken == ["The kitchen lights are on."] and len(client.requests) == 2
    assert turn.reply == "The kitchen lights are on."


async def test_rude_mode_ended_by_the_model_leaves_the_conversation_before_it_out():
    client = ModelServer(
        [_chunk("Done. What do you want now?")], [],  # no rude wording comes
        [_chunk(tool_calls=[_tool(0, "set_mode", '{"mode": "normal"}', "a")])],
        [_chunk("I will be polite.")],
    )
    assistant, _ = _assistant(client)
    assistant.rude = True
    await assistant.ask("lights on")
    turn = await assistant.ask("could you speak nicely")  # not words `leaves_rude` knows
    assert not assistant.rude and turn.reply == "I will be polite."
    # The turn that ended it is kept whole, its call with its result.
    assert [m["role"] for m in assistant.history] == ["user", "assistant", "tool", "assistant"]
    assert assistant.history[0]["content"] == "could you speak nicely"


async def test_rude_mode_words_the_reply_and_leaves_the_tools_alone():
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target": "kitchen", "on": false}', "a")])],
        [_chunk("Kitchen is off.")],
        [_chunk("Kitchen is off, moron.")],
        [_chunk("Sure.")],
        [],  # no rude wording comes
    )
    picks = iter([GROANS[1], NAMES[1], GROANS[2], NAMES[2]])  # where the real one picks at random
    assistant, actions = _assistant(client, pick=lambda _: next(picks))
    assistant.rude = True
    turn = await assistant.ask("kitchen off")
    assert actions == [("set_state", "Kitchen", {"on": False})]
    assert turn.reply == f"{GROANS[1]} Kitchen is off, moron." and len(turn.calls) == 1
    assert turn.kept == "Kitchen is off."  # what tells whether it asked something
    assert client.requests[2]["messages"][-1]["content"].endswith(f"Name: {NAMES[1]}")
    # A new groan and a new name with each reply, and the reply itself if nothing rude
    # comes of it, rather than a groan and no more.
    spoken = []
    turn = await assistant.ask("thanks", on_text=spoken.append)
    assert spoken == [GROANS[2] + " ", "Sure."] and turn.reply == f"{GROANS[2]} Sure."
    assert client.requests[4]["messages"][-1]["content"].endswith(f"Name: {NAMES[2]}")
    assert assistant.history[-1] == {"role": "assistant", "content": "Sure."}


@pytest.mark.parametrize("worded, spoken", [
    ([], ["Kitchen is off."]),  # nothing came of it
    ([_chunk("Kitchen is ")], ["Kitchen is ", "Kitchen is off."]),  # it broke off part-way
    ([_chunk("Kitchen is")], ["Kitchen is", " Kitchen is off."]),
])
async def test_a_rude_wording_that_fails_says_the_reply_as_it_was(worded, spoken, caplog):
    # The command was done and the groan said, and then the turn failed: nothing more.
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target": "kitchen", "on": false}', "a")])],
        [_chunk("Kitchen is off.")],
        [*worded, ConnectionError("model server went away")],
    )
    assistant, actions = _assistant(client, pick=lambda options: options[0])
    assistant.rude = True
    said = []
    turn = await assistant.ask("kitchen off", on_text=said.append)
    assert actions == [("set_state", "Kitchen", {"on": False})]
    assert said == [GROANS[0] + " ", *spoken] and turn.reply == "".join(said).strip()
    assert turn.kept == "Kitchen is off."
    assert assistant.history[-1] == {"role": "assistant", "content": "Kitchen is off."}
    assert "could not word the reply rudely" in caplog.text


async def test_a_rude_reply_cut_short_leaves_the_reply_in_the_conversation():
    waiting = asyncio.Event()

    class Hangs(ModelServer):
        async def _create(self, **kwargs):
            if "tools" not in kwargs:  # the request for the rude wording
                self.requests.append(kwargs)

                async def stream():
                    yield _chunk("Kitchen is ")
                    waiting.set()
                    await asyncio.sleep(60)

                return stream()
            return await super()._create(**kwargs)

    client = Hangs(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target": "kitchen", "on": false}', "a")])],
        [_chunk("Kitchen is off.")],
        [_chunk("ok")],
    )
    assistant, _ = _assistant(client)
    assistant.rude = True
    asking = asyncio.create_task(assistant.ask("kitchen off"))
    await waiting.wait()
    asking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asking
    # What was done and answered stays, once, for the next command to refer to.
    assert [m["role"] for m in assistant.history] == ["user", "assistant", "tool", "assistant"]
    assert assistant.history[-1]["content"] == "Kitchen is off."
    assistant.rude = False
    await assistant.ask("thanks")  # and the model server is given it as a whole
    assert [m["role"] for m in client.requests[-1]["messages"]] == [
        "system", "user", "assistant", "tool", "assistant", "user"]


async def test_a_note_is_remembered_across_restarts_until_it_is_forgotten(tmp_path):
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "remember",
                                  '{"note": "The spare key is in the blue bowl."}', "a")])],
        [_chunk("I will remember that.")],
    )
    assistant, _ = _assistant(client, memory=Memory(tmp_path / "memory.json"))
    await assistant.ask("remember that the spare key is in the blue bowl")

    client = ModelServer(
        [_chunk("In the blue bowl.")],
        [_chunk(tool_calls=[_tool(0, "forget", '{"note": "spare key"}', "a")])],
        [_chunk("Forgotten.")],
    )
    later, _ = _assistant(client, memory=Memory(tmp_path / "memory.json"))
    await later.ask("where is the spare key")
    assert "- The spare key is in the blue bowl." in client.requests[0]["messages"][0]["content"]
    await later.ask("forget about the spare key")
    assert "blue bowl" not in client.requests[2]["messages"][0]["content"]
    assert Memory(tmp_path / "memory.json").notes == []


async def test_giving_up_after_too_many_rounds_is_said_aloud():
    again = [_chunk(tool_calls=[_tool(0, "get_lights", '{"target": "kitchen"}', "a")])]
    assistant, _ = _assistant(ModelServer(*[again] * MAX_ROUNDS))
    spoken = []
    turn = await assistant.ask("are the kitchen lights on", on_text=spoken.append)
    assert turn.reply == "Sorry, I got stuck on that." and spoken == [turn.reply]
    assert assistant.history[-1] == {"role": "assistant", "content": turn.reply}


async def test_a_bug_inside_a_tool_is_not_blamed_on_the_arguments(caplog):
    async def broken(target: str) -> str:
        return None + 1  # a TypeError of the tool's own making

    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target": "kitchen"}', "a")])],
        [_chunk("Sorry.")],
    )
    assistant, _ = _assistant(client)
    assistant.tools["set_lights"].handler = broken
    turn = await assistant.ask("kitchen on")
    assert "bad arguments" not in turn.calls[0].result
    assert "tool set_lights failed" in caplog.text  # with its traceback, for the log


async def test_a_call_that_failed_is_logged_as_a_warning_and_one_that_worked_is_not(caplog):
    # The dashboard shows the turn as failed; its log's warnings showed nothing of it.
    async def cancel(name: str) -> str:
        raise ToolError(f"Two timers are called {name}: which?")

    async def other() -> str:
        return "OK"

    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "cancel", '{"name": "go sleep"}', "a"),
                            _tool(1, "other", "{}", "b")])],
        [_chunk("Which one?")],
    )
    tools = [Tool("cancel", "", {}, cancel), Tool("other", "", {}, other)]
    with caplog.at_level(logging.INFO, logger="hobo"):
        await Assistant(LLMConfig(model="m"), tools, "", client=client).ask("cancel go sleep")
    logged = {r.getMessage().split("(")[0]: r.levelno for r in caplog.records
              if r.getMessage().startswith("tool ")}
    assert logged == {"tool cancel": logging.WARNING, "tool other": logging.INFO}


async def test_wrong_argument_names_are_still_reported_as_such():
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"room": "kitchen"}', "a")])],
        [_chunk("Sorry.")],
    )
    assistant, actions = _assistant(client)
    turn = await assistant.ask("kitchen on")
    assert turn.calls[0].result.startswith("Error: bad arguments") and actions == []


@pytest.mark.parametrize("raw", ['{"minutes": Infinity}', '{"level": NaN}',
                                 '"{\\"target\\": \\"kitchen\\"}"', "null", "[1]"])
async def test_arguments_that_are_not_a_json_object_are_refused_and_not_kept(raw):
    # The turn keeps the call's arguments, and the dashboard is sent them: NaN and Infinity,
    # which Python reads, are not JSON to its page, and it shows the arguments by name.
    ran = []

    async def handler(**kwargs) -> str:
        ran.append(kwargs)
        return "OK"

    assistant = Assistant(LLMConfig(model="m"), [Tool("tool", "", {}, handler)], "",
                          client=ModelServer())
    call = await assistant._run_tool("tool", raw)
    assert not call.ok and call.arguments == {} and raw in call.result and ran == []


async def test_how_long_a_tool_took_is_kept_whether_it_worked_or_not():
    async def slow():
        await asyncio.sleep(0.02)
        return "OK"

    async def fails():
        await asyncio.sleep(0.02)
        raise ToolError("No.")

    assistant = Assistant(LLMConfig(model="m"), [Tool("slow", "", {}, slow),
                                                  Tool("fails", "", {}, fails)], "",
                          client=ModelServer())
    for name, ok in (("slow", True), ("fails", False)):
        call = await assistant._run_tool(name, "{}")
        assert call.ok is ok and 0.015 < call.took < 1
    assert (await assistant._run_tool("no_such", "{}")).took == 0


async def test_a_tool_call_after_a_final_error_is_not_carried_out():
    # For a model server that ignores `tool_choice: none`.
    ran = []

    async def play():
        ran.append("play")
        raise ToolError("Music did NOT start.", final=True)

    async def other():
        ran.append("other")
        return "OK"

    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "play", "{}", "a")])],
        [_chunk("It did not start."), _chunk(tool_calls=[_tool(0, "other", "{}", "b")])],
    )
    tools = [Tool("play", "", {}, play), Tool("other", "", {}, other)]
    turn = await Assistant(LLMConfig(model="m"), tools, "", client=client).ask("start the music")
    assert ran == ["play"] and turn.reply == "It did not start."


async def test_a_turn_that_breaks_off_keeps_what_its_tools_did_and_no_call_unanswered():
    class Broken(ModelServer):
        async def _create(self, **kwargs):
            if len(self.requests) == 1:  # the second request, carrying the tool result
                self.requests.append(kwargs)
                raise ConnectionError("model server went away")
            return await super()._create(**kwargs)

    client = Broken([_chunk(tool_calls=[_tool(0, "set_lights", '{"target": "kitchen", '
                                                             '"on": false}', "a")])],
                    [_chunk("Hello.")])
    assistant, actions = _assistant(client)
    with pytest.raises(ConnectionError):
        await assistant.ask("turn off the kitchen lights")
    assert actions  # done all the same
    # Kept, with the call answered and the turn closed with what the user was told: the
    # next request knows the lights went off, and the server takes it.
    assert [(m["role"], m.get("tool_call_id")) for m in assistant.history] == [
        ("user", None), ("assistant", None), ("tool", "a"), ("assistant", None)]
    assert assistant.history[-1]["content"] == "Something went wrong."
    await assistant.ask("hello")


async def test_a_turn_that_breaks_off_before_doing_anything_leaves_nothing():
    class Broken(ModelServer):
        async def _create(self, **kwargs):
            raise ConnectionError("model server went away")

    assistant, _ = _assistant(Broken())
    with pytest.raises(ConnectionError):
        await assistant.ask("what is the weather")
    assert assistant.history == []


async def test_a_reply_that_breaks_off_after_starting_a_tool_lets_it_finish_and_keeps_it():
    # The tool is started as soon as its arguments are complete, while the model writes on:
    # the stream breaking then must neither leave it running unknown to the conversation
    # nor tell the conversation it was not done.
    started, finish = asyncio.Event(), asyncio.Event()

    async def slow():
        started.set()
        await finish.wait()
        return "OK: done"

    class Breaking(ModelServer):
        async def _create(self, **kwargs):
            self.requests.append(kwargs)

            async def stream():
                yield _chunk(tool_calls=[_tool(0, "slow", "{}", "a")])
                yield _chunk(tool_calls=[_tool(1, "slow", "{}", "b")])  # starts the first
                await started.wait()
                finish.set()
                raise ConnectionError("connection reset")

            return stream()

    assistant = Assistant(LLMConfig(model="m"), [Tool("slow", "", {}, slow)], "",
                          client=Breaking())
    with pytest.raises(ConnectionError):
        await assistant.ask("do the slow thing")
    kept = [(m["role"], m.get("tool_call_id"), m.get("content")) for m in assistant.history]
    assert kept[1:] == [("assistant", None, None), ("tool", "a", "OK: done"),
                        ("assistant", None, "Something went wrong.")]
    # The second call, still being written when it broke off, was never started.
    assert [c["id"] for c in assistant.history[1]["tool_calls"]] == ["a"]


async def test_a_turn_that_is_cancelled_stops_its_tools_and_keeps_them_answered():
    # As when the bindle goes away, or a "stop" or a new wake word abandons the turn.
    acting, stopped = asyncio.Event(), []

    async def slow(n):
        acting.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            stopped.append(n)
            raise

    client = ModelServer([_chunk(tool_calls=[_tool(0, "slow", '{"n": 0}', "a"),
                                                _tool(1, "slow", '{"n": 1}', "b")])],
                            [_chunk("ok")])
    assistant = Assistant(LLMConfig(model="m"), [Tool("slow", "", {}, slow)], "", client=client)
    turn = asyncio.create_task(assistant.ask("do the slow things"))
    await asyncio.wait_for(acting.wait(), 2)
    assert assistant.history[-1]["role"] == "user"  # the calls go in once they are done
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    await asyncio.sleep(0)  # the one not waited on is stopped as well
    assert turn.cancelled() and sorted(stopped) == [0, 1]
    # No call is left without its result, which would make the server refuse the rest.
    assert [(m["role"], m.get("tool_call_id")) for m in assistant.history] == [
        ("user", None), ("assistant", None), ("tool", "a"), ("tool", "b"), ("assistant", None)]
    assert assistant.history[2]["content"].startswith("Error: stopped part-way")
    await assistant.ask("hello")
    assert [m["role"] for m in client.requests[-1]["messages"]] == [
        "system", "user", "assistant", "tool", "tool", "assistant", "user"]


async def test_a_tool_done_before_the_model_had_finished_writing_is_kept():
    # Cut off while the model was writing its second call: the first had been done.
    writing = asyncio.Event()

    class Client(ModelServer):
        async def _create(self, **kwargs):
            stream = await super()._create(**kwargs)

            async def then_hang():
                async for chunk in stream:
                    yield chunk
                writing.set()
                await asyncio.sleep(3600)

            return then_hang()

    client = Client([_chunk("Turning them on. "),
                     _chunk(tool_calls=[_tool(0, "set_lights", '{"target":"office","on":true}',
                                              "a")]),
                     _chunk(tool_calls=[_tool(1, "set_lights", '{"target":"kitch', "b")])])
    assistant, actions = _assistant(client)
    turn = asyncio.create_task(assistant.ask("turn on the office and kitchen lights"))
    await asyncio.wait_for(writing.wait(), 2)
    while not actions:
        await asyncio.sleep(0)
    await asyncio.sleep(0.05)  # and the tool has returned: done, not part-way
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    assert actions == [("set_state", "Office", {"on": True})]
    calls = assistant.history[1]
    assert calls["content"] == "Turning them on. " and [
        c["id"] for c in calls["tool_calls"]] == ["a"]  # the half-written one was not done
    assert [(m["role"], m.get("content")) for m in assistant.history[2:]] == [
        ("tool", "OK: Office (room) on=True"), ("assistant", "Okay.")]


async def test_a_model_server_that_does_not_answer_is_given_up_on():
    async def silent(reader, writer):  # takes the request and never answers
        await reader.read()
        writer.close()

    async with await asyncio.start_server(silent, "127.0.0.1", 0) as srv:
        url = f"http://127.0.0.1:{srv.sockets[0].getsockname()[1]}/v1"
        assistant = Assistant(LLMConfig(base_url=url, model="m", timeout_s=0.2), [], "")
        with pytest.raises(openai.APITimeoutError):
            # The library's own default would wait ten minutes, three times over.
            await asyncio.wait_for(assistant.ask("lights off"), 5)
        assert assistant.history == []


def test_the_model_server_gets_the_patience_of_a_voice_turn():
    client = new_client(LLMConfig())
    assert client.timeout.read == 30 and client.timeout.connect == 5 and client.max_retries == 1


async def test_an_answer_to_a_question_is_heard_with_what_was_asked_for():
    heard = []

    async def note(**_) -> str:
        heard.append(utterance.get())
        return "OK"

    call = [_chunk(tool_calls=[_tool(0, "note", "{}", "a")])]
    client = ModelServer(call, [_chunk("Which room?")], call, [_chunk("Done.")],
                            call, [_chunk("Done.")])
    tool = Tool("note", "", {"type": "object", "properties": {}}, note)
    assistant = Assistant(LLMConfig(model="m"), [tool], "", client=client)
    await assistant.ask("start my playlist music")
    await assistant.ask("Bedroom.")
    await assistant.ask("pause")
    assert heard == ["start my playlist music", "start my playlist music Bedroom.", "pause"]


@pytest.mark.parametrize("reply", [
    "Which room?",
    "Done. Would you like to know more about a specific aspect of Africa?",
    "What would you like to listen to?",
    "For how long? \U0001f3b8",
    "Do you want me to turn them off?",
])
def test_a_question_about_the_command_awaits_its_answer(reply):
    assert awaits_answer(reply)


@pytest.mark.parametrize("reply", [
    "Done.",
    "Is it on? It is.",
    "I'm looking through your camera. What do you want now?",
    "What do you want?",
    "Okay, the timer is set. Anything else?",
    "Is there anything else I can help you with?",
    "Would you like to adjust the lights, play some music, or check something else?",
    "How can I help you with your home's lights, music, or other smart features?",
    "What would you like me to do?",
    "So, what's next?",
    "What else can I do for you?",
])
def test_a_reply_that_asks_nothing_about_the_command_awaits_no_answer(reply):
    assert not awaits_answer(reply)


async def test_a_command_after_an_offer_of_more_is_heard_alone():
    heard = []

    async def note(**_) -> str:
        heard.append(utterance.get())
        return "OK"

    call = [_chunk(tool_calls=[_tool(0, "note", "{}", "a")])]
    client = ModelServer(call, [_chunk("Done. What do you want now?")],
                            [_chunk("Nothing. What do you want now?")],
                            call, [_chunk("Done.")])
    tool = Tool("note", "", {"type": "object", "properties": {}}, note)
    assistant = Assistant(LLMConfig(model="m"), [tool], "", client=client)
    for said in ("Turn off the bedroom light.", "Okay.", "Play music."):
        await assistant.ask(said)
    assert heard == ["Turn off the bedroom light.", "Play music."]


@pytest.mark.parametrize("offer", [
    "Let me know if you need anything else.",
    "Let me know if you'd like me to turn it off!",
    "Let me know if you\u2019d like something else or need help.",
    "Just let me know if there's anything else.",
    "If you need anything else, just let me know.",
    "Feel free to ask if you want more.",
    "Let me know if you want more. Feel free to ask.",
])
def test_an_offer_that_closes_a_reply_is_left_out(offer):
    assert without_offer(f"It is 21.5 degrees. {offer}") == "It is 21.5 degrees."
    assert without_offer(offer) == offer  # all there is: better than silence


@pytest.mark.parametrize("reply", [
    "There are two. Let me know which room.",
    "There are two. Let me know if you mean the bedroom.",
    "There are two. Let me know if you want the lamp or the spots.",
    "Done. If you want to sleep, the lights can go too.",
    "Done. Do you want me to turn them off?",
    "Let me know if you need more. The lamp is on.",
    "She wrote: let me know if you need a lift.",
    "If",
])
def test_what_is_no_closing_offer_is_said_whole(reply):
    assert without_offer(reply) == reply


@pytest.mark.parametrize("size", [1, 3, 7, 100])
@pytest.mark.parametrize("reply, said", [
    ("The lamp is on. Let me know if you need more.", "The lamp is on."),
    ("The lamp is on. Let me know which room.", None),
    ("Let me know if you need more. The lamp is on.", None),
    ("If you want, I can. If you need more, let me know.", "If you want, I can."),
    ("Let me know if you need more.", None),
])
async def test_an_offer_is_neither_said_nor_kept_however_it_comes(reply, said, size):
    pieces = [_chunk(reply[i:i + size]) for i in range(0, len(reply), size)]
    assistant, _ = _assistant(ModelServer(pieces))
    spoken = []
    turn = await assistant.ask("turn on the lamp", on_text=spoken.append)
    said = said or reply
    assert "".join(spoken).strip() == turn.reply == assistant.history[-1]["content"] == said


async def test_a_sentence_is_said_at_once_when_an_offer_may_follow():
    assistant, _ = _assistant(ModelServer([_chunk("Done."), _chunk(" Let"), _chunk(" me know")]))
    spoken = []
    await assistant.ask("turn on the lamp", on_text=spoken.append)
    assert spoken[:2] == ["Done.", " "]  # the space ends the sentence for the voice


async def test_rude_mode_is_given_the_reply_without_its_offer():
    client = ModelServer([_chunk("The lamp is on. Let me know if you need more.")],
                         [_chunk("It is on, moron.")])
    assistant, _ = _assistant(client)
    assistant.rude = True
    turn = await assistant.ask("turn on the lamp", on_text=lambda _: None)
    assert turn.kept == assistant.history[-1]["content"] == "The lamp is on."
    assert "Let me know" not in client.requests[1]["messages"][-1]["content"]


async def test_what_the_tools_are_told_of_a_turn_is_for_that_turn_alone():
    # Set by each caller apart, and left set after, one turn's reached into what its caller
    # did next: the Telegram chat's picture into its next turn, had it not put it back.
    seen = []

    async def note(**_) -> str:
        seen.append((asker.get(), shown.get(), utterance.get(), turn_number.get()))
        return "OK"

    client = ModelServer([_chunk(tool_calls=[_tool(0, "note", "{}", "a")])], [_chunk("Done.")])
    tool = Tool("note", "", {"type": "object", "properties": {}}, note)
    assistant = Assistant(LLMConfig(model="m"), [tool], "", client=client)
    turn = await assistant.ask("note it", asker="kitchen", shown=b"a picture")
    assert seen == [("kitchen", b"a picture", "note it", 1)] and turn.number == 1
    assert (asker.get(), shown.get(), utterance.get(), turn_number.get()) == ("", b"", "", 0)


async def test_a_question_turned_down_is_not_answered_by_the_next_command():
    client = ModelServer([_chunk("Which room?")],
                         [_chunk(tool_calls=[_tool(0, "sonos_control", '{"action": "pause"}',
                                                   "a")])], [_chunk("Done.")])
    assistant, _ = _assistant(client)
    heard = _hearing(assistant, "sonos_control")
    await assistant.ask("start my playlist music")
    assistant.declined("No.")
    assert [m["content"] for m in assistant.history[-2:]] == ["No.", "Okay."]
    await assistant.ask("pause")
    assert heard == ["pause"]  # not "start my playlist music pause"


async def test_emoji_are_neither_spoken_nor_kept():
    client = ModelServer(
        [_chunk("Done. "), _chunk("\U0001f3b8"), _chunk(" Enjoy \u2764\ufe0f!")])
    assistant, _ = _assistant(client)
    spoken = []
    turn = await assistant.ask("play", on_text=spoken.append)
    assert turn.reply == "Done.  Enjoy !" and "".join(spoken) == "Done.  Enjoy !"
    assert assistant.history[-1]["content"] == "Done.  Enjoy !"


async def test_an_interrupted_turn_keeps_what_was_asked_done_and_said():
    # "No, the kitchen" needs to know what it is correcting.
    saying = asyncio.Event()

    class Client(ModelServer):
        async def _create(self, **kwargs):
            stream = await super()._create(**kwargs)

            async def then_hang():
                async for chunk in stream:
                    yield chunk
                if len(self.requests) == 2:  # the reply never gets to its end
                    saying.set()
                    await asyncio.sleep(3600)

            return then_hang()

    client = Client(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target":"office","on":true}', "a")])],
        [_chunk("The office "), _chunk("lights are")],
        [_chunk("Fixed.")],
    )
    assistant, actions = _assistant(client)
    turn = asyncio.create_task(assistant.ask("turn on the office lights"))
    await asyncio.wait_for(saying.wait(), 2)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    assert actions == [("set_state", "Office", {"on": True})]
    assert [(m["role"], m.get("content")) for m in assistant.history] == [
        ("user", "turn on the office lights"), ("assistant", None),
        ("tool", "OK: Office (room) on=True"), ("assistant", "The office lights are")]
    await assistant.ask("no, the kitchen")
    assert [m["role"] for m in client.requests[-1]["messages"]] == [
        "system", "user", "assistant", "tool", "assistant", "user"]


SEEN = "A person in a red jacket is standing at the door, holding a parcel."


async def test_what_a_tool_that_speaks_found_is_the_reply_without_asking_the_model_again():
    client = ModelServer([_chunk(tool_calls=[_tool(0, "look", "{}", "a")])])
    assistant, _ = _assistant(client)
    spoken = []
    turn = await assistant.ask("is anyone at the door", on_text=spoken.append)
    assert turn.reply == SEEN and spoken == [SEEN] and turn.first_text_at is not None
    assert len(client.requests) == 1  # the model was not asked to say it in its own words
    # And knows afterwards what it told the user.
    assert [m["role"] for m in assistant.history] == ["user", "assistant", "tool", "assistant"]
    assert assistant.history[-1] == {"role": "assistant", "content": SEEN}


@pytest.mark.parametrize("said", [
    "What are you seeing?", "Hey, Hobo, what are you seeing?", "What do you see?",
    "what am I holding", "Can you see me?", "what are you looking at",
    "Me, look at the cameras, what are you saying?",  # as it was heard
])
async def test_a_plain_request_to_look_is_not_left_to_the_model(said):
    client = ModelServer()  # the model is not asked: it has nothing to answer with
    assistant, actions = _assistant(client)
    # After small talk answered with a stock line or two, the model took "what are you
    # seeing?" for more of it and said that it had no camera.
    assistant.history += [{"role": "user", "content": "what are you doing"},
                          {"role": "assistant", "content": "I'm here to help."}] * 3
    spoken, heard = [], _hearing(assistant, "look")
    turn = await assistant.ask(said, on_text=spoken.append)
    assert turn.reply == SEEN and spoken == [SEEN] and [c.name for c in turn.calls] == ["look"]
    assert turn.first_tool_at is not None and turn.first_text_at is not None
    # Asked what the person said, not a wording of the model's.
    assert actions == [("info", "look", {})] and heard == [said]
    assert utterance.get() == ""  # and only in the turn
    # In the conversation as if the model had called it: the call with its result, which
    # the model server insists on having together, and what was said.
    call, result, reply = assistant.history[-3:]
    assert call["tool_calls"][0]["function"] == {"name": "look", "arguments": "{}"}
    assert result == {"role": "tool", "tool_call_id": call["tool_calls"][0]["id"],
                      "content": SEEN}
    assert reply == {"role": "assistant", "content": SEEN}


@pytest.mark.parametrize("said", ["What is this?", "what's wrong with it", "translate it"])
async def test_a_picture_sent_with_a_question_is_looked_at_without_the_model(said):
    assistant, actions = _assistant(ModelServer())  # the model has nothing to answer with
    turn = await assistant.ask(said, on_text=lambda text: None, shown=b"\xff\xd8 a picture")
    assert turn.reply == SEEN and actions == [("info", "look", {})]


async def test_a_picture_sent_before_pointed_at_is_looked_at_without_the_model():
    # Told nothing of it, the model said it could not see pictures.
    assistant, actions = _assistant(ModelServer())
    turn = await assistant.ask("what was in the photo I sent?", on_text=lambda text: None)
    assert turn.reply == SEEN and actions == [("info", "look", {})]


@pytest.mark.parametrize("said", ["Take a picture and send it to me.",
                                  "Send me a photo from the bedroom."])
async def test_a_picture_taken_and_sent_is_done_without_the_model(said):
    # The model called look alone, which ends the turn, or send_to_phone alone, which sent
    # the picture before; and after a few looks at a picture sent from the phone it said it
    # had no camera, and said it again each time it was asked.
    assistant, actions = _assistant(ModelServer())  # the model has nothing to answer with
    assistant.history += [{"role": "user", "content": "Use the bedroom camera."},
                          {"role": "assistant", "content": "I don't have access to a camera."}]
    spoken = []
    turn = await assistant.ask(said, on_text=spoken.append)
    # The picture with what it shows, said as it is made, and then that it was sent.
    assert actions == [("info", "look", {}), ("send_to_phone", FAKE_PHONE, f"[picture] {SEEN}")]
    assert spoken == [SEEN, f" {SENT_PICTURE}"] and turn.reply == f"{SEEN} {SENT_PICTURE}"
    assert [c.name for c in turn.calls] == ["look", "send_to_phone"]
    assert turn.first_tool_at <= turn.first_text_at
    assert assistant.history[-1] == {"role": "assistant", "content": turn.reply}
    assert not _unpaired(assistant.history)


async def test_a_picture_that_cannot_be_taken_is_explained_and_nothing_sent():
    client = ModelServer([_chunk("The bedroom bindle is not connected.")])
    assistant, actions = _assistant(client)

    async def away(**_):
        raise ToolError("Could not look: the bindle is not connected.", final=True)

    assistant.tools["look"].handler = away
    turn = await assistant.ask("take a picture and send it to me", on_text=lambda text: None)
    # Given tools, the model had sent the picture before in its place.
    assert actions == [] and client.requests[-1]["tool_choice"] == "none"
    assert turn.reply == "The bedroom bindle is not connected."


async def test_a_picture_that_cannot_be_sent_is_explained_after_what_it_shows():
    client = ModelServer([_chunk(" But Telegram did not answer, so it was not sent.")])
    assistant, actions = _assistant(client)

    async def unsent(**_):
        raise ToolError("Telegram did not answer.", final=True)

    assistant.tools["send_to_phone"].handler = unsent
    spoken = []
    await assistant.ask("take a picture and send it to me", on_text=spoken.append)
    assert actions == [("info", "look", {})] and client.requests[-1]["tool_choice"] == "none"
    assert spoken == [SEEN, " But Telegram did not answer, so it was not sent."]
    assert not _unpaired(assistant.history)


async def test_in_rude_mode_a_picture_taken_and_sent_is_worded_rudely():
    client = ModelServer([_chunk("Sent it, numbnuts. A parcel at the door.")])
    assistant, actions = _assistant(client, pick=lambda options: options[0])
    assistant.rude = True
    spoken = []
    turn = await assistant.ask("take a picture and send it to me", on_text=spoken.append)
    assert [a[0] for a in actions] == ["info", "send_to_phone"]
    assert spoken == [GROANS[0] + " ", "Sent it, numbnuts. A parcel at the door."]
    assert turn.kept == f"{SEEN} {SENT_PICTURE}"
    assert assistant.history[-1] == {"role": "assistant", "content": turn.kept}


async def test_asked_again_it_looks_again():
    assistant, actions = _assistant(ModelServer())
    for _ in range(2):  # the model gave its first answer a second time, of an old picture
        await assistant.ask("what are you seeing", on_text=lambda text: None)
    assert actions == [("info", "look", {})] * 2


@pytest.mark.parametrize("said", [
    "What are you saying?", "What are you doing?", "you have a camera", "look up Ada Lovelace",
    "can you see if the kitchen lights are on", "do you see what I mean", "see you later",
    "is there anyone at the door", "look at the weather", "turn on the kitchen lights",
])
def test_what_is_not_taken_for_a_request_to_look(said):
    assert not asks_to_look(said)


async def test_a_look_asked_for_with_something_else_is_left_to_the_model():
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target":"office","on":false}', "a")]),
         _chunk(tool_calls=[_tool(1, "look", "{}", "b")])],
        [_chunk("The office is off, and someone is at the door.")],
    )
    assistant, actions = _assistant(client)
    turn = await assistant.ask("turn off the lights in the office and tell me what you see")
    assert [c.name for c in turn.calls] == ["set_lights", "look"] and len(actions) == 2


async def test_a_look_that_fails_is_explained_by_the_model_which_may_try_nothing_else():
    client = ModelServer([_chunk("I cannot see right now.")])
    assistant, _ = _assistant(client)

    async def blind(**_):
        raise ToolError("Could not look: the camera could not be opened.", final=True)

    assistant.tools["look"].handler = blind
    spoken = []
    turn = await assistant.ask("what do you see", on_text=spoken.append)
    assert spoken == ["I cannot see right now."] == [turn.reply]
    assert [(c.name, c.ok) for c in turn.calls] == [("look", False)]
    [request] = client.requests
    assert request["tool_choice"] == "none"
    assert request["messages"][-1]["content"].startswith("Error: Could not look")


async def test_without_a_camera_tool_the_question_is_the_models():
    client = ModelServer([_chunk("I have no eyes.")])
    assistant, _ = _assistant(client)
    del assistant.tools["look"]  # no vision model is set
    turn = await assistant.ask("what do you see")
    assert turn.reply == "I have no eyes." and not turn.calls


async def test_a_tool_that_speaks_does_not_when_more_was_asked_for():
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target":"office","on":false}', "a")]),
         _chunk(tool_calls=[_tool(1, "look", "{}", "b")])],
        [_chunk("The office is off, and someone is at the door.")],
    )
    assistant, _ = _assistant(client)
    spoken = []
    turn = await assistant.ask("office off and who is at the door", on_text=spoken.append)
    assert spoken == [turn.reply] == ["The office is off, and someone is at the door."]


@pytest.mark.parametrize("said, model", [
    ("what do you see", []),  # looked without the model
    ("is anyone at the door", [[_chunk(tool_calls=[_tool(0, "look", "{}", "a")])]]),
])
async def test_in_rude_mode_what_was_seen_is_worded_rudely(said, model):
    client = ModelServer(*model, [_chunk("A parcel, numbnuts. Answer your own door.")])
    assistant, actions = _assistant(client, pick=lambda options: options[0])
    assistant.rude = True
    spoken = []
    turn = await assistant.ask(said, on_text=spoken.append)
    assert actions == [("info", "look", {})]
    # The groan at once, covering the look; what was seen only as it is worded rudely.
    assert spoken == [GROANS[0] + " ", "A parcel, numbnuts. Answer your own door."]
    assert turn.reply == f"{GROANS[0]} A parcel, numbnuts. Answer your own door."
    assert turn.kept == SEEN and assistant.history[-1] == {"role": "assistant", "content": SEEN}
    asked = client.requests[-1]
    assert asked["messages"][0]["content"] == RUDE and "tools" not in asked
    assert asked["messages"][-1]["content"] == f"Asked: {said}\nReply: {SEEN}\nName: {NAMES[0]}"


async def test_in_rude_mode_a_look_that_fails_groans_once():
    client = ModelServer([_chunk("I cannot see right now.")],
                            [_chunk("I cannot see, you prick.")])
    assistant, _ = _assistant(client, pick=lambda options: options[0])
    assistant.rude = True

    async def blind(**_):
        raise ToolError("Could not look: the camera could not be opened.", final=True)

    assistant.tools["look"].handler = blind
    spoken = []
    turn = await assistant.ask("what do you see", on_text=spoken.append)
    assert spoken == [GROANS[0] + " ", "I cannot see, you prick."]
    assert turn.kept == "I cannot see right now."


async def test_a_tool_that_speaks_and_fails_is_explained_by_the_model():
    client = ModelServer([_chunk(tool_calls=[_tool(0, "look", "{}", "a")])],
                            [_chunk("I cannot see right now.")])
    assistant, _ = _assistant(client)

    async def blind(**_):
        raise ToolError("Could not look: the camera could not be opened.", final=True)

    assistant.tools["look"].handler = blind
    spoken = []
    turn = await assistant.ask("is anyone at the door", on_text=spoken.append)
    assert spoken == ["I cannot see right now."] == [turn.reply]


class Refusing(ModelServer):
    """A model server that refuses any prompt of more than `fits` messages."""

    def __init__(self, fits, *responses):
        super().__init__(*responses)
        self.fits = fits

    async def _create(self, **kwargs):
        if len(kwargs["messages"]) > self.fits:
            self.requests.append(kwargs)
            raise RuntimeError("Context size has been exceeded.")
        return await super()._create(**kwargs)


async def test_a_conversation_that_outgrew_the_context_is_started_afresh(caplog):
    client = Refusing(3, [_chunk("One.")], [_chunk("Two.")])  # the prompt, and one exchange
    assistant, _ = _assistant(client)
    await assistant.ask("first")
    turn = await assistant.ask("second")  # with the first it no longer fits
    assert turn.reply == "Two." and "starting a fresh one" in caplog.text
    assert _said(client.requests[-1]) == ["second"]
    assert [m["content"] for m in assistant.history] == ["second", "Two."]


async def test_a_command_that_does_not_fit_by_itself_fails_and_leaves_no_trace():
    assistant, _ = _assistant(Refusing(1))
    with pytest.raises(RuntimeError, match="Context size"):
        await assistant.ask("first")
    assert assistant.history == []


async def test_a_conversation_is_cut_back_before_it_fills_the_models_context(caplog):
    def answer(text, used):  # with the server's count of the tokens, as the last chunk
        return [_chunk(text), NS(choices=[], usage=NS(total_tokens=used))]

    client = ModelServer(answer("One.", 300), answer("Two.", 700), answer("Three.", 400),
                            answer("Four.", 500))
    assistant, _ = _assistant(client)
    assistant.cfg.context = 1000
    assert client.requests == [] and assistant._used == 0
    await assistant.ask("first")
    await assistant.ask("second")  # 700 of 1000 tokens: more than may be taken
    with caplog.at_level("INFO"):
        await assistant.ask("third")
    assert "700 of the model's 1000 tokens" in caplog.text
    assert _said(client.requests[2]) == ["second", "third"]  # the oldest half is gone
    assert client.requests[2]["stream_options"] == {"include_usage": True}
    await assistant.ask("fourth")  # 400: room enough, nothing more is dropped
    assert _said(client.requests[3]) == ["second", "third", "fourth"]


def _thinks(text, field="reasoning_content"):
    """A piece of the model's thoughts, which the server sends apart from the reply."""
    return NS(choices=[NS(delta=NS(content=None, tool_calls=None, **{field: text}))])


async def test_a_model_that_thinks_first_is_said_to_once_and_until_it_stops(caplog):
    client = ModelServer(
        [_thinks("\n"), _thinks("Okay, the user"), _thinks(" wants it off."), _chunk("Done.")],
        [_thinks("Hmm.", field="reasoning"), _chunk("Done.")],  # as Ollama sends them
        [_thinks("\n"), _chunk("Done.")],  # all a model told not to think writes there
    )
    thinking = Thinking()
    assistant, _ = _assistant(client, thinking=thinking)
    with caplog.at_level("INFO"):
        turn = await assistant.ask("lights off")
        assert thinking.thinks and turn.reply == "Done."  # its thoughts are not said
        await assistant.ask("lights on")
        assert thinking.thinks
        await assistant.ask("lights off")
    assert not thinking.thinks
    # Said as it starts, and not at every turn after.
    assert caplog.text.count("m thinks before it answers") == 1
    assert "m no longer thinks" in caplog.text


class Warming:
    """Answers the warm-up as the server does, all at once: with `message`."""

    def __init__(self, **message):
        self.message = {"content": "", "tool_calls": None, **message}
        self.requests = []
        self.chat = NS(completions=NS(create=self._create))

    async def _create(self, **kwargs):
        self.requests.append(kwargs)
        return NS(choices=[NS(message=NS(**self.message))], usage=NS(prompt_tokens=2600))


async def test_the_warm_up_at_the_start_sees_whether_the_model_thinks():
    client = Warming(reasoning_content="\nOkay, the user said hello.")
    thinking = Thinking()
    assistant, _ = _assistant(client, thinking=thinking)
    # The one at the wake word asks for no more than it needs.
    assert await assistant.warm_up() == 2600 and not thinking.thinks
    assert client.requests[-1]["max_tokens"] == 1
    assert await assistant.warm_up(see_thinking=True) == 2600 and thinking.thinks
    assert client.requests[-1]["max_tokens"] == THINKING_SHOWS
    client.message.update(reasoning_content="\n", content="Hello! How can I")
    await assistant.warm_up(see_thinking=True)
    assert not thinking.thinks
    # Cut off before it showed either way: as it was, until a turn tells.
    client.message.update(content="")
    thinking.thinks = True
    await assistant.warm_up(see_thinking=True)
    assert thinking.thinks


async def test_the_conversation_as_the_model_is_given_it_for_the_dashboard():
    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "set_light", '{"target": "kitchen", "on": true}', "a")])],
        [_chunk("The kitchen lights are on.")])
    assistant, _ = _assistant(client)
    assistant.room = "Kitchen"
    await assistant.ask("turn on the lights")
    shown = assistant.transcript()
    assert shown["system"] == assistant.system and "Kitchen" in shown["system"]
    user, call, result, reply = shown["messages"]
    assert user == {"role": "user", "content": "turn on the lights", "calls": []}
    assert call["role"] == "assistant" and call["content"] == "" and call["calls"] == [
        {"name": "set_light", "arguments": '{"target": "kitchen", "on": true}'}]
    assert result["role"] == "tool" and result["content"]
    assert reply == {"role": "assistant", "content": "The kitchen lights are on.", "calls": []}


async def test_it_says_how_full_the_conversation_is_for_the_dashboard():
    def answer(text, used):
        return [_chunk(text), NS(choices=[], usage=NS(total_tokens=used))]

    assistant, _ = _assistant(ModelServer(answer("One.", 300), answer("Two.", 450)))
    assistant.cfg.context = 1000
    assert assistant.status() == {"rude": False, "messages": 0, "max_messages": 40,
                                  "used": 0, "context": 1000, "full": 0.6}
    await assistant.ask("first")
    assert assistant.status()["used"] == 300 and assistant.status()["messages"] == 2
    await assistant.ask("second")
    assert assistant.status()["used"] == 450
    # While the next turn is being counted, it is still what the last one took.
    assistant._before, assistant._used = assistant._used, 0
    assert assistant.status()["used"] == 450
    assistant.rude = True
    assistant.history.clear()  # a conversation begun afresh takes nothing yet
    assert assistant.status()["used"] == 0 and assistant.status()["rude"]


@pytest.mark.parametrize("hour, wish", [(7, "morning"), (11, "morning"), (12, "afternoon"),
                                        (17, "afternoon"), (18, "evening"), (22, "evening"),
                                        (23, "night"), (4, "night"), (5, "morning")])
def test_the_part_of_the_day(hour, wish):
    assert part_of_day(datetime(2026, 12, 6, hour, 30)) == wish


def test_a_bare_greeting_is_given_the_part_of_the_day():
    seven, two = datetime(2026, 12, 6, 7, 5), datetime(2026, 12, 6, 2, 0)
    for text in ("Hello.", "hi", "Hey, Hobo.", "Hi there!", "Hello there, Hobo."):
        assert with_the_hour(text, seven) == (
            f'{text} (It is morning now: greet me with "Good morning".)')
    # "Good night" would send them off: in the small hours it is still an evening's greeting.
    assert with_the_hour("Hello.", two).endswith('greet me with "Good evening".)')
    # One that says the time of day itself, and anything more than a greeting, is left alone.
    for text in ("Good morning.", "Hello, turn off the kitchen lights.", "Hi, what time is it?",
                 "Hello hello hello.", "High five.", ""):
        assert with_the_hour(text, seven) == text


async def test_the_model_is_told_the_part_of_the_day_with_a_greeting_and_only_then():
    client = ModelServer([_chunk("Good morning.")], [_chunk("Off.")])
    assistant, _ = _assistant(client)  # at five past seven
    await assistant.ask("Hello.")
    await assistant.ask("turn off the kitchen lights")
    assert _said(client.requests[1]) == [
        'Hello. (It is morning now: greet me with "Good morning".)',
        "turn off the kitchen lights"]
    assert "morning" not in client.requests[1]["messages"][0]["content"]  # nor in the prompt


async def test_what_the_day_holds_asked_plainly_is_told_as_after_a_morning_alarm():
    # As it was asked: the model told the time, the weather and the news, and nothing of the
    # calendar. The pretend home has both.
    client = ModelServer(*[[_chunk("Done.")] for _ in range(4)])
    assistant, _ = _assistant(client)
    await assistant.ask("Run the morning summary.")
    await assistant.ask("What does my day look like tomorrow?")
    # More than that is the model's to read; and so is a question about the calendar alone.
    await assistant.ask("What's my day like, and turn off the kitchen lights")
    await assistant.ask("What's on today?")
    assert _said(client.requests[3]) == [
        f"Run the morning summary. ({the_day_asked(assistant.tools)})",
        f"What does my day look like tomorrow? ({the_day_asked(assistant.tools, 'tomorrow')})",
        "What's my day like, and turn off the kitchen lights", "What's on today?"]


def test_the_day_is_asked_for_by_what_the_home_has():
    assert the_day_asked(["calendar_events", "get_weather"]) == (
        "Tell me what is on my calendar today and what the weather will be today, in two or "
        "three short sentences, and end there: no question and no offer.")
    assert "calendar" not in the_day_asked(["get_weather"], "tomorrow")
    assert "tomorrow" in the_day_asked(["get_weather"], "tomorrow")
    # Neither: what was said is asked as it is.
    assert the_day_asked(["set_lights"]) == ""


async def test_a_command_said_again_is_asked_of_the_model_anew():
    # As it came: "delete alarm named alarm" again, for another alarm of that name, was
    # answered as the first had been, that it was deleted, and nothing was deleted.
    async def cancel(**_) -> str:
        return "OK: cancelled alarm"

    client = ModelServer(
        [_chunk(tool_calls=[_tool(0, "cancel_timer", "{}", "a")])], [_chunk("Deleted.")],
        [_chunk("Set for 21:00.")],
        [_chunk(tool_calls=[_tool(0, "cancel_timer", "{}", "b")])], [_chunk("Deleted.")],
    )
    assistant = Assistant(LLMConfig(model="m"), [Tool("cancel_timer", "", {}, cancel)], "",
                          client=client)
    await assistant.ask("Delete alarm named alarm.")
    await assistant.ask("Wake me at 21.")
    turn = await assistant.ask("delete alarm, named alarm")
    asked = client.requests[3]["messages"]
    assert _said(client.requests[3]) == ["Wake me at 21.", "delete alarm, named alarm"]
    assert [m["role"] for m in asked if m["role"] != "system"] == ["user", "assistant", "user"]
    assert [c.name for c in turn.calls] == ["cancel_timer"]


async def test_an_answer_goes_with_its_command_and_is_no_command_itself():
    client = ModelServer([_chunk("Which room?")], [_chunk("Playing in the kitchen.")],
                            [_chunk("Which room?")], [_chunk("Playing in the kitchen.")])
    assistant = Assistant(LLMConfig(model="m"), [], "", client=client)
    for said in ("Play music.", "Kitchen.", "Play music.", "Kitchen."):
        await assistant.ask(said)
    assert _said(client.requests[2]) == ["Play music."]  # the first, answer and all, left out
    assert _said(client.requests[3]) == ["Play music.", "Kitchen."]


async def test_a_command_with_another_number_is_another_command():
    client = ModelServer([_chunk("Set.")], [_chunk("Set.")])
    assistant = Assistant(LLMConfig(model="m"), [], "", client=client)
    await assistant.ask("Remind me at 7.")
    await assistant.ask("Remind me at 8.")
    assert _said(client.requests[1]) == ["Remind me at 7.", "Remind me at 8."]


async def test_two_turns_asked_at_once_are_taken_one_after_the_other():
    # A turn of a connection that has gone may still be ending when its bindle's next
    # connection asks: the history is to be each turn's whole, one after the other.
    class Thinking(ModelServer):
        async def _create(self, **kwargs):
            await asyncio.sleep(0.01)  # as a model does before its first word
            return await super()._create(**kwargs)

    assistant, _ = _assistant(Thinking([_chunk("One.")], [_chunk("Two.")]))
    first, second = await asyncio.gather(assistant.ask("first"), assistant.ask("second"))
    assert (first.reply, second.reply) == ("One.", "Two.")
    assert [m["content"] for m in assistant.history] == ["first", "One.", "second", "Two."]


async def test_each_call_made_without_the_model_has_an_id_of_its_own():
    assistant, _ = _assistant(ModelServer())
    turn = Answer()
    for _ in range(2):
        await assistant._call(turn, 0.0, "get_time", {})
    ids = [m["tool_call_id"] for m in assistant.history if m["role"] == "tool"]
    assert len(ids) == len(set(ids)) == 2


async def test_a_call_left_without_its_result_is_refused_by_the_stand_in_model_server():
    # So that the check of every request in these tests (`every_call_has_its_result`)
    # finds what it is there to find.
    assistant, _ = _assistant(ModelServer([_chunk("Hello.")]))
    assistant.history += [{"role": "user", "content": "lights off"},
                          {"role": "assistant", "content": None, "tool_calls": [
                              {"id": "a", "type": "function",
                               "function": {"name": "set_lights", "arguments": "{}"}}]}]
    with pytest.raises(Unpaired, match=r"\['a'\] have no result before message 3"):
        await assistant.ask("hello")
    assert REFUSED
    REFUSED.clear()  # refused, as it was to be


async def test_every_way_a_call_goes_into_the_conversation_keeps_it_with_its_result():
    # A call left without its result makes the model server refuse every later request.
    # One after the other in one conversation: the calls made here and not by the model
    # (rude mode left, a plain look, a plain send), one that failed, one a model server that
    # broke off had asked for, a turn cut off while its tools ran, and a warm-up while
    # they did. The stand-in refuses any request that leaves a call unpaired.
    acting = asyncio.Event()

    async def slow():
        acting.set()
        await asyncio.sleep(3600)

    async def broken():
        raise ToolError("The music did NOT start.", final=True)

    client = ModelServer(
        [_chunk("Sent.")],  # what came of the send
        [_chunk(tool_calls=[_tool(0, "play", "{}", "p")])],
        [_chunk("It did not start.")],
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target": "office", "on": true}', "o"),
                            _tool(1, "set_lights", '{"target": "kitch', "k")]),
         ConnectionError("connection reset")],
        [_chunk(tool_calls=[_tool(0, "slow", "{}", "s")])],
        [_chunk("You are welcome.")],
    )
    assistant, actions = _assistant(client)
    assistant.tools |= {"slow": Tool("slow", "", {}, slow), "play": Tool("play", "", {}, broken)}
    assistant.rude = True
    await assistant.ask("normal mode", on_text=lambda text: None)
    await assistant.ask("what do you see", on_text=lambda text: None)
    await assistant.ask("send that to my phone")
    turn = await assistant.ask("play some jazz")
    assert [(c.name, c.ok) for c in turn.calls] == [("play", False)]
    with pytest.raises(ConnectionError):
        await assistant.ask("turn on the office and the kitchen lights")
    assert ("set_state", "Office", {"on": True}) in actions
    cutting = asyncio.create_task(assistant.ask("do the slow thing"))
    await asyncio.wait_for(acting.wait(), 2)
    await assistant.warm_up()
    cutting.cancel()
    await asyncio.gather(cutting, return_exceptions=True)
    await assistant.ask("thanks")
    calls = [c["function"]["name"] for m in client.requests[-1]["messages"]
             for c in m.get("tool_calls") or []]
    assert calls == ["set_mode", "look", "send_to_phone", "play", "set_lights", "slow"]
    assert not _unpaired(client.requests[-1]["messages"])
