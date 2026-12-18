"""The dashboard: the real server, asked as a browser would ask it, over an engine with
stand-ins for the models."""

import asyncio
import json
import logging
import time
from types import SimpleNamespace as NS

import aiohttp
import pytest
from hobo.config import Config
from hobo.dashboard import Dashboard
from hobo.devices import Home
from hobo.llm import ToolCall, Turn
from hobo.pipeline import Engine, Session
from hobo.timers import Timer, Timers
from hobo.tools.base import Tool


class FakeAssistant:
    """Answers each command with `reply`, after `calls`; waits for `go` first if given."""

    def __init__(self, reply, calls=(), go=None):
        self.reply, self.calls, self.go = reply, list(calls), go

    async def warm_up(self):
        pass

    async def ask(self, text, on_text=None):
        if self.go:
            await self.go.wait()
        on_text(self.reply)
        return Turn(reply=self.reply, calls=self.calls)


def _engine(assistant, heard="turn on the kitchen lights", timers=None):
    cfg = Config()
    cfg.server.token = "not-for-a-screen"
    cfg.llm.api_key = "nor-this"
    cfg.llm.model = "a-model"
    return Engine(
        cfg=cfg,
        stt=NS(transcribe=lambda pcm: heard),
        tts=NS(sample_rate=24000, synthesize=lambda text: b"\0\0" * 2400),  # 0.1 s of it
        new_endpointer=lambda: NS(audio=b"pcm", feed=lambda pcm: "speech"),
        new_assistant=lambda: assistant,
        timers=timers,
    )


async def _tool():
    return ""


HOME = Home(tools=[Tool("set_light", "", {}, _tool)], description="Kitchen: ceiling, counter",
            notes=["Sonos: no speakers found."])


@pytest.fixture
async def shown():
    """Starts a dashboard over an engine and returns it, with what to ask it by."""
    started = []

    async def start(engine, **more):
        dashboard = Dashboard(engine, HOME, 0, **more)  # any free port
        await dashboard.start()
        started.append(dashboard)
        return dashboard, f"http://127.0.0.1:{dashboard.port}"

    yield start
    for dashboard in started:
        await dashboard.close()


async def _get(url, **headers):
    async with aiohttp.ClientSession() as http, http.get(url, headers=headers) as answer:
        return answer.status, answer.headers, await answer.text()


async def _say(engine, name="kitchen"):
    """One command from a bindle, heard and answered."""
    async def send(message):
        pass

    session = Session(engine, send, name)
    engine.sessions[name] = session
    await session.on_wake(turn=1)
    await session.on_audio(b"pcm")
    return session


async def test_it_shows_who_is_connected_and_what_was_said_and_answered(shown):
    assistant = FakeAssistant("The kitchen lights are on.",
                              [ToolCall("set_light", {}, "ok", True),
                               ToolCall("play_music", {}, "no speaker", False)])
    engine = _engine(assistant)
    _, url = await shown(engine, pretend=True)
    session = await _say(engine)
    await session._turn

    status, headers, body = await _get(url + "/state")
    state = json.loads(body)
    assert status == 200 and headers["Content-Type"].startswith("application/json")
    assert state["pretend"] and state["llm"]["model"] == "a-model"
    assert [b["name"] for b in state["bindles"]] == ["kitchen"]
    [turn] = state["turns"]
    assert turn["bindle"] == "kitchen" and turn["heard"] == "turn on the kitchen lights"
    assert turn["reply"] == "The kitchen lights are on."
    assert turn["tools"] == [{"name": "set_light", "ok": True},
                             {"name": "play_music", "ok": False}]
    assert 0 <= turn["stt_ms"] <= turn["first_audio_ms"] <= turn["total_ms"]
    assert state["home"] == {"description": "Kitchen: ceiling, counter",
                             "notes": ["Sonos: no speakers found."], "tools": ["set_light"]}


async def test_it_follows_a_bindle_through_a_command(shown):
    go = asyncio.Event()
    engine = _engine(FakeAssistant("Done.", go=go))
    dashboard, _ = await shown(engine)

    async def send(message):
        pass

    session = Session(engine, send, "hall", camera=True, room="Hallway")
    engine.sessions["hall"] = session

    def doing():
        [bindle] = dashboard.state()["bindles"]
        return bindle["doing"]

    assert doing() == "idle"
    engine.new_endpointer = lambda: NS(audio=b"pcm", feed=lambda pcm: None)
    await session.on_wake(turn=1)
    assert doing() == "listening"
    session._endpointer.feed = lambda pcm: "speech"
    await session.on_audio(b"pcm")
    await asyncio.sleep(0.05)
    assert doing() == "thinking"  # the model has not begun to answer
    go.set()
    await session._turn
    # Sent in a moment, and played for as long as it is: the bindle is still saying it.
    [bindle] = dashboard.state()["bindles"]
    assert bindle == {"name": "hall", "doing": "speaking", "camera": True, "room": "Hallway",
                      "speaks_in": "",                       "saying": "Done."}
    session._quiet_at = time.monotonic()  # ...and has now played it out
    assert doing() == "idle"


async def test_the_latest_turn_is_first_and_old_ones_are_dropped(shown):
    engine = _engine(FakeAssistant("Okay."))
    dashboard, _ = await shown(engine)
    engine.turns.extend({"heard": f"command {n}"} for n in range(engine.turns.maxlen + 5))
    turns = dashboard.state()["turns"]
    assert len(turns) == engine.turns.maxlen
    assert turns[0]["heard"] == f"command {engine.turns.maxlen + 4}"


async def test_it_shows_the_timers_soonest_first(shown):
    timers = Timers()
    timers.timers = [Timer(due=2000.0, bindle="hall", reminder="call mom"),
                     Timer(due=1000.0, bindle="kitchen", name="pasta", length=600)]
    dashboard, _ = await shown(_engine(FakeAssistant(""), timers=timers))
    assert dashboard.state()["timers"] == [
        {"label": "pasta timer", "due": 1000.0, "bindle": "kitchen"},
        {"label": "reminder: call mom", "due": 2000.0, "bindle": "hall"}]


async def test_it_keeps_the_last_of_the_log_while_it_is_up(shown):
    engine = _engine(FakeAssistant(""))
    dashboard, _ = await shown(engine)
    log = logging.getLogger("hobo.somewhere")
    log.warning("the %s is away", "bridge")
    log.debug("too small a thing")
    said = [(line["level"], line["from"], line["said"]) for line in dashboard.state()["log"]]
    assert ("warning", "hobo.somewhere", "the bridge is away") in said
    assert not any("too small" in line[2] for line in said)

    await dashboard.close()
    assert dashboard.recent not in logging.getLogger().handlers


async def test_no_secret_is_shown(shown):
    engine = _engine(FakeAssistant(""))
    _, url = await shown(engine)
    _, _, body = await _get(url + "/state")
    assert "not-for-a-screen" not in body and "nor-this" not in body


async def test_the_page_is_served_and_may_fetch_from_nowhere_else(shown):
    _, url = await shown(_engine(FakeAssistant("")))
    status, headers, body = await _get(url + "/")
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert "<title>Hobo</title>" in body
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert headers["Cache-Control"] == "no-store"
    # What is shown was said in a room or written by a model: it goes in as text.
    assert "innerHTML" not in body


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8767", "192.168.1.20:8767"])
async def test_a_request_under_another_name_is_refused(shown, host):
    # A page's own name pointed at 127.0.0.1 (DNS rebinding) could read the answer.
    _, url = await shown(_engine(FakeAssistant("")))
    for path in ("/", "/state"):
        status, _, body = await _get(url + path, Host=host)
        assert status == 403 and "kitchen" not in body


async def test_this_machine_is_served_by_any_of_its_names(shown):
    dashboard, url = await shown(_engine(FakeAssistant("")))
    for host in (f"localhost:{dashboard.port}", f"127.0.0.1:{dashboard.port}", "localhost"):
        status, _, _ = await _get(url + "/state", Host=host)
        assert status == 200


async def test_nothing_can_be_changed_through_it(shown):
    _, url = await shown(_engine(FakeAssistant("")))
    async with aiohttp.ClientSession() as http, http.post(url + "/state") as answer:
        assert answer.status == 405
