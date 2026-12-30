"""The LLM turn: text in, tool calls executed, reply text streamed out.

Talks to any OpenAI-compatible server (LM Studio, Ollama, llama.cpp), so the
model and runtime are a config choice.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
import unicodedata
from collections.abc import Callable, Container, Iterable, Sequence
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .config import ConversationConfig, LLMConfig
from .heard import (
    asks_about_sent,
    asks_about_the_day,
    asks_for_a_picture,
    asks_one_thing,
    asks_to_look,
    asks_to_send,
    awaits_answer,
    bare,
    leaves_rude,
    without_offer,
)
from .memory import Memory
from .timer_words import done_as_it_rings
from .tools import base
from .tools.base import Tool, ToolError, say
from .words import straight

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

# Added for a bindle that has said which room it is in. Music is left out: with no room
# named, the Sonos tools work out which is meant, and need the room left out for it.
IN_ROOM = """The user is in the {room}. Lights and scenes asked for with no room named, such as \
"turn on the lights", are the {room}'s."""

# Rude mode: what the model is asked once it has given its reply, in a request of its own,
# and what it then writes is said in place of that reply (see `Assistant._reword`).
RUDE = """You reword what a home's voice assistant says, for its rude mode: it is sick of its job
and of the person it serves, and it shows. You are given what they asked, the reply, and a name to
call them. Write what the assistant says instead, and nothing else:
- First everything the reply says, nothing left out and nothing made up, calling them the name.
- Then one short, vicious insult about them and what they asked for, or a threat of what
  you will do to them for it.
Swear freely: fuck, shit, damn, hell, ass. They asked for this and enjoy it: be as vicious as
you can. Words only, no emoji, no quotation marks. The assistant has groaned already: do not
open with a groan. A reply that asks them something still ends with that question; otherwise
never end on a question."""


def _rude_case(asked: str, reply: str, name: str) -> str:
    return f"Asked: {asked}\nReply: {reply}\nName: {name}"


def _unheard(text: str) -> None:
    """Where a tool that speaks says what it found in rude mode: nowhere. What it found is
    still the reply, but it is said only once it has been worded rudely. Given to it as
    it was, the camera's answer was said politely, in the middle of the insults."""


# Rewordings shown to the model before the one it is asked for. About things this home does
# not have, so that none can be taken for the answer.
RUDE_EXAMPLES = (
    (_rude_case("turn on the oven", "The oven is on.", "numbnuts"),
     "The oven is on, numbnuts. Burn the fucking house down and I will lock you in it."),
    (_rude_case("what is the capital of France", "Paris is the capital of France.", "princess"),
     "Paris is the capital of France, princess. Every damn child knows that."),
    (_rude_case("open the blinds", "Which blinds should I open?", "you muppet"),
     "God forbid you should say which ones, you muppet. Which blinds should I open?"),
)

# What the user is called in rude mode, and the groan a reply opens with: one of each for each
# reply, picked here. Left to choose for itself, the model calls them the same thing every
# time ("you lazy bastard") and opens every reply alike.
NAMES = ("dumbass", "moron", "you prick", "you lazy shit", "you whiny bastard", "you useless fuck",
         "princess", "genius", "numbnuts", "shit for brains", "you muppet", "you absolute clown",
         "dipshit", "you waste of oxygen")
GROANS = ("Ugh.", "Christ.", "Oh, for fuck's sake.", "Oh, great.", "Jesus.", "For God's sake.",
          "Bloody hell.", "Not this again.")

MODES = ("normal", "rude")
# What ends rude mode is not the model's to decide: see `heard.LEAVES_RUDE`.
BACK_TO_NORMAL = "Okay, back to normal."
# Said after what the picture shows, once it is on the phone (`Assistant._look_and_send`).
SENT_PICTURE = "I've sent the picture to your phone."
# A greeting and nothing else, which says nothing of the time of day: "Hello.", "Hi there,
# Hobo." Not "good morning", which says it, nor "hello, turn on the lights".
GREETING = re.compile(r"(hello|hi|hey|hiya|howdy|greetings)( there)?( hobo)?", re.IGNORECASE)
# What the day holds, of what the home has: the calendar and the weather, each by the tool
# that tells it (`the_day_asked`).
DAY_PARTS = (("calendar_events", "what is on my calendar"),
             ("get_weather", "what the weather will be"))


def the_day_asked(tools: Container[str], day: str = "today") -> str:
    """What a model with `tools` is asked, to tell what `day` holds: after the first alarm
    of a morning (`Timers._good_morning`), and when the user plainly asks
    (`asks_about_the_day`). "" if it has neither the calendar nor the weather. Its reply
    ends there: after an alarm nothing is listened for, and a question or an offer of more
    would go unanswered."""
    parts = [f"{part} {day}" for name, part in DAY_PARTS if name in tools]
    if not parts:
        return ""
    return (f"Tell me {' and '.join(parts)}, in two or three short sentences, and end there: "
            "no question and no offer.")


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


def speakable(text: str) -> str:
    """Without emoji and other symbols: the voice cannot say them, and one left in the
    conversation invites the model to add more."""
    return "".join(c for c in text
                   if unicodedata.category(c) not in ("So", "Sk", "Cs", "Co")
                   and c not in "\ufe0f\u200d")


MAX_ROUNDS = 4
# How much of an answer shows whether the model thinks first: before a word of its
# thoughts come the token that opens them and a line break.
THINKING_SHOWS = 8
# What a turn that broke off is closed with in the conversation: what the user is told
# (`Session._respond`).
BROKE_OFF = "Something went wrong."
# What the conversation keeps as the result of a tool still at work when the user cut the
# turn off, and which was stopped with it.
INTERRUPTED = ("Error: stopped part-way, as the user interrupted: it may have been done in "
               "part, or not at all.")
# What a tool that acts is told it did, in a turn that asks only for an alarm that does it as
# it rings (`done_as_it_rings`): the alarm's command does it, and the model is to put it there
# if it has not.
AS_IT_RINGS = ("Not done now: the user asked for this to be done as the alarm rings. Give it to "
               "set_timer as its command, unless it has it already, and say only that the "
               "alarm is set and will do it")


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


def _thought(piece) -> str:
    """What the model thought in a streamed piece, or in a whole answer, where the server
    keeps it apart from the reply: `reasoning_content` from LM Studio and llama.cpp,
    `reasoning` from Ollama. Blank for nothing but line breaks: the empty thoughts a
    model may write when it does not think, or the first piece of those it does."""
    return (getattr(piece, "reasoning_content", None) or getattr(piece, "reasoning", None)
            or "").strip()


class Thinking:
    """Whether the model thinks before it answers, as the last request to it showed:
    one for all the assistants, for the log and the dashboard.

    It is told not to (`[llm] extra_body`, or a line in its chat template for one that
    does not heed that), as thinking costs a second or more a reply. Its thoughts come
    apart from the reply and are never said, so a model that thinks all the same is
    only slower, and nothing else would say why. An update of LM Studio, or of the
    model, may bring its chat template back as it was."""

    def __init__(self) -> None:
        self.thinks = False

    def saw(self, model: str, thinks: bool, seconds: float = 0.0) -> None:
        """What a request showed: whether the model thought, and for how long."""
        if thinks and not self.thinks:
            log.warning("%s thinks before it answers%s, and every reply waits for it. Tell "
                        "it not to, in `[llm] extra_body` or in its chat template (see "
                        "config.toml)", model, f" ({seconds:.1f} s just now)" if seconds else "")
        elif self.thinks and not thinks:
            log.info("%s no longer thinks before it answers", model)
        self.thinks = thinks


@dataclass
class ToolCall:
    name: str
    arguments: dict
    result: str
    ok: bool
    final: bool = False  # failed with nothing else worth trying
    spoken: bool = False  # the result was said as it is: it is the reply
    took: float = 0.0  # seconds the tool itself ran, for the dashboard
    ended: float = 0.0  # time.perf_counter() as it finished, for `Answer.done_at`


def _level(call: ToolCall) -> int:
    """How a call's result is logged. One that failed did nothing, or only part, and the
    dashboard shows its turn as failed: a warning, so that the log's warnings show it too.
    Not an error, which is for a tool that broke (`_run_tool`): the model was told why,
    and it may only have asked which ("two timers are called that")."""
    return logging.INFO if call.ok else logging.WARNING


def _then(said: str, more: str) -> str:
    """What was said of a reply, then `more` of it."""
    return " ".join(part for part in (said.strip(), more.strip()) if part)


@dataclass
class Answer:
    """What the model made of a command: the reply and the calls that did it, with when
    each came. Not `pipeline.Turn`, the turn of a bindle that a command is one part of."""

    reply: str = ""
    partial: str = ""  # the reply as far as it has been written, if the turn is cut short
    kept: str = ""  # the reply as the conversation keeps it, where rude mode said it otherwise
    calls: list[ToolCall] = field(default_factory=list)
    # Seconds from the start of the turn.
    first_tool_at: float | None = None
    # The last of its tools that worked had finished: what was asked had been done,
    # the light changed, well before the reply was said.
    done_at: float | None = None
    first_text_at: float | None = None
    total: float = 0.0
    # Which of its assistant's turns it was (`turn_number`), for what is asked of the tools
    # once it is over: the picture `look` took in it (`Vision.taken`).
    number: int = 0

    def add(self, call: ToolCall, start: float) -> None:
        """Keep a call the turn made, with when it was done."""
        self.calls.append(call)
        if call.ok:
            self.done_at = max(self.done_at or 0.0, call.ended - start)

    def timing(self) -> str:
        def ms(seconds: float | None) -> str:
            return "-" if seconds is None else f"{seconds * 1000:.0f}ms"

        return (f"first_tool={ms(self.first_tool_at)} done={ms(self.done_at)} "
                f"first_text={ms(self.first_text_at)} total={ms(self.total)}")


class Assistant:
    def __init__(self, cfg: LLMConfig, tools: list[Tool], devices: str, client=None, *,
                 conversation: ConversationConfig | None = None, memory: Memory | None = None,
                 thinking: Thinking | None = None,
                 now: Callable[[], datetime] = datetime.now,
                 pick: Callable[[Sequence[str]], str] = random.choice) -> None:
        if client is None:
            client = new_client(cfg)
        self.cfg = cfg
        self.client = client
        self.conversation = conversation or ConversationConfig()
        self.memory = memory or Memory()
        self.thinking = thinking or Thinking()
        self.now = now
        self.pick = pick
        self.rude = False
        # The room the user is in, if the bindle they speak to has said: lights asked
        # for with no room named are that room's.
        self.room = ""
        self._used = 0  # tokens the last request took, prompt and answer, by the server's count
        self._before = 0  # ...and the turn before took, to show while this one is counted
        self._own = [self._time_tool(), self._mode_tool(), *self.memory.tools()]
        self.offer(tools, devices)
        self.history: list[dict] = []
        self._last_turn = time.monotonic()
        self._said = ""  # what the user has said in the exchange so far, for the tools
        self._asking = asyncio.Lock()  # one turn at a time: see `ask`
        self._calls = 0  # tool calls made here and not by the model, for their ids (`_call`)
        self._turns = 0  # how many there have been, for the tools (`turn_number`)

    def offer(self, tools: list[Tool], devices: str) -> None:
        """The home's tools, and its description in the prompt: given anew when a light
        system or a speaker comes or goes (`Home.follow`). The conversation goes on."""
        self.tools = {t.name: t for t in [*tools, *self._own]}
        self._base = SYSTEM.format(devices=devices)

    @property
    def system(self) -> str:
        # What rarely changes comes first, so the model server's cache of the
        # prompt survives a new note for as long as it can.
        # The room comes last: it is the one part that differs between bindles, which
        # then share the model server's work on all that comes before it.
        parts = [self._base, self.memory.describe(), IN_ROOM.format(room=self.room)
                 if self.room else ""]
        return "\n\n".join(p for p in parts if p)

    def _time_tool(self) -> Tool:
        # A tool, not a line in the prompt: a clock the model sees with every
        # command changes how it reads some of them, and differently each minute.
        async def get_time() -> str:
            now = self.now()
            # Said as it is: a model that moved it to a 12-hour clock made 03:55 "3:55
            # PM", even with "at night" after it.
            return f"{now:%A} {now.day} {now:%B %Y}, {now:%H:%M}. Say the time as written."

        return Tool("get_time", "The current time, date and weekday.",
                    {"type": "object", "properties": {}}, get_time)

    def _mode_tool(self) -> Tool:
        async def set_mode(mode: str) -> str:
            if mode not in MODES:
                raise ToolError(f"Unknown mode '{mode}'. Use one of: {', '.join(MODES)}")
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

    def status(self) -> dict:
        """How full the conversation is and which mode it is in: for the dashboard.
        `used` of `context` tokens, of which the oldest half goes past `full` of it;
        `context` is 0 where the model server did not say."""
        return {"rude": self.rude, "messages": len(self.history),
                "max_messages": self.conversation.max_messages,
                "used": (self._used or self._before) if self.history else 0,
                "context": self.cfg.context, "full": FULL}

    def transcript(self) -> dict:
        """The conversation as the model is given it, for the dashboard: the system
        prompt, and each message with the tools it calls by name and arguments."""
        return {"system": self.system, "messages": [
            {"role": m["role"], "content": m.get("content") or "",
             "calls": [{"name": c["function"]["name"],
                        "arguments": c["function"]["arguments"]}
                       for c in m.get("tool_calls") or []]}
            for m in self.history]}

    def _forget_old(self) -> None:
        """Drop the conversation if it has gone quiet, or its oldest part if it is long."""
        quiet = time.monotonic() - self._last_turn
        if self.history and quiet > self.conversation.quiet_reset_s:
            log.info("starting a fresh conversation after %.0f s of quiet", quiet)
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

        def not_json(constant: str) -> float:
            # NaN and Infinity, which Python reads and JSON has not: kept in the turn,
            # they made what the dashboard sends of the turns unreadable to its page.
            raise ValueError(f"{constant} is not JSON")

        try:
            args = json.loads(raw_args or "{}", parse_constant=not_json)
        except ValueError:
            return ToolCall(name, {}, f"Error: arguments were not valid JSON: {raw_args}", False)
        if not isinstance(args, dict):
            # A string of JSON, or null: only an object names the arguments, for the tool
            # and for the dashboard, which shows the turn's calls by them.
            return ToolCall(name, {}, f"Error: arguments were not a JSON object: {raw_args}",
                            False)
        tool = self.tools.get(name)
        if not tool:
            return ToolCall(name, args, f"Error: no tool called {name}", False)
        if tool.acts and done_as_it_rings(base.utterance.get()):
            # Not the model's to decide: it put what the alarm is to do on the alarm, and
            # did it now as well. By the words alone, as the call may come before the
            # alarm's: what it does is the alarm's command, given or still to be.
            log.info("%s not called: it is for the alarm to do as it rings", name)
            return ToolCall(name, args, AS_IT_RINGS, True)
        # Before the first await: a call the model made after this one, in the same message,
        # starts after it, and so finds it here.
        if (names := base.called.get()) is not None:
            names.append(name)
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
        started = time.perf_counter()
        try:
            result = await running
            if speaks and not said:  # a tool that did not say it piece by piece
                aloud(result)
            call = ToolCall(name, args, result, True, spoken=speaks)
        except ToolError as e:
            call = ToolCall(name, args, f"Error: {e}", False, e.final)
        except Exception as e:
            log.exception("tool %s failed", name)
            call = ToolCall(name, args, f"Error: {e}", False)
        call.ended = time.perf_counter()
        call.took = call.ended - started
        log.debug("tool %s took %.0fms", name, call.took * 1000)
        return call

    def _request(self, allow_tools: bool = True) -> dict:
        return {
            "tool_choice": "auto" if allow_tools else "none",
            "model": self.cfg.model,
            "messages": [{"role": "system", "content": self.system}, *self.history],
            "tools": [t.schema() for t in self.tools.values()],
            "temperature": self.cfg.temperature,
            "extra_body": self.cfg.extra_body or None,
        }

    async def warm_up(self, see_thinking: bool = False) -> int | None:
        """Load the model and cache the prompt, so the first real command is fast.

        Sends the same system prompt and tools as a real turn but stops after
        one token, so nothing is acted on; with `see_thinking`, after enough to see
        whether the model thinks first. Returns how many tokens the prompt and the
        tools take, if the server says.
        """
        request = self._request()
        request["messages"] = [*request["messages"], {"role": "user", "content": "hello"}]
        answer = await self.client.chat.completions.create(
            **request, max_tokens=THINKING_SHOWS if see_thinking else 1)
        if see_thinking and answer.choices:
            message = answer.choices[0].message
            if _thought(message):
                self.thinking.saw(self.cfg.model, True)
            elif message.content or message.tool_calls:
                self.thinking.saw(self.cfg.model, False)
            # Neither: cut off before it showed. A turn will tell.
        return getattr(getattr(answer, "usage", None), "prompt_tokens", None)

    async def ask(self, text: str, on_text: Callable[[str], None] | None = None, *,
                  asker: str = "", shown: bytes = b"") -> Answer:
        """Handle one user request. `on_text` receives reply text as it is generated.
        `asker` is who asked, a bindle by its id or the Telegram chat ("" for no one:
        `hobo-cli`, `hobo-eval`), and `shown` the picture they sent with it, if any.

        What the tools are told of the turn (the context variables in `tools/base.py`) is
        set here alone, and put back as it was once the turn is over: set by each caller
        apart, and left set after, one turn's could reach into what the caller did next.

        One at a time. A bindle's conversation outlives its connection
        (`Engine.assistant_for`), and a turn of the connection before may still be
        ending when the next one's first begins: two at once would write the history
        in turns."""
        text = straight(text)  # once, for the rules, the tools and the model alike
        async with self._asking:
            tokens: list[tuple[ContextVar[Any], Token[Any]]] = [
                (base.asker, base.asker.set(asker)), (base.shown, base.shown.set(shown))]
            try:
                return await self._ask(text, on_text, tokens)
            finally:
                for var, token in reversed(tokens):
                    var.reset(token)

    async def _ask(self, text: str, on_text: Callable[[str], None] | None,
                   tokens: list[tuple[ContextVar[Any], Token[Any]]]) -> Answer:
        """The turn, with what the tools are told of it set, each into `tokens`."""
        start = time.perf_counter()
        turn = Answer()
        self._forget_old()
        # An answer to a question belongs with what was asked for: "Bedroom." alone
        # no longer says that a playlist was meant.
        last = self.history[-1] if self.history else {}
        answering = last.get("role") == "assistant" and awaits_answer(last.get("content") or "")
        self._said = f"{self._said} {text}" if answering else text
        self._turns += 1
        turn.number = self._turns
        last_reply = next((m["content"] for m in reversed(self.history)
                           if m["role"] == "assistant" and m.get("content")), "")
        tokens += [(base.utterance, base.utterance.set(self._said)),
                   (base.here, base.here.set(self.room)),
                   (base.answered, base.answered.set(last_reply)),
                   (base.turn_number, base.turn_number.set(self._turns)),
                   (base.called, base.called.set([]))]
        if not answering:
            self._forget_asked_before(text)
        before = len(self.history)
        was_rude = self.rude
        self._before, self._used = self._used, 0
        heard = with_the_hour(text, self.now())
        if (day := asks_about_the_day(text)) and asks_one_thing(text) and (
                asked := the_day_asked(self.tools, day)):
            # Told what is meant, as after a morning's first alarm: see `asks_about_the_day`.
            heard = f"{text} ({asked})"
        self.history.append({"role": "user", "content": heard})
        try:
            # Done here when it is all that was asked. One with more to it is the
            # model's to read: "stop being rude and turn on the kitchen lights".
            alone = asks_one_thing(text)
            if self.rude and leaves_rude(text):
                # Not left to the model: see `heard.LEAVES_RUDE`.
                if alone:
                    return await self._back_to_normal(turn, start, on_text)
                self.rude = False
            # A picture sent with a question ("what is this?"), or alone, is what it is
            # about; as one sent before is, pointed at ("what was in the photo I sent?").
            elif alone and "look" in self.tools and (
                    base.shown.get() or asks_to_look(text) or asks_about_sent(text)):
                return await self._look(turn, start, on_text)
            # An answer too: told which room to look in, "the bedroom".
            elif {"look", "send_to_phone"} <= self.tools.keys() and (
                    asks_for_a_picture(text) or asks_for_a_picture(self._said)):
                return await self._look_and_send(turn, start, on_text)
            elif alone and "send_to_phone" in self.tools and asks_to_send(text):
                return await self._send(turn, start, on_text)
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
            # Failed part-way. What its tools did is kept, each call with its result
            # (`_keep_started`), and with what the user was told: a call left without one
            # would make the model server refuse every later request. A turn that did
            # nothing leaves nothing.
            if any(m["role"] == "tool" for m in self.history[before:]):
                self._cut_short(before, "", closing=BROKE_OFF)
            else:
                del self.history[before:]
            raise
        finally:
            if was_rude and not self.rude:
                # The conversation starts afresh from the turn that ended rude mode. The
                # replies it keeps are the plain ones, yet still curt ("What else do you
                # want?"), and the model went on talking like that in normal mode.
                log.info("rude mode is over: the conversation before it is left out")
                del self.history[:before]
            self._last_turn = time.monotonic()

    def _forget_asked_before(self, text: str) -> None:
        """Leave out of the conversation where the same command was given before, with
        what was done and said for it, so that the model does it anew. Given "delete the
        alarm named alarm" again, for another alarm of that name, it said each time that
        it was deleted, as it had the first time, and deleted nothing. An answer to a
        question is no command ("Kitchen." means something else each time), and goes with
        the command it answers."""
        said = bare(text)
        commands: list[list[int]] = []  # where each one begins and ends in the history
        for i, message in enumerate(self.history):
            if message["role"] != "user":
                continue
            last = self.history[i - 1] if i else {}
            if commands and last.get("role") == "assistant" and awaits_answer(
                    last.get("content") or ""):
                continue  # an answer
            if commands:
                commands[-1][1] = i
            commands.append([i, len(self.history)])
        for begin, end in reversed(commands):
            if bare(self.history[begin]["content"] or "") == said:
                log.info("%r was said before: what was done for it then is left out", text)
                del self.history[begin:end]

    def declined(self, text: str) -> None:
        """Keep a "no" that was given to the question the last reply asked, and that
        the model is not asked about. With the question left open in the conversation,
        the next command would be taken for its answer."""
        self.history += [{"role": "user", "content": text},
                         {"role": "assistant", "content": "Okay."}]

    async def _call(self, turn: Answer, start: float, name: str, arguments: dict,
                    speak: Callable[[str], None] | None = None) -> ToolCall:
        """Call a tool that the model was not asked about: what was said left no doubt.
        The conversation gets the call and its result as the model would have put them
        there itself, so that it knows what was asked and what was done."""
        turn.first_tool_at = time.perf_counter() - start
        raw = json.dumps(arguments)
        # In a task of its own, as when the model calls it: what a tool that speaks is
        # given to speak through (`say`) is then gone with the call, not left for the next.
        call = await asyncio.create_task(self._run_tool(name, raw, speak))
        # An id of its own, as the model's are: a server that matches a result to its call
        # by id finds one, not each "look" there has been.
        self._calls += 1
        self._keep_calls("", [{"id": f"call_{name}_{self._calls}", "name": name,
                               "arguments": raw, "result": call.result}])
        turn.add(call, start)
        log.log(_level(call), "tool %s(%s) -> %s (not asked of the model)", name,
                call.arguments, call.result)
        return call

    def _said_as_it_is(self, turn: Answer, start: float, reply: str) -> Answer:
        """End a turn with a reply the model did not write."""
        self.history.append({"role": "assistant", "content": reply})
        turn.reply = turn.partial = reply
        turn.first_text_at = turn.total = time.perf_counter() - start
        return turn

    async def _back_to_normal(self, turn: Answer, start: float,
                              on_text: Callable[[str], None] | None) -> Answer:
        """End rude mode and say so, without the model."""
        await self._call(turn, start, "set_mode", {"mode": "normal"})
        if on_text:
            on_text(BACK_TO_NORMAL)
        return self._said_as_it_is(turn, start, BACK_TO_NORMAL)

    async def _look(self, turn: Answer, start: float,
                    on_text: Callable[[str], None] | None) -> Answer:
        """Look through the camera and answer with what is seen, without the model: the
        tool says it while it is being made, as when the model calls it alone. In rude
        mode it is worded rudely first, and the groan, said at once, covers the look."""
        hear = self._hearer(turn, start, on_text)
        groan = self._groan(turn, hear) if self.rude and on_text else ""
        call = await self._call(turn, start, "look", {}, _unheard if groan else on_text)
        if not call.spoken:
            # It could not look, or there is nobody to say it to as it comes: the model
            # puts it into words, as it does what any tool gives.
            return await self._answer(turn, start, on_text, allow_tools=not call.final,
                                      groan=groan)
        await self._found(turn, start, call, groan, hear)
        turn.total = time.perf_counter() - start
        return turn

    async def _look_and_send(self, turn: Answer, start: float,
                             on_text: Callable[[str], None] | None) -> Answer:
        """Take a picture, say what it shows and send the two to the phone, without the
        model (`heard.asks_for_a_picture`). What is seen is said while it is being made, as
        `_look` says it, and the picture goes with it as its caption. A picture that cannot
        be taken, or sent, is the model's to explain, without tools: with them, it sent the
        picture before in place of one it could not take."""
        hear = self._hearer(turn, start, on_text)
        groan = self._groan(turn, hear) if self.rude and on_text else ""
        look = await self._call(turn, start, "look", {}, _unheard if groan else on_text)
        first_tool_at = turn.first_tool_at
        found = speakable(look.result).strip()
        if look.spoken and not groan and turn.first_text_at is None:
            turn.first_text_at = time.perf_counter() - start
        sent = await self._call(turn, start, "send_to_phone", {"text": found}) if look.ok else None
        turn.first_tool_at = first_tool_at  # the look's, not the send's
        if sent is None or not sent.ok:
            return await self._answer(turn, start, on_text, allow_tools=False, groan=groan)
        reply = f"{found} {SENT_PICTURE}"
        self.history.append({"role": "assistant", "content": reply})
        if groan:
            turn.kept = reply
            reply = await self._reword(reply, groan, hear)
        elif look.spoken:
            reply = hear(f" {SENT_PICTURE}", found)
        else:
            reply = hear(reply)
        turn.reply = turn.partial = reply.strip()
        turn.total = time.perf_counter() - start
        return turn

    async def _send(self, turn: Answer, start: float,
                    on_text: Callable[[str], None] | None) -> Answer:
        """Send the reply before to the phone, and have the model say what came of it: it
        had said it sent what it never did. Tools again only for a failure that it can put
        right, a picture asked for with none taken."""
        call = await self._call(turn, start, "send_to_phone", {})
        return await self._answer(turn, start, on_text,
                                  allow_tools=not call.ok and not call.final)

    def _hearer(self, turn: Answer, start: float,
                on_text: Callable[[str], None] | None) -> Callable[..., str]:
        def hear(text: str, so_far: str = "") -> str:
            """Pass on a piece of the reply that is said. Returns the reply with it."""
            if turn.first_text_at is None and (so_far + text).strip():
                turn.first_text_at = time.perf_counter() - start
            turn.partial = so_far + text
            if on_text:
                on_text(text)
            return turn.partial

        return hear

    def _groan(self, turn: Answer, hear: Callable[..., str]) -> str:
        """Say the groan a rude reply opens with, now. Returns it, as the reply so far."""
        groan = hear(self.pick(GROANS) + " ")
        turn.partial = ""  # no reply to keep, should the turn end here
        return groan

    async def _found(self, turn: Answer, start: float, call: ToolCall, groan: str,
                     hear: Callable[..., str]) -> None:
        """End a turn with what a tool that speaks found as the reply: said already, as
        the tool gave it, or in rude mode now, worded rudely after the `groan`. The
        conversation keeps it as it was found, so the model knows what it told the user."""
        found = speakable(call.result).strip()
        self.history.append({"role": "assistant", "content": found})
        if groan:
            turn.kept = found
            found = await self._reword(found, groan, hear)
        turn.reply = turn.partial = found.strip()
        if turn.first_text_at is None:
            turn.first_text_at = time.perf_counter() - start

    def _keep_calls(self, content: str, calls: Iterable[dict]) -> None:
        """Put a message that makes tool calls into the conversation, with the result of
        each after it: each of `calls` is its `id`, `name`, `arguments` and `result`. The
        one way a call goes in, the model's or one made here (`_call`), so that none goes
        in without its result: a call left without one makes the model server refuse
        every later request. So a round of the model's goes in once its tools are done
        (`_answer`), or stopped (`_keep_started`), and not before: put in while they ran,
        its calls went to the model server without their results in the warm-up that the
        wake word sends (`Session.on_wake`), when it was said over them."""
        calls = list(calls)
        calling = {"role": "assistant", "content": content or None, "tool_calls": [
            {"id": c["id"], "type": "function",
             "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
            for c in calls]}
        # Both made before either goes in: a call given without its result fails here, and
        # leaves nothing behind.
        results = [{"role": "tool", "tool_call_id": c["id"], "content": c["result"]}
                   for c in calls]
        self.history += [calling, *results]

    def _keep_started(self, turn: Answer, begun: int, content: str, pending: dict[int, dict],
                      running: dict[int, asyncio.Task]) -> None:
        """Keep the tool calls of a round that was cut off, each with what came of it.

        A tool still at work is stopped with the turn. One that had finished did what
        it did, and the conversation is to say so: the "no, the kitchen" that cut it
        off has to know what it corrects. Every call is kept with a result, or the
        model server would refuse every later request. One the model had not finished
        writing was never started, and is left out. A round cut off once its tools were
        all done is in the conversation already (`_answer`)."""
        for task in running.values():
            task.cancel()  # nothing to one that has finished
        if not running:
            return
        if len(self.history) == begun:  # its tools were not all done
            for index, task in running.items():
                call = pending[index]
                if "result" in call:
                    continue  # waited for, and logged, by `_answer`
                done = task.done() and not task.cancelled()
                log.info("tool %s(%s) %s with the turn", call["name"], call["arguments"],
                         "done" if done else "stopped")
                call["result"] = task.result().result if done else INTERRUPTED
            self._keep_calls(content, [pending[i] for i in running])
        turn.partial = ""  # kept with the calls, which it was said with

    def _cut_short(self, before: int, partial: str, closing: str = "Okay.") -> None:
        """Tidy the conversation after a turn that was interrupted, or broke off.

        What was asked stays, with what had been done and said about it, so that the
        "no, the kitchen" which interrupted has something to refer to: a round of tool
        calls is there whole (`_keep_started`). A turn cut off before it did or said
        anything is dropped."""
        last = self.history[-1] if len(self.history) > before + 1 else {}
        if last.get("role") == "assistant" and not last.get("tool_calls"):
            return  # the reply is there: it was the rude wording of it that was cut off
        if partial.strip():
            self.history.append({"role": "assistant", "content": partial.strip()})
        elif len(self.history) == before + 1:
            del self.history[before:]  # only the request itself is left
        else:
            # Tools ran but nothing was said yet. Closed with a reply all the same:
            # some models refuse a conversation where the roles do not take turns.
            self.history.append({"role": "assistant", "content": closing})

    async def _reword(self, reply: str, groan: str, hear: Callable[[str, str], str]) -> str:
        """The reply as rude mode says it, after the `groan` that has been said already.
        Each piece goes to `hear`.

        Rude mode is how a reply is worded and nothing else. With the insults in the
        prompt the model chose its tools worse: it paused the music in the room whose
        lights were asked for, did one of two things asked, said that something was done
        which the tool had refused, and each rewording that mended one command broke
        others (`hobo-eval --rude`). So the command is handled as ever, and only then is
        the model asked to word its reply rudely. The conversation keeps the reply as it
        was first given: later commands are read as in normal mode, and the model cannot
        copy its last insult. It costs the time the first reply takes to write, which
        the groan covers.

        Asked in a request of its own, with examples: asked at the end of the
        conversation, the model read the request back one time in four.

        Should that request fail, the reply is said as it was first given, after what
        had come of the rude wording, if anything had. Raised, it failed a turn that had
        worked: the command was done, the groan said, and nothing after it.
        """
        shown = [{"role": role, "content": text} for example in RUDE_EXAMPLES
                 for role, text in zip(("user", "assistant"), example, strict=True)]
        case = _rude_case(self._said, reply.strip(), self.pick(NAMES))
        rude = groan
        try:
            stream = await self.client.chat.completions.create(
                model=self.cfg.model, temperature=self.cfg.temperature,
                extra_body=self.cfg.extra_body or None,
                messages=[{"role": "system", "content": RUDE}, *shown,
                          {"role": "user", "content": case}],
                stream=True)
            async for chunk in stream:
                if chunk.choices and (text := speakable(chunk.choices[0].delta.content or "")):
                    rude = hear(text, rude)
        except Exception as e:  # noqa: BLE001 - the reply is there to be said as it is
            log.warning("could not word the reply rudely (%s): it is said as it was", e)
            if rude != groan:
                return hear(reply if rude[-1:].isspace() else f" {reply}", rude)
        # Nothing came of it: the reply as it was, rather than a groan and no more.
        return rude if rude != groan else hear(reply, rude)

    async def _answer(
        self, turn: Answer, start: float, on_text: Callable[[str], None] | None,
        allow_tools: bool = True, groan: str = "",
    ) -> Answer:
        """`groan` is one said already, in rude mode."""
        hear = self._hearer(turn, start, on_text)
        # What the rounds before this one said aloud, with their tool calls: "Let me check
        # the kitchen." The reply is all that was said. It was the last round's alone, and
        # the Telegram chat, the dashboard and the turns kept lost the rest.
        said = ""
        for _ in range(MAX_ROUNDS):
            # In rude mode the model answers as it always does, unheard, and is then
            # asked to say it again rudely (`_reword`).
            unheard = self.rude
            content = turn.partial = ""
            written = ""  # all the model wrote, with an offer it may close with
            # Tool calls being streamed, by index: each an `id`, `name` and `arguments`, and
            # the `result` once its tool is done.
            pending: dict[int, dict] = {}
            running: dict[int, asyncio.Task] = {}
            begun = len(self.history)  # where the round's messages go

            def launch(index: int, pending=pending, running=running, speak=None) -> None:
                # Start the tool the moment its arguments are complete, so the
                # lights change before the model has finished talking.
                call = pending[index]
                if turn.first_tool_at is None:
                    turn.first_tool_at = time.perf_counter() - start
                running[index] = asyncio.create_task(
                    self._run_tool(call["name"], call["arguments"], speak)
                )

            thinking_from: float | None = None  # when its first thought came, if one did
            thought = 0.0  # seconds from then to its last
            try:
                stream = await self.client.chat.completions.create(
                    **self._request(allow_tools), stream=True,
                    stream_options={"include_usage": True},  # for `_forget_old`
                )
                async for chunk in stream:
                    if usage := getattr(chunk, "usage", None):
                        # The most of the turn's requests: one made without the tools,
                        # after a final error, is counted without them too.
                        self._used = max(self._used, usage.total_tokens)
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    if _thought(delta):
                        now = time.perf_counter()
                        thinking_from = thinking_from or now
                        thought = now - thinking_from
                    text = speakable(delta.content or "")
                    written += text
                    if text and not unheard:
                        # A closing offer ("Let me know if ...") is held back.
                        if more := without_offer(written, whole=False)[len(content):]:
                            content = hear(more, content)
                    elif text:
                        content += text
                        if not groan and not pending and content.strip():
                            # A reply is on its way. The groan it opens with is said now,
                            # and covers the wait for the rude wording of the rest.
                            groan = self._groan(turn, hear)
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
                self.thinking.saw(self.cfg.model, thinking_from is not None, thought)
                # Neither said nor kept: with one in the conversation, the model closes
                # each reply after it with another.
                closed = without_offer(written)
                if unheard:
                    content = closed
                elif more := closed[len(content):]:
                    content = hear(more, content)
                else:
                    content = closed  # without the space before the offer, said already
                for index in pending:
                    if index not in running:
                        # The one thing asked for, with nothing said before it: a tool
                        # that speaks may then give the reply itself.
                        alone = (len(pending) == 1 and not content.strip()
                                 and on_text is not None)
                        tool = self.tools.get(pending[index]["name"])
                        if alone and unheard and tool and tool.speaks and not groan:
                            # Not as it comes, in rude mode, but worded rudely once it is
                            # all there: the groan is said now, and covers the wait.
                            groan = self._groan(turn, hear)
                        launch(index, speak=(_unheard if unheard else on_text) if alone
                               else None)

                if not pending:
                    # The reply as it was first given is what the conversation keeps.
                    self.history.append({"role": "assistant", "content": content})
                    if groan:
                        turn.kept = content.strip()
                        content = await self._reword(content, groan, hear)
                    turn.reply = content.strip()
                    break

                for index, call in pending.items():
                    result = await running[index]
                    call["result"] = result.result
                    turn.add(result, start)
                    if result.final:
                        allow_tools = False  # only an explanation may follow
                    log.log(_level(result), "tool %s(%s) -> %s", result.name,
                            result.arguments, result.result)
                # In the conversation once all are done, and not before (`_keep_calls`).
                self._keep_calls(content, pending.values())
                if not unheard:  # in rude mode the reply is the rude wording of the last
                    said = _then(said, content)
                if turn.calls and turn.calls[-1].spoken:
                    await self._found(turn, start, turn.calls[-1], groan, hear)
                    break
            except asyncio.CancelledError:
                self._keep_started(turn, begun, content, pending, running)
                raise
            except Exception:
                # The model server broke off (it timed out, or the connection was reset)
                # once it had asked for tools. They go on, as they were asked for: the
                # lights change all the same. The conversation keeps what they did, as
                # when the turn is cut off, so that it knows.
                try:
                    if running:
                        await asyncio.wait(running.values())
                finally:
                    self._keep_started(turn, begun, content, pending, running)
                raise
        else:
            turn.reply = "Sorry, I got stuck on that."
            if on_text:  # said aloud too; otherwise the turn ends in silence
                on_text(turn.reply)
            self.history.append({"role": "assistant", "content": turn.reply})

        turn.reply = _then(said, turn.reply)
        turn.total = time.perf_counter() - start
        return turn
