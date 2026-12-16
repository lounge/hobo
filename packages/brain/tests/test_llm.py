"""The tool loop, driven by a scripted stand-in for the model server."""

from types import SimpleNamespace as NS

from brain.config import LLMConfig
from brain.devices import fake_home
from brain.llm import MAX_ROUNDS, Assistant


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


def _assistant(client):
    home, actions = fake_home()
    return Assistant(LLMConfig(model="m"), home.tools, home.description, client=client), actions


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


async def test_history_is_trimmed_at_a_user_message():
    client = ScriptedClient(*[[_chunk("ok")] for _ in range(8)])
    assistant, _ = _assistant(client)
    for i in range(8):
        await assistant.ask(f"q{i}")
    sent = client.requests[-1]["messages"]
    assert sent[0]["role"] == "system" and sent[1]["role"] == "user"
    assert [m["content"] for m in sent if m["role"] == "user"] == ["q4", "q5", "q6", "q7"]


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
