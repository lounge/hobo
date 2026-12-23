"""Stand-ins the tests of Hobo share, as `bindle_rig.py` is for the bindle's: the model
server, the chunks it streams, an `Engine` with nothing in it, and waiting for something
to come about. Each test file had its own, and the model server of one did not refuse what
a real one refuses."""

import asyncio
from types import SimpleNamespace as NS

from hobo.config import Config
from hobo.pipeline import Engine

# What the stand-in model servers refused for a call without its result, in this test: a
# test that swallows the refusal (a turn cut off) is found by its fixture all the same
# (`test_llm.every_call_has_its_result`).
REFUSED: list[str] = []


def chunk(content=None, tool_calls=None):
    """A piece of a streamed reply: some of its text, or of its tool calls."""
    return NS(choices=[NS(delta=NS(content=content, tool_calls=tool_calls))])


def tool_call(index, name=None, arguments=None, id=None):
    """A tool call, or a piece of one, in a streamed reply."""
    return NS(index=index, id=id, function=NS(name=name, arguments=arguments))


class Unpaired(Exception):
    """A model server's refusal of a conversation in which a tool call is not followed by
    its result, or a result follows no call of its: it refuses every later request too."""


def unpaired(messages) -> list[str]:
    """What a model server refuses in `messages`: each tool call is to be followed, before
    anything else, by its one result, and each result is to answer a call just before it."""
    wrong, waiting = [], set()
    for i, message in enumerate(messages):
        if message["role"] == "tool":
            if message.get("tool_call_id") not in waiting:
                wrong.append(f"the result in message {i} answers no call before it")
            waiting.discard(message.get("tool_call_id"))
            continue
        if waiting:
            wrong.append(f"{sorted(waiting)} have no result before message {i}")
        ids = [c["id"] for c in message.get("tool_calls") or []]
        if len(set(ids)) < len(ids):
            wrong.append(f"message {i} makes two calls of one id")
        waiting = set(ids)
    if waiting:
        wrong.append(f"{sorted(waiting)} have no result at the end")
    return wrong


class ModelServer:
    """Stands in for the model server, as the OpenAI client reaches it: each request that
    streams is answered with the next of `responses`, a list of chunks, or never, for None.
    An exception among the chunks is raised there, as the server breaking off. A request
    with a tool call left without its result is refused (`Unpaired`), as a real one
    refuses it. One that does not stream (the warm-up) gets nothing. `requests` are those
    answered."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []
        self.chat = NS(completions=NS(create=self.create))

    async def create(self, **request):
        if wrong := unpaired(request["messages"]):
            REFUSED.extend(wrong)
            raise Unpaired("; ".join(wrong))
        return await self._create(**request)

    async def _create(self, **request):
        """The answer to a request the server takes: for a test's own server to change."""
        if not request.get("stream"):
            return NS(choices=[])
        self.requests.append(request)
        chunks = self.responses.pop(0)

        async def stream():
            if chunks is None:
                await asyncio.Event().wait()
            for c in chunks:
                if isinstance(c, Exception):
                    raise c
                yield c

        return stream()


def engine(**parts) -> Engine:
    """An Engine with nothing in it but `parts`: no models, no assistant that answers."""
    return Engine(**{"cfg": Config(), "stt": NS(), "tts": NS(), "new_endpointer": lambda: None,
                     "new_assistant": lambda: NS(), **parts})


async def until(check, seconds=2.0) -> None:
    """Wait for `check()` to be true, `seconds` at most."""
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.002)
