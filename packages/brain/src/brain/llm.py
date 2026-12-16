"""The LLM turn: text in, tool calls executed, reply text streamed out.

Talks to any OpenAI-compatible server (LM Studio, Ollama, llama.cpp), so the
model and runtime are a config choice.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .config import LLMConfig
from .tools.base import Tool, ToolError, utterance

log = logging.getLogger(__name__)

SYSTEM = """You are a voice assistant for a home. Your replies are spoken aloud.
- To do something in the home, call a tool. Never claim an action you did not call a tool for.
- Call several tools at once when the request has several parts.
- Use the exact names listed below.
- If a tool reports an error, tell the user what went wrong and stop. Never try a different
  action they did not ask for, such as starting other music.
- After acting, confirm in one short sentence. No lists, no markdown, no emoji.
- For music, leave the room out unless the user names one; it then applies to whatever is playing.
- A request about volume or "it" being louder or quieter is about the music.
- If the request is unclear, ask one short question.

{devices}"""

MAX_ROUNDS = 4
MAX_HISTORY_TURNS = 4


@dataclass
class ToolCall:
    name: str
    arguments: dict
    result: str
    ok: bool
    final: bool = False  # failed with nothing else worth trying


@dataclass
class Turn:
    reply: str = ""
    calls: list[ToolCall] = field(default_factory=list)
    # Seconds from the start of the turn.
    first_tool_at: float | None = None
    first_text_at: float | None = None
    total: float = 0.0

    def timing(self) -> str:
        f = lambda v: "-" if v is None else f"{v * 1000:.0f}ms"
        return (f"first_tool={f(self.first_tool_at)} first_text={f(self.first_text_at)} "
                f"total={f(self.total)}")


class Assistant:
    def __init__(self, cfg: LLMConfig, tools: list[Tool], devices: str, client=None) -> None:
        if client is None:
            from openai import AsyncOpenAI

            client = AsyncOpenAI(base_url=cfg.base_url, api_key=cfg.api_key)
        self.cfg = cfg
        self.client = client
        self.tools = {t.name: t for t in tools}
        self.system = SYSTEM.format(devices=devices)
        self.history: list[dict] = []

    async def _run_tool(self, name: str, raw_args: str) -> ToolCall:
        try:
            args = json.loads(raw_args or "{}")
        except json.JSONDecodeError:
            return ToolCall(name, {}, f"Error: arguments were not valid JSON: {raw_args}", False)
        tool = self.tools.get(name)
        if not tool:
            return ToolCall(name, args, f"Error: no tool called {name}", False)
        try:
            # Only the call itself: a TypeError from inside the tool is a bug, not
            # the model's wrong or missing argument names.
            running = tool.handler(**args)
        except TypeError as e:
            return ToolCall(name, args, f"Error: bad arguments: {e}", False)
        try:
            started = time.perf_counter()
            result = await running
            log.debug("tool %s took %.0fms", name, (time.perf_counter() - started) * 1000)
            return ToolCall(name, args, result, True)
        except ToolError as e:
            return ToolCall(name, args, f"Error: {e}", False, e.final)
        except Exception as e:
            log.exception("tool %s failed", name)
            return ToolCall(name, args, f"Error: {e}", False)

    def _request(self, allow_tools: bool = True) -> dict:
        return {
            "tool_choice": "auto" if allow_tools else "none",
            "model": self.cfg.model,
            "messages": [{"role": "system", "content": self.system}, *self.history],
            "tools": [t.schema() for t in self.tools.values()],
            "temperature": self.cfg.temperature,
            "extra_body": self.cfg.extra_body or None,
        }

    async def warm_up(self) -> None:
        """Load the model and cache the prompt, so the first real command is fast.

        Sends the same system prompt and tools as a real turn but stops after
        one token, so nothing is acted on.
        """
        request = self._request()
        request["messages"] = [*request["messages"], {"role": "user", "content": "hello"}]
        await self.client.chat.completions.create(**request, max_tokens=1)

    async def ask(self, text: str, on_text: Callable[[str], None] | None = None) -> Turn:
        """Handle one user request. `on_text` receives reply text as it is generated."""
        start = time.perf_counter()
        turn = Turn()
        utterance.set(text)
        # Keep the last few exchanges, cutting only at a user message so a tool
        # result is never separated from the call it answers.
        users = [i for i, m in enumerate(self.history) if m["role"] == "user"]
        if len(users) >= MAX_HISTORY_TURNS:
            del self.history[: users[-(MAX_HISTORY_TURNS - 1)]]
        before = len(self.history)
        self.history.append({"role": "user", "content": text})
        try:
            return await self._answer(turn, start, on_text)
        except BaseException:
            # Failed or cancelled part-way: a tool call left without its result
            # would make the model server refuse every later request.
            del self.history[before:]
            raise

    async def _answer(
        self, turn: Turn, start: float, on_text: Callable[[str], None] | None
    ) -> Turn:
        allow_tools = True
        for _ in range(MAX_ROUNDS):
            stream = await self.client.chat.completions.create(
                **self._request(allow_tools), stream=True
            )
            content = ""
            pending: dict[int, dict] = {}  # tool calls being streamed, by index
            running: dict[int, asyncio.Task] = {}

            def launch(index: int, pending=pending, running=running) -> None:
                # Start the tool the moment its arguments are complete, so the
                # lights change before the model has finished talking.
                call = pending[index]
                if turn.first_tool_at is None:
                    turn.first_tool_at = time.perf_counter() - start
                running[index] = asyncio.create_task(
                    self._run_tool(call["name"], call["arguments"])
                )

            async for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    if turn.first_text_at is None and (content + delta.content).strip():
                        turn.first_text_at = time.perf_counter() - start
                    content += delta.content
                    if on_text:
                        on_text(delta.content)
                # After a final error only an explanation may follow, even from a
                # model server that ignores `tool_choice: none`.
                for tc in (delta.tool_calls or []) if allow_tools else []:
                    if tc.index not in pending:
                        for earlier in pending:
                            if earlier not in running:
                                launch(earlier)
                        pending[tc.index] = {"id": tc.id or f"call_{tc.index}", "name": "",
                                             "arguments": ""}
                    call = pending[tc.index]
                    if tc.id:
                        call["id"] = tc.id
                    if tc.function and tc.function.name:
                        call["name"] += tc.function.name
                    if tc.function and tc.function.arguments:
                        call["arguments"] += tc.function.arguments
            for index in pending:
                if index not in running:
                    launch(index)

            if not pending:
                turn.reply = content.strip()
                self.history.append({"role": "assistant", "content": content})
                break

            self.history.append({
                "role": "assistant",
                "content": content or None,
                "tool_calls": [
                    {"id": c["id"], "type": "function",
                     "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                    for c in pending.values()
                ],
            })
            for index, call in pending.items():
                result = await running[index]
                turn.calls.append(result)
                if result.final:
                    allow_tools = False  # only an explanation may follow
                log.info("tool %s(%s) -> %s", result.name, result.arguments, result.result)
                self.history.append(
                    {"role": "tool", "tool_call_id": call["id"], "content": result.result}
                )
        else:
            turn.reply = "Sorry, I got stuck on that."
            if on_text:  # said aloud too; otherwise the turn ends in silence
                on_text(turn.reply)
            self.history.append({"role": "assistant", "content": turn.reply})

        turn.total = time.perf_counter() - start
        return turn
