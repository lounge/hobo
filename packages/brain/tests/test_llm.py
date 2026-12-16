"""The tool loop, driven by a scripted stand-in for the model server."""

from datetime import datetime
from types import SimpleNamespace as NS

from brain.config import ConversationConfig, LLMConfig
from brain.devices import fake_home
from brain.llm import MAX_ROUNDS, RUDE, Assistant
from brain.memory import Memory


def _chunk(content=None, tool_calls=None):
    return NS(choices=[NS(delta=NS(content=content, tool_calls=tool_calls))])


def _tool(index, name=None, arguments=None, id=None):
    return NS(index=index, id=id, function=NS(name=name, arguments=arguments))


class ScriptedClient:
    """Replays one list of chunks per request and records the requests."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []
        self.chat = NS(completions=NS(create=self._create))

    async def _create(self, **kwargs):
        self.requests.append(kwargs)
        chunks = self.responses.pop(0)

        async def stream():
            for c in chunks:
                yield c

        return stream()


def _assistant(client, **kwargs):
    home, actions = fake_home()
    assistant = Assistant(LLMConfig(model="m"), home.tools, home.description, client=client,
                          now=lambda: datetime(2026, 12, 6, 7, 5), **kwargs)
    return assistant, actions


def _said(request):
    return [m["content"] for m in request["messages"] if m["role"] == "user"]


async def test_tool_call_split_across_chunks_then_reply():
    client = ScriptedClient(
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
    # The second request carries the tool result back to the model.
    assert client.requests[1]["messages"][-1] == {
        "role": "tool", "tool_call_id": "a", "content": "OK: Kitchen (room) on=False"}


async def test_two_tool_calls_in_one_response():
    client = ScriptedClient(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target":"office","on":false}', "a")]),
         _chunk(tool_calls=[_tool(1, "sonos_control", '{"action":"pause"}', "b")])],
        [_chunk("Done.")],
    )
    assistant, actions = _assistant(client)
    turn = await assistant.ask("office off and pause")
    assert actions == [("set_state", "Office", {"on": False}), ("pause", "Kitchen")]
    assert [c.ok for c in turn.calls] == [True, True]


async def test_errors_are_reported_to_the_model_not_raised():
    client = ScriptedClient(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target":"garage","on":true}', "a"),
                            _tool(1, "nope", "{}", "b"),
                            _tool(2, "set_lights", "{not json", "c")])],
        [_chunk("There is no garage.")],
    )
    assistant, actions = _assistant(client)
    turn = await assistant.ask("garage on")
    assert actions == []
    assert [c.ok for c in turn.calls] == [False, False, False]
    assert "Known names" in turn.calls[0].result


async def test_no_tools_are_offered_after_a_final_error():
    from brain.tools.base import Tool, ToolError

    async def play():
        raise ToolError("Music did NOT start.", final=True)

    client = ScriptedClient([_chunk(tool_calls=[_tool(0, "play", "{}", "a")])],
                            [_chunk("It did not start.")])
    assistant = Assistant(LLMConfig(model="m"), [Tool("play", "", {}, play)], "", client=client)
    turn = await assistant.ask("start the music")
    assert [r["tool_choice"] for r in client.requests] == ["auto", "none"]
    assert turn.reply == "It did not start." and turn.calls[0].final


async def test_the_model_can_ask_for_the_time():
    client = ScriptedClient([_chunk(tool_calls=[_tool(0, "get_time", "{}", "a")])],
                            [_chunk("Five past seven.")])
    assistant, _ = _assistant(client)
    turn = await assistant.ask("what time is it")
    assert turn.calls[0].result == "Sunday 6 December 2026, 07:05"


async def test_a_long_conversation_loses_its_oldest_half_at_a_user_message():
    client = ScriptedClient(*[[_chunk("ok")] for _ in range(6)])
    assistant, _ = _assistant(client, conversation=ConversationConfig(max_messages=8))
    for i in range(6):
        await assistant.ask(f"q{i}")
    # Everything is kept up to the limit of 8 messages, then cut back to 4.
    assert _said(client.requests[3]) == ["q0", "q1", "q2", "q3"]
    assert _said(client.requests[4]) == ["q2", "q3", "q4"]
    assert _said(client.requests[5]) == ["q2", "q3", "q4", "q5"]
    assert client.requests[4]["messages"][1]["role"] == "user"


async def test_a_conversation_starts_fresh_after_a_quiet_while():
    client = ScriptedClient(*[[_chunk("ok")] for _ in range(3)])
    assistant, _ = _assistant(client, conversation=ConversationConfig(quiet_reset_s=180))
    await assistant.ask("q0")
    assistant._last_turn -= 60
    await assistant.ask("q1")
    assistant._last_turn -= 200
    await assistant.ask("q2")
    assert _said(client.requests[1]) == ["q0", "q1"] and _said(client.requests[2]) == ["q2"]


async def test_rude_mode_is_switched_on_and_off_by_the_model():
    client = ScriptedClient(
        [_chunk(tool_calls=[_tool(0, "set_mode", '{"mode": "rude"}', "a")])],
        [_chunk("Fine, genius.")],
        [_chunk(tool_calls=[_tool(0, "set_mode", '{"mode": "normal"}', "b")])],
        [_chunk("Back to normal.")],
        [_chunk("Hello.")],
    )
    assistant, actions = _assistant(client)
    await assistant.ask("activate rude mode")
    await assistant.ask("normal mode")
    await assistant.ask("hello")
    system = [r["messages"][0]["content"] for r in client.requests]
    # In force from the confirmation of the very turn that switched it.
    assert [RUDE in s for s in system] == [False, True, True, False, False] and actions == []
    # And once it is off, the roasting is not left in the conversation as an example.
    assert _said(client.requests[3]) == ["activate rude mode", "normal mode"]
    assert _said(client.requests[4]) == ["hello"]


async def test_a_note_is_remembered_across_restarts_until_it_is_forgotten(tmp_path):
    client = ScriptedClient(
        [_chunk(tool_calls=[_tool(0, "remember",
                                  '{"note": "The spare key is in the blue bowl."}', "a")])],
        [_chunk("I will remember that.")],
    )
    assistant, _ = _assistant(client, memory=Memory(tmp_path / "memory.json"))
    await assistant.ask("remember that the spare key is in the blue bowl")

    client = ScriptedClient(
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
    assistant, _ = _assistant(ScriptedClient(*[again] * MAX_ROUNDS))
    spoken = []
    turn = await assistant.ask("are the kitchen lights on", on_text=spoken.append)
    assert turn.reply == "Sorry, I got stuck on that." and spoken == [turn.reply]
    assert assistant.history[-1] == {"role": "assistant", "content": turn.reply}


async def test_a_bug_inside_a_tool_is_not_blamed_on_the_arguments(caplog):
    async def broken(target: str) -> str:
        return None + 1  # a TypeError of the tool's own making

    client = ScriptedClient(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"target": "kitchen"}', "a")])],
        [_chunk("Sorry.")],
    )
    assistant, _ = _assistant(client)
    assistant.tools["set_lights"].handler = broken
    turn = await assistant.ask("kitchen on")
    assert "bad arguments" not in turn.calls[0].result
    assert "tool set_lights failed" in caplog.text  # with its traceback, for the log


async def test_wrong_argument_names_are_still_reported_as_such():
    client = ScriptedClient(
        [_chunk(tool_calls=[_tool(0, "set_lights", '{"room": "kitchen"}', "a")])],
        [_chunk("Sorry.")],
    )
    assistant, actions = _assistant(client)
    turn = await assistant.ask("kitchen on")
    assert turn.calls[0].result.startswith("Error: bad arguments") and actions == []


async def test_a_tool_call_after_a_final_error_is_not_carried_out():
    # For a model server that ignores `tool_choice: none`.
    from brain.tools.base import Tool, ToolError

    ran = []

    async def play():
        ran.append("play")
        raise ToolError("Music did NOT start.", final=True)

    async def other():
        ran.append("other")
        return "OK"

    client = ScriptedClient(
        [_chunk(tool_calls=[_tool(0, "play", "{}", "a")])],
        [_chunk("It did not start."), _chunk(tool_calls=[_tool(0, "other", "{}", "b")])],
    )
    tools = [Tool("play", "", {}, play), Tool("other", "", {}, other)]
    turn = await Assistant(LLMConfig(model="m"), tools, "", client=client).ask("start the music")
    assert ran == ["play"] and turn.reply == "It did not start."


async def test_a_turn_that_breaks_off_leaves_no_half_finished_history():
    class Broken(ScriptedClient):
        async def _create(self, **kwargs):
            if self.requests:  # the second request, carrying the tool result
                raise ConnectionError("model server went away")
            return await super()._create(**kwargs)

    client = Broken([_chunk(tool_calls=[_tool(0, "get_lights", '{"target": "kitchen"}', "a")])])
    assistant, _ = _assistant(client)
    try:
        await assistant.ask("are the kitchen lights on")
    except ConnectionError:
        pass
    assert assistant.history == []  # no tool call without its result for the next turn
