"""The LLM turn: text in, tool calls executed, reply text streamed out.

Talks to any OpenAI-compatible server (LM Studio, Ollama, llama.cpp), so the
model and runtime are a config choice.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from .config import ConversationConfig, LLMConfig
from .memory import Memory
from .tools.base import Tool, ToolError, say, utterance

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

RUDE = """Rude mode is on. Do what is asked and call the tools as usual, but be rude about it:
after the one-sentence confirmation or answer, add one short sarcastic insult aimed at the user.
Words only, no emoji, and never end on a question.
Example: "Kitchen lights are off. Even you could have reached that switch.\""""

MODES = ("normal", "rude")
# A greeting and nothing else, which says nothing of the time of day: "Hello.", "Hi there,
# Hobo." Not "good morning", which says it, nor "hello, turn on the lights".
GREETING = re.compile(r"(hello|hi|hey|hiya|howdy|greetings)( there)?( hobo)?", re.IGNORECASE)


def part_of_day(now: datetime) -> str:
    if 5 <= now.hour < 12:
        return "morning"
    if 12 <= now.hour < 18:
        return "afternoon"
    return "evening" if 18 <= now.hour < 23 else "night"


def with_the_hour(text: str, now: datetime) -> str:
    """What the user said, as the model is given it. A bare greeting gets the part of the
    day added, so that "hello" at seven is answered "good morning".

    Here and not in the prompt: there the clock would be read with every command and
    change how the model takes some of them, and to ask for the time with a tool first
    made the greeting half a second slower."""
    words = re.sub(r"[^\w\s]", " ", text).split()
    if not GREETING.fullmatch(" ".join(words)):
        return text
    part = part_of_day(now)
    wish = "Good evening" if part == "night" else f"Good {part}"
    return f"{text} (It is {part} now: greet me with \"{wish}\".)"
# A reply whose last sentence is a question, whatever quote or emoji trails it.
ASKS = re.compile(r"\?[^\w.!?]*$")


def speakable(text: str) -> str:
    """Without emoji and other symbols: the voice cannot say them, and one left in the
    conversation invites the model to add more."""
    return "".join(c for c in text
                   if unicodedata.category(c) not in ("So", "Sk", "Cs", "Co")
                   and c not in "\ufe0f\u200d")
MAX_ROUNDS = 4


def new_client(cfg: LLMConfig):
    """A client for the model server, with waits that suit a voice turn."""
    from openai import AsyncOpenAI, Timeout

    # The library's own default waits ten minutes, three times over. A server that is
    # down refuses at once, so only a short wait to connect; the read limit counts the
    # wait for each streamed piece, not for the whole reply. One retry covers a
    # connection the server closed while it sat idle.
    return AsyncOpenAI(base_url=cfg.base_url, api_key=cfg.api_key,
                       timeout=Timeout(cfg.timeout_s, connect=min(5.0, cfg.timeout_s)),
                       max_retries=1)


# The share of the model's context a conversation may take before its oldest half is
# dropped. Well short of all of it: the next command and its answer must fit too, and
# LM Studio shares the context among the requests it runs at once.
FULL = 0.6


def _too_long(error: Exception) -> bool:
    """True for a model server's refusal of a prompt longer than its context: "Context
    size has been exceeded" from LM Studio, "maximum context length" from others."""
    return bool(re.search(r"context (size|length|window)", str(error), re.IGNORECASE))


@dataclass
class ToolCall:
    name: str
    arguments: dict
    result: str
    ok: bool
    final: bool = False  # failed with nothing else worth trying
    spoken: bool = False  # the result was said as it is: it is the reply


@dataclass
class Turn:
    reply: str = ""
    partial: str = ""  # the reply as far as it has been written, if the turn is cut short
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
    def __init__(self, cfg: LLMConfig, tools: list[Tool], devices: str, client=None, *,
                 conversation: ConversationConfig | None = None, memory: Memory | None = None,
                 now: Callable[[], datetime] = datetime.now) -> None:
        if client is None:
            client = new_client(cfg)
        self.cfg = cfg
        self.client = client
        self.conversation = conversation or ConversationConfig()
        self.memory = memory or Memory()
        self.now = now
        self.rude = False
        self._start_over = False
        self._used = 0  # tokens the last request took, prompt and answer, by the server's count
        own = [self._time_tool(), self._mode_tool(), *self.memory.tools()]
        self.tools = {t.name: t for t in [*tools, *own]}
        self._base = SYSTEM.format(devices=devices)
        self.history: list[dict] = []
        self._last_turn = time.monotonic()
        self._said = ""  # what the user has said in the exchange so far, for the tools

    @property
    def system(self) -> str:
        # What rarely changes comes first, so the model server's cache of the
        # prompt survives a new note or a change of mode for as long as it can.
        parts = [self._base, self.memory.describe(), RUDE if self.rude else ""]
        return "\n\n".join(p for p in parts if p)

    def _time_tool(self) -> Tool:
        # A tool, not a line in the prompt: a clock the model sees with every
        # command changes how it reads some of them, and differently each minute.
        async def get_time() -> str:
            now = self.now()
            return f"{now:%A} {now.day} {now:%B %Y}, {now:%H:%M}"

        return Tool("get_time", "The current time, date and weekday.",
                    {"type": "object", "properties": {}}, get_time)

    def _mode_tool(self) -> Tool:
        async def set_mode(mode: str) -> str:
            if mode not in MODES:
                raise ToolError(f"Unknown mode '{mode}'. Use one of: {', '.join(MODES)}")
            if self.rude and mode == "normal":
                # The roasting still in the conversation would keep the tone alive.
                self._start_over = True
            self.rude = mode == "rude"
            return f"OK: {mode} mode"

        return Tool(
            "set_mode",
            "Change how you talk: 'rude' when the user asks for rude mode or to be roasted, "
            "'normal' to go back to being polite.",
            {
                "type": "object",
                "properties": {"mode": {"type": "string", "enum": list(MODES)}},
                "required": ["mode"],
            },
            set_mode,
        )

    def _forget_old(self) -> None:
        """Drop the conversation if it has gone quiet, or its oldest part if it is long."""
        quiet = time.monotonic() - self._last_turn
        if self.history and quiet > self.conversation.quiet_reset_s:
            log.info("starting a fresh conversation after %.0f s of quiet", quiet)
            self.history.clear()
        if self._start_over:
            self._start_over = False
            self.history.clear()
        limit = self.conversation.max_messages
        # By the model's own count of the last request: a few long answers (a look-up,
        # the news) fill the context well before there are many messages.
        full = self.cfg.context and self._used > FULL * self.cfg.context
        if full:
            log.info("the conversation takes %d of the model's %d tokens; dropping its "
                     "oldest half", self._used, self.cfg.context)
        elif len(self.history) < limit:
            return
        # Cut back to half, not to just under the limit: after a cut the model
        # server has to read the whole conversation again, so cut seldom. And
        # cut only at a user message, so a tool result keeps the call it answers.
        size = min(limit, len(self.history)) // 2
        starts = [i for i, m in enumerate(self.history) if m["role"] == "user"]
        keep = next((i for i in starts if len(self.history) - i <= size), len(self.history))
        del self.history[:keep]

    async def _run_tool(self, name: str, raw_args: str,
                        speak: Callable[[str], None] | None = None) -> ToolCall:
        """`speak` is given when the tool is the one thing asked for: if it is a tool
        that speaks, what it passes there is said, and its result is the reply."""
        try:
            args = json.loads(raw_args or "{}")
        except json.JSONDecodeError:
            return ToolCall(name, {}, f"Error: arguments were not valid JSON: {raw_args}", False)
        tool = self.tools.get(name)
        if not tool:
            return ToolCall(name, args, f"Error: no tool called {name}", False)
        speaks = bool(tool.speaks and speak)
        if speaks:
            said: list[str] = []

            def aloud(text: str) -> None:
                if text := speakable(text):
                    said.append(text)
                    speak(text)

            say.set(aloud)  # in this call's own task, so for this tool alone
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
            if speaks and not said:  # a tool that did not say it piece by piece
                aloud(result)
            return ToolCall(name, args, result, True, spoken=speaks)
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

    async def warm_up(self) -> int | None:
        """Load the model and cache the prompt, so the first real command is fast.

        Sends the same system prompt and tools as a real turn but stops after
        one token, so nothing is acted on. Returns how many tokens the prompt and
        the tools take, if the server says.
        """
        request = self._request()
        request["messages"] = [*request["messages"], {"role": "user", "content": "hello"}]
        answer = await self.client.chat.completions.create(**request, max_tokens=1)
        return getattr(getattr(answer, "usage", None), "prompt_tokens", None)

    async def ask(self, text: str, on_text: Callable[[str], None] | None = None) -> Turn:
        """Handle one user request. `on_text` receives reply text as it is generated."""
        start = time.perf_counter()
        turn = Turn()
        self._forget_old()
        # An answer to a question belongs with what was asked for: "Bedroom." alone
        # no longer says that a playlist was meant.
        last = self.history[-1] if self.history else {}
        answering = last.get("role") == "assistant" and ASKS.search(last.get("content") or "")
        self._said = f"{self._said} {text}" if answering else text
        utterance.set(self._said)
        before = len(self.history)
        self._used = 0
        heard = with_the_hour(text, self.now())
        self.history.append({"role": "user", "content": heard})
        try:
            try:
                return await self._answer(turn, start, on_text)
            except Exception as e:
                # The conversation has outgrown the model's context. Every later
                # command would fail the same way, so it is started afresh and this
                # one asked again: unless something of it was done or said already.
                if not (before and _too_long(e) and not turn.calls and not turn.partial):
                    raise
                log.warning("the conversation no longer fits the model's context (%s); "
                            "starting a fresh one", e)
                self.history[:] = [{"role": "user", "content": heard}]
                before = 0
                return await self._answer(turn, start, on_text)
        except asyncio.CancelledError:
            self._cut_short(before, turn.partial)
            raise
        except BaseException:
            # Failed part-way: a tool call left without its result would make the
            # model server refuse every later request.
            del self.history[before:]
            raise
        finally:
            self._last_turn = time.monotonic()

    def _cut_short(self, before: int, partial: str) -> None:
        """Tidy the conversation after a turn that was interrupted.

        What was asked stays, with what had been done and said about it, so that the
        "no, the kitchen" which interrupted has something to refer to. A turn cut off
        before it did or said anything is dropped."""
        # A tool call left without its result would make the model server refuse
        # every later request: drop the round that was still waiting for one.
        for i in range(len(self.history) - 1, before, -1):
            message = self.history[i]
            if message["role"] == "tool":
                continue
            calls = message.get("tool_calls") or []
            if len(self.history) - 1 - i < len(calls):
                del self.history[i:]
            break
        if partial.strip():
            self.history.append({"role": "assistant", "content": partial.strip()})
        elif len(self.history) == before + 1:
            del self.history[before:]  # only the request itself is left
        else:
            # Tools ran but nothing was said yet. Closed with a reply all the same:
            # some models refuse a conversation where the roles do not take turns.
            self.history.append({"role": "assistant", "content": "Okay."})

    async def _answer(
        self, turn: Turn, start: float, on_text: Callable[[str], None] | None
    ) -> Turn:
        allow_tools = True
        for _ in range(MAX_ROUNDS):
            stream = await self.client.chat.completions.create(
                **self._request(allow_tools), stream=True,
                stream_options={"include_usage": True},  # for `_forget_old`
            )
            content = turn.partial = ""
            pending: dict[int, dict] = {}  # tool calls being streamed, by index
            running: dict[int, asyncio.Task] = {}

            def launch(index: int, pending=pending, running=running, alone=False) -> None:
                # Start the tool the moment its arguments are complete, so the
                # lights change before the model has finished talking.
                call = pending[index]
                if turn.first_tool_at is None:
                    turn.first_tool_at = time.perf_counter() - start
                running[index] = asyncio.create_task(
                    self._run_tool(call["name"], call["arguments"], on_text if alone else None)
                )

            async for chunk in stream:
                if usage := getattr(chunk, "usage", None):
                    # The most of the turn's requests: one made without the tools,
                    # after a final error, is counted without them too.
                    self._used = max(self._used, usage.total_tokens)
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                text = speakable(delta.content or "")
                if text:
                    if turn.first_text_at is None and (content + text).strip():
                        turn.first_text_at = time.perf_counter() - start
                    content += text
                    turn.partial = content
                    if on_text:
                        on_text(text)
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
                    # The one thing asked for, with nothing said before it: a tool
                    # that speaks may then give the reply itself.
                    launch(index, alone=len(pending) == 1 and not content.strip()
                           and on_text is not None)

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
            if turn.calls and turn.calls[-1].spoken:
                # Said already, as the tool gave it: kept as the reply, so the model
                # knows what it told the user.
                turn.reply = turn.partial = speakable(turn.calls[-1].result).strip()
                if turn.first_text_at is None:
                    turn.first_text_at = time.perf_counter() - start
                self.history.append({"role": "assistant", "content": turn.reply})
                break
        else:
            turn.reply = "Sorry, I got stuck on that."
            if on_text:  # said aloud too; otherwise the turn ends in silence
                on_text(turn.reply)
            self.history.append({"role": "assistant", "content": turn.reply})

        turn.total = time.perf_counter() - start
        return turn
