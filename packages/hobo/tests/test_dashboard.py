"""The dashboard: the real server, asked as a browser would ask it, over an engine with
stand-ins for the models."""

import asyncio
import itertools
import json
import logging
import re
import socket
import ssl
import time
from pathlib import Path
from types import SimpleNamespace as NS

import aiohttp
import pytest
from aiohttp import web
from hobo import dashboard as dashboard_module
from hobo import tls
from hobo.config import Config, LLMConfig
from hobo.dashboard import QUIET_S, STUCK_S, Dashboard
from hobo.devices import Home, fake_home
from hobo.llm import Answer, Assistant, ToolCall
from hobo.logins import Logins
from hobo.pipeline import Engine, Session
from hobo.server import Door
from hobo.telegram import Chat
from hobo.timers import Timer, Timers
from hobo.tools.base import Tool
from hobo.turns import kept_turn
from yarl import URL


class FakeAssistant:
    """Answers each command with `reply`, after `calls`; waits for `go` first if given."""

    def __init__(self, reply, calls=(), go=None):
        self.reply, self.calls, self.go = reply, list(calls), go

    async def warm_up(self):
        pass

    def status(self):
        return {"rude": False, "messages": 2}

    def transcript(self):
        return {"system": "You are Hobo.", "messages": [
            {"role": "user", "content": "hello", "calls": []}]}

    async def ask(self, text, on_text=None):
        if self.go:
            await self.go.wait()
        on_text(self.reply)
        # Done once the calls that worked had run, one after another.
        worked = [c.took for c in self.calls if c.ok]
        return Answer(reply=self.reply, calls=self.calls, done_at=sum(worked) if worked else None)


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

    async def start(engine, home=HOME, **more):
        dashboard = Dashboard(engine, home, 0, **more)  # any free port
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
                              [ToolCall("set_light", {"room": "kitchen", "on": True}, "ok",
                                        True, took=0.25),
                               ToolCall("play_music", {}, "x" * 5000, False)])
    engine = _engine(assistant)
    _, url = await shown(engine, pretend=True)
    session = await _say(engine)
    await session._turn.task

    status, headers, body = await _get(url + "/state")
    state = json.loads(body)
    assert status == 200 and headers["Content-Type"].startswith("application/json")
    assert state["pretend"] and state["llm"]["model"] == "a-model"
    assert state["llm"]["thinks"] is False
    assert [b["name"] for b in state["bindles"]] == ["kitchen"]
    [turn] = state["turns"]
    assert turn["bindle"] == "kitchen" and turn["heard"] == "turn on the kitchen lights"
    assert turn["reply"] == "The kitchen lights are on."
    # Each tool with what it was asked and what it answered, and how long it took.
    light, music = turn["tools"]
    assert light == {"name": "set_light", "ok": True, "ms": 250.0, "result": "ok",
                     "arguments": {"room": "kitchen", "on": True}}
    assert music["name"] == "play_music" and not music["ok"]
    assert len(music["result"]) == 2000  # a long result is not kept whole
    assert turn["kept"] == ""  # the reply was said as it was given
    assert 0 <= turn["stt_ms"] <= turn["first_audio_ms"] <= turn["total_ms"]
    # Done a quarter of a second after it was heard, as the light took that long.
    assert turn["done_ms"] == pytest.approx(turn["stt_ms"] + 250)
    assert state["home"] == {"description": "Kitchen: ceiling, counter",
                             "notes": ["Sonos: no speakers found."], "tools": ["set_light"],
                             "rooms": []}


async def test_it_follows_a_bindle_through_a_command(shown):
    go = asyncio.Event()
    engine = _engine(FakeAssistant("Done.", go=go))
    dashboard, _ = await shown(engine)

    async def send(message):
        pass

    session = Session(engine, send, "hall", camera=True, room="Hallway",
                      wake_word="hey_hobo.tflite")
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
    await session._turn.task
    # Sent in a moment, and played for as long as it is: the bindle is still saying it.
    [bindle] = dashboard.state()["bindles"]
    assert bindle == {"name": "hall", "doing": "speaking", "light": "speaking", "camera": True,
                      "room": "Hallway", "wake_word": "hey_hobo.tflite", "saying": "Done.",
                      "connected": session.connected, "talk": {"rude": False, "messages": 2}}
    assert time.time() - 5 < session.connected <= time.time()  # up since it connected
    session.speaker.quiet_at = time.monotonic()  # ...and has now played it out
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
                     Timer(due=1000.0, bindle="kitchen", name="pasta", length=600),
                     Timer(due=3000.0, bindle="bedroom", days=[0, 1, 2, 3, 4]),
                     Timer(due=5000.0, bindle="bedroom", name="wake up", kind="alarm"),
                     # Kept from before a timer's name lost the word "timer".
                     Timer(due=6000.0, bindle="bedroom", name="Kitchen timer", length=300)]
    dashboard, _ = await shown(_engine(FakeAssistant(""), timers=timers))
    timers.timers.append(Timer(due=4000.0, bindle="hall", command="turn off the lights"))
    assert dashboard.state()["timers"] == [
        # A named timer by its name alone too: "pasta timer" beside the icon said it twice.
        {"label": "pasta", "kind": "timer", "again": "", "length": 600, "due": 1000.0,
         "bindle": "kitchen", "command": "", "says": "Your pasta timer is done."},
        {"label": "call mom", "kind": "reminder", "again": "", "length": 0,
         "due": 2000.0, "bindle": "hall", "command": "", "says": "Reminder: call mom."},
        {"label": "alarm", "kind": "alarm", "again": "on weekdays", "length": 0, "due": 3000.0,
         "bindle": "bedroom", "command": "", "says": "This is your alarm."},
        {"label": "'turn off the lights'", "kind": "command", "again": "", "length": 0,
         "due": 4000.0, "bindle": "hall", "command": "turn off the lights", "says": ""},
        # Its name alone, beside its icon: "wake up alarm" added a word the user did not.
        {"label": "wake up", "kind": "alarm", "again": "", "length": 0, "due": 5000.0,
         "bindle": "bedroom", "command": "", "says": "This is your wake up alarm."},
        {"label": "Kitchen", "kind": "timer", "again": "", "length": 300, "due": 6000.0,
         "bindle": "bedroom", "command": "", "says": "Your Kitchen timer is done."}]


async def test_it_shows_each_rooms_lights_and_what_its_speaker_plays():
    home, _ = fake_home()
    home.music.speakers[0].state = "PLAYING"
    home.music.speakers[0].volume = 35
    dashboard = Dashboard(_engine(FakeAssistant("")), home, 0)
    try:
        # The lights at once; the speakers are asked in the background meanwhile.
        rooms = {r["name"]: r for r in dashboard.state()["home"]["rooms"]}
        kitchen = rooms["Kitchen"]
        assert kitchen["lights"] and kitchen["lights"][0].keys() == {"name", "on", "brightness"}
        assert kitchen["music"] is None
        await dashboard._asking
        rooms = {r["name"]: r for r in dashboard.state()["home"]["rooms"]}
        playing = home.music.speakers[0].player_name
        assert rooms[playing]["music"] == {
            "room": playing, "state": "playing", "volume": 35, "with": [],
            "title": "Blue in Green", "artist": "Miles Davis"}
        # A room of lights and the speaker of the same name are one room.
        assert len(rooms) == len({r.casefold() for r in rooms})
        assert rooms["Living Room"]["lights"]
        assert rooms["Living Room"]["music"]["state"] == "stopped"
        # They are not asked again at once, however often the page asks.
        asked = dashboard._asking
        dashboard.state()
        assert dashboard._asking is asked
    finally:
        await dashboard.close()


async def test_the_calendar_is_its_copy_of_the_coming_week():
    home, _ = fake_home()
    dashboard = Dashboard(_engine(FakeAssistant("")), home, 0)
    try:
        assert dashboard.state()["calendar"] == {"events": [], "read": 0.0, "failed": ""}
        await home.calendar.refresh()
        calendar = dashboard.state()["calendar"]
        assert calendar["read"] and not calendar["failed"]
        dentist = next(e for e in calendar["events"] if e["title"] == "Dentist")
        assert dentist["place"] == "Main Street 12" and dentist["end"] - dentist["start"] == 3600
        home.calendar = None  # without [icloud]
        assert dashboard.state()["calendar"] is None
    finally:
        await dashboard.close()


async def test_a_speaker_that_does_not_answer_does_not_hide_the_rest():
    home, _ = fake_home()

    def away():
        raise OSError("timed out")

    home.music.speakers[0].get_current_transport_info = away
    dashboard = Dashboard(_engine(FakeAssistant("")), home, 0)
    try:
        dashboard.state()
        await dashboard._asking
        states = {r["name"]: r["music"]["state"] for r in dashboard.state()["home"]["rooms"]
                  if r["music"]}
        assert states == {"Bedroom": "not answering", "Kitchen": "playing",
                          "Living Room": "stopped"}
    finally:
        await dashboard.close()


async def _message(stream):
    """The next message of a stream of server-sent events."""
    while True:
        line = await asyncio.wait_for(stream.readline(), 2)
        assert line, "the stream ended"
        if line.startswith(b"data: "):
            message = json.loads(line[6:])
            # Written as `json.dumps` writes it, as when the stream wrote it whole: it is put
            # together from the JSON of each part, made once for all pages.
            assert line[6:].decode().rstrip("\n") == json.dumps(message)
            return message


async def test_a_page_is_sent_everything_once_and_then_what_changes(shown, monkeypatch):
    monkeypatch.setattr("hobo.dashboard.EVENTS_EVERY_S", 0.01)
    engine = _engine(FakeAssistant("Okay."))
    dashboard, url = await shown(engine)
    async with aiohttp.ClientSession() as http, http.get(url + "/events") as answer:
        assert answer.status == 200
        assert answer.headers["Content-Type"] == "text/event-stream"
        assert "default-src 'none'" in answer.headers["Content-Security-Policy"]
        first = await _message(answer.content)
        whole = dashboard.state()
        assert first.keys() == whole.keys() and first["bindles"] == []
        assert first["log"] == whole["log"]

        # Nothing changes, nothing is sent; then a line in the log, and only that.
        logging.getLogger("hobo.somewhere").warning("the bridge is away")
        second = await _message(answer.content)
        assert second.keys() == {"log", "now"}
        assert [line["said"] for line in second["log"]] == ["the bridge is away"]

        # A bindle connects: the bindles, and not the log again.
        async def send(message):
            pass

        engine.sessions["hall"] = Session(engine, send, "hall")
        third = await _message(answer.content)
        assert third.keys() == {"bindles", "now"} and third["bindles"][0]["name"] == "hall"

        # Quiet for long, a line still comes: Hobo is there.
        monkeypatch.setattr("hobo.dashboard.QUIET_S", 0.05)
        assert (await _message(answer.content)).keys() == {"now"}


async def test_an_open_page_does_not_keep_hobo_from_stopping(shown, monkeypatch):
    monkeypatch.setattr("hobo.dashboard.EVENTS_EVERY_S", 0.01)
    dashboard, url = await shown(_engine(FakeAssistant("")))
    async with aiohttp.ClientSession() as http, http.get(url + "/events") as answer:
        await _message(answer.content)
        assert len(dashboard._streams) == 1
        await asyncio.wait_for(dashboard.close(), 2)
        assert not dashboard._streams
        assert b"data" not in await answer.content.read()  # ended


async def test_a_page_that_leaves_is_no_longer_sent_to(shown, monkeypatch):
    monkeypatch.setattr("hobo.dashboard.EVENTS_EVERY_S", 0.01)
    dashboard, url = await shown(_engine(FakeAssistant("")))
    async with aiohttp.ClientSession() as http, http.get(url + "/events") as answer:
        await _message(answer.content)
    for _ in range(100):
        if not dashboard._streams:
            break
        await asyncio.sleep(0.01)
    assert not dashboard._streams


async def _until(done, seconds=2.0):
    started = time.monotonic()
    while not done() and time.monotonic() - started < seconds:
        await asyncio.sleep(0.01)
    assert done()


class Calendar:
    """Stands in for the calendar's copy of the coming week, which is asked each time what
    is shown is made: it counts them. Fails while `broken`."""

    def __init__(self):
        self.asked, self.broken = 0, False

    def shown(self):
        self.asked += 1
        if self.broken:
            raise RuntimeError("the calendar broke")
        return {"events": [], "read": 0.0, "failed": ""}


async def test_what_is_shown_is_made_once_a_tick_for_all_pages_and_never_without_one(
        shown, monkeypatch):
    # Made by each page's stream for itself, it was made as many times over as there were
    # pages, on the loop the voice runs on.
    monkeypatch.setattr("hobo.dashboard.EVENTS_EVERY_S", 0.02)
    calendar = Calendar()
    dashboard, url = await shown(_engine(FakeAssistant("")), Home(calendar=calendar))
    await asyncio.sleep(0.1)
    assert calendar.asked == 0  # no page, nothing made
    async with aiohttp.ClientSession() as http:
        pages = [await http.get(url + "/events") for _ in range(3)]
        for page in pages:
            await _message(page.content)
        asked, started = calendar.asked, time.monotonic()
        await asyncio.sleep(0.3)
        # A tick is never shorter than EVENTS_EVERY_S: at most one more than fit, not three
        # times as many.
        ticks = (time.monotonic() - started) / 0.02
        assert 0 < calendar.asked - asked <= ticks + 1
        for page in pages:
            page.close()
        await _until(lambda: not dashboard._streams and dashboard._producer.done())
    asked = calendar.asked
    await asyncio.sleep(0.1)
    assert calendar.asked == asked


def test_a_turn_added_is_shown_also_once_there_are_as_many_as_are_kept():
    # The turns are made into JSON again only once another has been added: by the latest
    # turn and how many there are, as the oldest falls off when one is added to 50.
    engine = _engine(FakeAssistant(""))
    dashboard = Dashboard(engine, HOME, 0)

    def shown():
        dashboard._make()
        return [turn["heard"] for turn in json.loads(dashboard._shown["turns"][1])]

    assert shown() == []
    for n in range(engine.turns.maxlen):
        engine.turns.append({"heard": f"command {n}"})
    full = shown()
    assert full[0] == "command 49" and len(full) == 50
    assert shown() == full  # nothing added: as it was
    engine.turns.append({"heard": "command 50"})
    assert shown() == [f"command {n}" for n in range(50, 0, -1)]
    engine.turns.append({"heard": "command 50"})  # said again, a turn of its own
    assert shown()[:2] == ["command 50", "command 50"]


async def test_a_page_opened_later_is_sent_everything_and_the_others_what_changed(
        shown, monkeypatch):
    monkeypatch.setattr("hobo.dashboard.EVENTS_EVERY_S", 0.01)
    engine = _engine(FakeAssistant(""))
    dashboard, url = await shown(engine)
    async with aiohttp.ClientSession() as http, http.get(url + "/events") as first:
        whole = await _message(first.content)
        logging.getLogger("hobo.somewhere").warning("the bridge is away")
        assert (await _message(first.content)).keys() == {"log", "now"}
        async with http.get(url + "/events") as later:
            # All of it, the log from its start, though it is made for the first page too.
            again = await _message(later.content)
            assert again.keys() == whole.keys()
            assert again["log"] == dashboard.state()["log"]
            assert again["log"][-1]["said"] == "the bridge is away"

            async def send(message):
                pass

            engine.sessions["hall"] = Session(engine, send, "hall")
            for page in (first, later):
                news = await _message(page.content)
                assert news.keys() == {"bindles", "now"} and news["bindles"][0]["name"] == "hall"


async def test_what_cannot_be_made_ends_every_stream_and_is_logged_once(shown, monkeypatch,
                                                                         caplog):
    # As when a page's stream failed to make it for itself: the page opens it again.
    monkeypatch.setattr("hobo.dashboard.EVENTS_EVERY_S", 0.01)
    calendar = Calendar()
    _, url = await shown(_engine(FakeAssistant("")), Home(calendar=calendar))
    async with aiohttp.ClientSession() as http, \
            http.get(url + "/events") as one, http.get(url + "/events") as other:
        for page in (one, other):
            await _message(page.content)
        calendar.broken = True
        for page in (one, other):
            await asyncio.wait_for(page.content.read(), 2)
            assert page.content.at_eof()  # ended
        assert caplog.text.count("dashboard: what it shows could not be made") == 1
        calendar.broken = False
        async with http.get(url + "/events") as opened_again:
            assert "calendar" in await _message(opened_again.content)


async def test_a_page_that_takes_in_nothing_holds_up_no_other_and_is_let_go_of(
        shown, monkeypatch, caplog):
    # A phone gone from the Wi-Fi without a word: it is written to, and reads nothing.
    monkeypatch.setattr("hobo.dashboard.EVENTS_EVERY_S", 0.01)
    monkeypatch.setattr("hobo.dashboard.STUCK_S", 1.5)
    home = Home()
    dashboard, url = await shown(_engine(FakeAssistant("")), home)

    async def change():  # a large part, changed at every tick
        for n in itertools.count():
            home.description = f"{n} " + "x" * 400_000
            await asyncio.sleep(0.01)

    loop = asyncio.get_running_loop()
    stuck = socket.socket()
    stuck.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    stuck.setblocking(False)
    changing = asyncio.create_task(change())
    try:
        caplog.set_level(logging.INFO)
        await loop.sock_connect(stuck, ("127.0.0.1", dashboard.port))
        await loop.sock_sendall(stuck, b"GET /events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        port = stuck.getsockname()[1]

        def waiting():  # what is written to it and not yet sent; None once it is let go of
            for handler in dashboard._runner.server.connections:
                if handler.transport and handler.transport.get_extra_info("peername")[1] == port:
                    return handler.transport.get_write_buffer_size()
            return None

        await _until(lambda: (waiting() or 0) > 0)
        async with aiohttp.ClientSession(read_bufsize=2**20) as http, \
                http.get(url + "/events") as reading:
            seen, most = set(), 0
            while len(seen) < 10:  # changed again and again while the other took in nothing
                seen.add((await _message(reading.content)).get("home", {}).get("description"))
                most = max(most, waiting() or 0)
            # A message or two, not all it fell behind by: it is sent one at a time.
            assert most < 1_000_000
            await _until(lambda: waiting() is None and len(dashboard._streams) == 1, 5)
            assert "took in nothing for 1.5 s and is let go of" in caplog.text
            assert "home" in await _message(reading.content)
    finally:
        changing.cancel()
        stuck.close()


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


async def test_a_long_line_of_the_log_is_kept_cut(shown):
    # A line may hold what someone not let in sent, as long as a picture: 200 kept 800 MB.
    engine = _engine(FakeAssistant(""))
    dashboard, _ = await shown(engine)
    logging.getLogger("hobo.somewhere").warning("[%s] said", "x" * 4_000_000)
    said = dashboard.state()["log"][-1]["said"]
    most = dashboard_module.MOST_SAID
    assert said == "[" + "x" * (most - 1) + "..."


async def test_a_bindles_conversation_is_shown_when_asked_for(shown):
    engine = _engine(FakeAssistant("Okay."))
    _, url = await shown(engine)
    await (await _say(engine, "living room"))._turn.task
    status, _, body = await _get(url + "/conversation/living%20room")
    assert status == 200 and json.loads(body)["messages"][0]["content"] == "hello"
    status, _, body = await _get(url + "/conversation/attic")
    assert status == 404 and "hello" not in body
    status, _, body = await _get(url + "/conversation/living%20room", Host="evil.example")
    assert status == 403 and "hello" not in body


async def test_the_telegram_chat_is_shown_beside_the_bindles(shown):
    engine = _engine(FakeAssistant("Okay."))
    dashboard, url = await shown(engine)
    assert dashboard.state()["chat"] is None  # without [telegram]
    status, _, _ = await _get(url + "/conversation/telegram")
    assert status == 404
    engine.chat = Chat(NS(), 1, engine.assistant_for)
    engine.chat.trouble = "Telegram cannot be reached."
    assert dashboard.state()["chat"] == {
        "name": "telegram", "doing": "idle", "trouble": "Telegram cannot be reached.",
        "talk": {"rude": False, "messages": 2}}
    engine.chat._answering = True
    assert dashboard.state()["chat"]["doing"] == "thinking"
    # Its conversation opens as a bindle's does.
    status, _, body = await _get(url + "/conversation/telegram")
    assert status == 200 and json.loads(body)["messages"][0]["content"] == "hello"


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
    policy = headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "script-src 'self';" in policy
    assert headers["Cache-Control"] == "no-store"
    assert "http://" not in body and "https://" not in body


async def test_the_files_the_page_is_made_of_are_served(shown):
    _, url = await shown(_engine(FakeAssistant("")))
    _, _, body = await _get(url + "/")
    files = re.findall(r'(?:src|href)="\./(assets/[^"]+)"', body)
    assert any(f.endswith(".js") for f in files) and any(f.endswith(".css") for f in files)
    for file in files:
        status, headers, _ = await _get(f"{url}/{file}")
        assert status == 200 and "default-src 'none'" in headers["Content-Security-Policy"]
        assert headers["X-Content-Type-Options"] == "nosniff"
        kind = "javascript" if file.endswith(".js") else "text/css"
        assert kind in headers["Content-Type"]


async def test_the_files_the_page_is_made_of_are_kept_by_the_browser_and_the_page_is_not(
        shown):
    # Each was fetched again at every load, some 924 kB, with `no-store`. They are named by
    # what is in them, so a new build is new names in the page, which is never kept.
    _, url = await shown(_engine(FakeAssistant("")))
    _, headers, body = await _get(url + "/")
    assert headers["Cache-Control"] == "no-store"
    built = sorted(p.name for p in (dashboard_module.BUILT / "assets").iterdir())
    assert built and all(re.search(r"-[\w-]{8}\.\w+$", name) for name in built), built
    for file in re.findall(r'(?:src|href)="\./(assets/[^"]+)"', body):
        status, headers, _ = await _get(f"{url}/{file}")
        assert status == 200 and headers["Cache-Control"] == dashboard_module.KEPT_ASSET
        assert "default-src 'none'" in headers["Content-Security-Policy"]
    # Nor what is not there, or what is said for the page itself.
    status, headers, _ = await _get(url + "/assets/nothing-12345678.js")
    assert status == 404 and headers["Cache-Control"] == "no-store"
    for asked in ("/state", "/login"):
        assert (await _get(url + asked))[1]["Cache-Control"] == "no-store"


@pytest.mark.parametrize("name", ["nothing.js", "%2e%2e%2findex.html", "..%2findex.html",
                                  "..%2f..%2fdashboard.py", "..%5c..%5cdashboard.py"])
async def test_no_other_file_is_served(shown, name):
    # A slash written as %2f is one again by the time the name is looked up.
    _, url = await shown(_engine(FakeAssistant("")))
    # Sent as written: the client would otherwise tidy the path first.
    asked = URL(f"{url}/assets/{name}", encoded=True)
    async with aiohttp.ClientSession() as http, http.get(asked) as answer:
        body = await answer.text()
    assert answer.status == 404 and "<title>" not in body and "import" not in body


# The ways a page puts text in as HTML. Without regard to case: React's own is
# `dangerouslySetInnerHTML`, which "innerHTML" alone is not found in.
AS_HTML = re.compile(r"innerhtml|outerhtml|insertadjacenthtml|createcontextualfragment|"
                     r"document\.write|srcdoc", re.IGNORECASE)


def test_the_page_takes_hobo_for_lost_only_well_after_it_should_have_written():
    # The page counts a stream silent for SILENT_MS as lost and opens it anew. Hobo writes
    # at least every QUIET_S: were it to write less often, a page would keep saying Hobo
    # does not answer, and break off a stream that was fine.
    state = Path(__file__).parents[1] / "dashboard" / "src" / "lib" / "state.ts"
    silent = re.search(r"const SILENT_MS = ([\d_]+)", state.read_text(encoding="utf-8"))
    assert silent and int(silent[1].replace("_", "")) >= 2 * QUIET_S * 1000
    # Nor does Hobo let go of a page slow to take a message in before the page would have
    # given up on it: one on a poor line would be sent everything again and again.
    assert STUCK_S * 1000 > int(silent[1].replace("_", ""))


def test_what_is_shown_goes_in_as_text():
    # What is shown was said in a room or written by a model. The page's own source
    # is looked at: the components it is built with (`ui`) are not ours to word.
    for way in ("<p dangerouslySetInnerHTML={{ __html: turn.heard }} />",
                "row.innerHTML = turn.reply", "document.write(line)"):
        assert AS_HTML.search(way), way  # it would be found
    source = Path(__file__).parents[1] / "dashboard" / "src"
    ours = [p for p in source.rglob("*.ts*") if "ui" not in p.parts]
    assert ours
    for path in ours:
        assert not AS_HTML.search(path.read_text(encoding="utf-8")), path


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8767", "192.168.1.20:8767"])
async def test_a_request_under_another_name_is_refused(shown, host):
    # A page's own name pointed at 127.0.0.1 (DNS rebinding) could read the answer.
    _, url = await shown(_engine(FakeAssistant("")))
    for path in ("/", "/state", "/events"):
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


@pytest.fixture
async def secured(shown, tmp_path):
    """Starts a dashboard served beyond this machine, over TLS, and returns it with a way
    to ask it as a browser would: by default as one on another machine, which asks for
    it by the name `hobo.local`."""
    context = tls.server_context(tmp_path, ["localhost", "127.0.0.1", "hobo.local"])
    trust = ssl.create_default_context(cafile=str(tmp_path / tls.CA_FILE))

    async def start(engine):
        dashboard, _ = await shown(engine, tls=context, authority=tls.authority(tmp_path),
                                   logins=Logins(tmp_path / "logins.json"))

        async def ask(path, method="GET", cookie=None, host="hobo.local", headers=(), **more):
            headers = {"Host": f"{host}:{dashboard.port}", **dict(headers)}
            if cookie:
                headers["Cookie"] = f"{dashboard_module.COOKIE}={cookie}"
            # Cookies sent only as written here, as the browser would have kept them.
            async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as http, \
                    http.request(method, f"https://127.0.0.1:{dashboard.port}{path}",
                                 headers=headers, ssl=trust, server_hostname=host,
                                 **more) as answer:
                return answer.status, answer.headers, await answer.read()

        return dashboard, ask

    return start


async def _logged_in(ask, token="not-for-a-screen"):
    status, headers, _ = await ask("/login", "POST", json={"token": token})
    assert status == 204
    return headers["Set-Cookie"]


async def test_another_machine_sees_the_page_but_what_it_shows_only_with_the_token(secured):
    engine = _engine(FakeAssistant("Done."))
    _, ask = await secured(engine)
    await _say(engine)
    status, _, page = await ask("/")
    assert status == 200 and b"<title>Hobo</title>" in page
    script = re.search(rb'src="\./(assets/[^"]+\.js)"', page)[1].decode()
    assert (await ask("/" + script))[0] == 200
    for path in ("/state", "/events", "/conversation/kitchen", "/login"):
        status, headers, body = await ask(path)
        assert status == 401 and b"kitchen" not in body, path
        # A refusal is a page of Hobo's too, with what keeps a page of its safe.
        assert headers["Content-Security-Policy"] == dashboard_module.POLICY, path
        assert headers["X-Content-Type-Options"] == "nosniff", path


async def test_the_token_lets_a_browser_in_without_being_given_back(secured):
    engine = _engine(FakeAssistant("Done."))
    _, ask = await secured(engine)
    await _say(engine)
    cookie = await _logged_in(ask)
    assert "not-for-a-screen" not in cookie
    for flag in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/", "Max-Age=34560000"):
        assert flag in cookie, flag
    # Taken by a browser only over HTTPS, from this name: no other machine can set it.
    kept = re.match(r"__Host-hobo=([^;]+);", cookie)[1]
    assert "Domain" not in cookie
    assert (await ask("/login", cookie=kept))[0] == 204
    status, _, body = await ask("/state", cookie=kept)
    assert status == 200 and b"turn on the kitchen lights" in body
    # Another letter at its end: one the cookie, random, does not already end in.
    status, _, _ = await ask("/state", cookie=kept[:-1] + ("B" if kept[-1] == "A" else "A"))
    assert status == 401


async def test_a_wrong_token_lets_nothing_in_and_is_answered_slowly(secured, monkeypatch):
    monkeypatch.setattr("hobo.tokens.WRONG_S", 0.1)
    _, ask = await secured(_engine(FakeAssistant("")))
    for guess in ("guess", "not-for-a-screen ", "åäö"):
        started = time.monotonic()
        status, headers, _ = await ask("/login", "POST", json={"token": guess})
        assert status == 401 and "Set-Cookie" not in headers
        assert time.monotonic() - started >= 0.1
    for body in ({"word": "x"}, ["not-for-a-screen"], "not-for-a-screen"):
        assert (await ask("/login", "POST", json=body))[0] == 400
    assert (await ask("/login", "POST", json={"token": 7}))[0] == 401


async def test_the_token_is_taken_from_hobos_own_page_alone(secured):
    # A page of another site, open in a browser at home, could post guesses of the token,
    # and tell a right one by its being answered at once. A form can send JSON as text,
    # and a script anything a form can without the browser asking Hobo first.
    dashboard, ask = await secured(_engine(FakeAssistant("")))
    own = f"https://hobo.local:{dashboard.port}"
    right = {"token": "not-for-a-screen"}
    for headers, sent in [
            ({"Sec-Fetch-Site": "cross-site", "Origin": "https://example.com"}, {"json": right}),
            # Another machine of the home's, or another port of this one's.
            ({"Sec-Fetch-Site": "same-site", "Origin": "https://tv.local"}, {"json": right}),
            ({"Origin": "https://example.com"}, {"json": right}),  # an older browser
            ({"Origin": "null"}, {"json": right}),  # a sandboxed frame, or a file
            ({"Origin": f"http://hobo.local:{dashboard.port}"}, {"json": right}),
            ({}, {"data": json.dumps(right)}),  # as text, the way a form sends it
            ({}, {"data": right}),  # as a form's fields
            ({"Sec-Fetch-Site": "same-origin", "Origin": own}, {"data": json.dumps(right)})]:
        status, answer, _ = await ask("/login", "POST", headers=headers, **sent)
        assert status == 403 and "Set-Cookie" not in answer, (headers, sent)
    # As its own page sends it, in a browser that says where it comes from, in one that
    # says it by Origin alone, and from what is no browser.
    for headers in ({"Sec-Fetch-Site": "same-origin", "Origin": own}, {"Origin": own}, {}):
        status, answer, _ = await ask("/login", "POST", headers=headers, json=right)
        assert status == 204 and "Set-Cookie" in answer, headers


async def test_tokens_tried_side_by_side_are_not_looked_at_nor_kept_waiting(secured,
                                                                            monkeypatch):
    # Each would otherwise be told at once whether it was right, and wait its turn for the
    # wrong answer with all it sent kept meanwhile: any machine on the network could fill
    # Hobo's memory with them.
    monkeypatch.setattr("hobo.tokens.WRONG_S", 0.5)
    _, ask = await secured(_engine(FakeAssistant("")))
    started = time.monotonic()
    answers = await asyncio.gather(*(ask("/login", "POST", json={"token": guess})
                                     for guess in ("guess", "not-for-a-screen ", "åäö")))
    assert sorted(status for status, _, _ in answers) == [401, 429, 429]
    assert time.monotonic() - started < 1  # none waited behind another, which is 1.5 s
    assert all("Set-Cookie" not in headers for _, headers, _ in answers)
    assert (await ask("/login", "POST", json={"token": "not-for-a-screen"}))[0] == 204
    # Nor is more taken in than a token needs.
    status, _, _ = await ask("/login", "POST", json={"token": "x" * 10_000})
    assert status == 413


async def test_a_wrong_token_keeps_out_no_other_address_and_is_logged(monkeypatch, caplog,
                                                                      tmp_path):
    # Answered one at a time in all, a page anywhere that sent wrong ones kept the owner's
    # own browser out, and nothing said so.
    monkeypatch.setattr("hobo.tokens.WRONG_S", 0.2)
    dashboard = Dashboard(_engine(FakeAssistant("")), HOME, 0, tls=object(),
                          logins=Logins(tmp_path / "logins.json"))

    def login(token, address):
        async def json():
            return {"token": token}
        return dashboard._login(NS(remote=address, json=json, headers={},
                                   content_type="application/json"))

    with caplog.at_level(logging.WARNING):
        guessing = asyncio.create_task(login("guess", "10.0.0.66"))
        await asyncio.sleep(0.05)
        with pytest.raises(web.HTTPTooManyRequests):
            await login("not-for-a-screen", "10.0.0.66")
        assert (await login("not-for-a-screen", "10.0.0.7")).status == 204
        with pytest.raises(web.HTTPUnauthorized):
            await guessing
    assert "dashboard: a wrong token, from 10.0.0.66" in caplog.text


async def test_each_browser_is_let_in_by_a_cookie_of_its_own(secured, tmp_path):
    # One cookie for all, made from the token, could not be taken back from one browser
    # alone, and a short token could be found from it by trying.
    engine = _engine(FakeAssistant("Done."))
    _, ask = await secured(engine)
    phone, laptop = [re.match(r"__Host-hobo=([^;]+);", await _logged_in(ask))[1]
                     for _ in range(2)]
    assert phone != laptop
    kept = (tmp_path / "logins.json").read_text()
    assert "not-for-a-screen" not in kept and phone not in kept and laptop not in kept
    assert (tmp_path / "logins.json").stat().st_mode & 0o777 == 0o600
    # As hobo-logins does it, while Hobo runs.
    listed = Logins(tmp_path / "logins.json")
    assert [x.address for x in listed.listed()] == ["127.0.0.1"] * 2
    assert all(x.browser.startswith("Python/") for x in listed.listed())  # aiohttp's
    assert listed.forget([1]) == 1
    assert (await ask("/state", cookie=phone))[0] == 401
    assert (await ask("/state", cookie=laptop))[0] == 200
    listed.forget()
    assert (await ask("/state", cookie=laptop))[0] == 401


async def test_a_new_token_lets_no_browser_in_that_had_the_old_one(secured):
    engine = _engine(FakeAssistant("Done."))
    _, ask = await secured(engine)
    cookie = re.match(r"__Host-hobo=([^;]+);", await _logged_in(ask))[1]
    engine.cfg.server.token = "a-new-one"
    assert (await ask("/state", cookie=cookie))[0] == 401
    cookie = re.match(r"__Host-hobo=([^;]+);", await _logged_in(ask, "a-new-one"))[1]
    assert (await ask("/state", cookie=cookie))[0] == 200


async def test_logins_that_cannot_be_read_let_no_one_in(secured, tmp_path, caplog):
    _, ask = await secured(_engine(FakeAssistant("")))
    cookie = re.match(r"__Host-hobo=([^;]+);", await _logged_in(ask))[1]
    (tmp_path / "logins.json").write_text('{"logins": [{"key": ')
    with caplog.at_level(logging.WARNING):
        assert (await ask("/state", cookie=cookie))[0] == 401
    assert "logins.json cannot be read" in caplog.text
    cookie = re.match(r"__Host-hobo=([^;]+);", await _logged_in(ask))[1]
    assert (await ask("/state", cookie=cookie))[0] == 200


async def test_a_token_never_sent_keeps_no_one_else_out(secured, monkeypatch, tmp_path):
    # Its length said and the token never sent: it kept the turn for as long as it stayed
    # connected, and every other browser was told to try again later.
    monkeypatch.setattr(dashboard_module, "SENDING_S", 0.5)
    dashboard, ask = await secured(_engine(FakeAssistant("")))
    trust = ssl.create_default_context(cafile=str(tmp_path / tls.CA_FILE))
    answer, stalled = await asyncio.open_connection("127.0.0.1", dashboard.port, ssl=trust,
                                                    server_hostname="hobo.local")
    stalled.write(b"POST /login HTTP/1.1\r\nHost: hobo.local\r\nContent-Type: "
                  b"application/json\r\nContent-Length: 40\r\n\r\n{\"tok")
    await stalled.drain()
    await asyncio.sleep(0.1)
    try:
        assert (await ask("/login", "POST", json={"token": "not-for-a-screen"}))[0] == 204
        # And it is itself given up on, not kept.
        assert (await asyncio.wait_for(answer.readline(), 2)).startswith(b"HTTP/1.1 408")
    finally:
        stalled.close()


async def test_this_machine_needs_no_token_but_another_cannot_pass_for_it(secured, monkeypatch):
    _, ask = await secured(_engine(FakeAssistant("")))
    assert (await ask("/state", host="localhost"))[0] == 200
    # Another machine may send any name: it is where the request came from that counts.
    monkeypatch.setattr(dashboard_module, "_loopback", lambda address: False)
    assert (await ask("/state", host="localhost"))[0] == 401


async def test_the_certificate_to_trust_hobo_by_is_there_to_install(secured, tmp_path):
    _, ask = await secured(_engine(FakeAssistant("")))
    status, headers, body = await ask("/hobo-ca.crt")
    assert status == 200 and headers["Content-Type"] == "application/x-x509-ca-cert"
    assert body == tls.authority(tmp_path)


async def test_on_this_machine_alone_there_is_no_token_to_give(shown):
    _, url = await shown(_engine(FakeAssistant("")))
    assert (await _get(url + "/login"))[0] == 204
    assert (await _get(url + "/hobo-ca.crt"))[0] == 404
    async with aiohttp.ClientSession() as http, http.post(
            url + "/login", json={"token": "not-for-a-screen"}) as answer:
        assert answer.status == 404 and "Set-Cookie" not in answer.headers


# A piece of TypeScript: a string literal, a word, or any other character by itself.
_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|\w+|\S')
# What each of TypeScript's own types is in what Python makes JSON of.
_PRIMITIVE = {
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
    "unknown": lambda v: True,
}


def _types(source: str) -> dict:
    """The types `state.ts` declares, by name, each read into a tuple: ("union", [...]),
    ("list", each), ("object", {name: (optional, type)}), ("literal", "idle"),
    ("generic", "Record", [key, value]) or ("name", "Bindle" or "string"). Enough
    TypeScript for what the file declares."""
    source = re.sub(r"/\*.*?\*/|//[^\n]*", "", source, flags=re.DOTALL)
    tokens = _TOKEN.findall(source)
    at = 0

    def peek(ahead: int = 0) -> str:
        return tokens[at + ahead] if at + ahead < len(tokens) else ""

    def take(expected: str | None = None) -> str:
        nonlocal at
        token = tokens[at]
        assert expected is None or token == expected, f"{expected} expected, not {token}"
        at += 1
        return token

    def union():
        if peek() == "|":
            take()
        parts = [listed()]
        while peek() == "|":
            take()
            parts.append(listed())
        return parts[0] if len(parts) == 1 else ("union", parts)

    def listed():
        kind = one()
        while peek() == "[" and peek(1) == "]":
            take(), take()
            kind = ("list", kind)
        return kind

    def one():
        token = take()
        if token == "{":
            fields = {}
            while peek() != "}":
                name = take()
                optional = peek() == "?"
                if optional:
                    take()
                take(":")
                fields[name] = (optional, union())
                if peek() in (";", ","):
                    take()
            take("}")
            return ("object", fields)
        if token == "(":
            kind = union()
            take(")")
            return kind
        if token.startswith('"'):
            return ("literal", json.loads(token))
        if peek() == "<":
            take()
            arguments = [union()]
            while peek() == ",":
                take()
                arguments.append(union())
            take(">")
            return ("generic", token, arguments)
        return ("name", token)

    declared = {}
    while at < len(tokens):
        if tokens[at:at + 2] == ["export", "type"] and peek(3) == "=":
            name = tokens[at + 2]
            at += 4
            declared[name] = union()
        else:
            at += 1
    return declared


def _misfit(value, kind, types: dict, where: str) -> str | None:
    """Why `value`, as Hobo sends it, is not of the TypeScript type `kind`; None if it is."""
    match kind:
        case ("union", parts):
            why = [_misfit(value, part, types, where) for part in parts]
            return None if None in why else "; or ".join(w for w in why if w)
        case ("list", each):
            if not isinstance(value, list):
                return f"{where} is {value!r}, not a list"
            return next((w for n, item in enumerate(value)
                         if (w := _misfit(item, each, types, f"{where}[{n}]"))), None)
        case ("object", fields):
            if not isinstance(value, dict):
                return f"{where} is {value!r}, not an object"
            required = {k for k, (optional, _) in fields.items() if not optional}
            if not required <= value.keys() <= fields.keys():
                return f"{where}: Hobo sends {sorted(value)}, state.ts has {sorted(fields)}"
            return next((w for name, (_, field) in fields.items() if name in value
                         and (w := _misfit(value[name], field, types, f"{where}.{name}"))),
                        None)
        case ("literal", said):
            return None if value == said else f"{where} is {value!r}, not {said!r}"
        case ("generic", "Record", [_, each]):
            if not isinstance(value, dict):
                return f"{where} is {value!r}, not an object"
            return next((w for key, item in value.items()
                         if (w := _misfit(item, each, types, f"{where}.{key}"))), None)
        case ("name", name) if name in _PRIMITIVE:
            return None if _PRIMITIVE[name](value) else f"{where} is {value!r}, not a {name}"
        case ("name", name):
            return _misfit(value, types[name], types, where)
    raise AssertionError(f"{where}: no TypeScript of this test's for {kind}")


def _same(what: str, sent, kind: str, types: dict) -> None:
    """`sent`, made JSON of as Hobo sends it, is of the type `state.ts` calls `kind`: the
    fields it says, each of its type, in every object and list in it."""
    why = _misfit(json.loads(json.dumps(sent)), types[kind], types, what)
    assert why is None, why


def test_the_types_of_the_page_are_read_whole():
    # A type this test reads wrong would let anything through, or nothing.
    types = _types((Path(__file__).parents[1] / "dashboard/src/lib/state.ts").read_text())
    assert types["Doing"] == ("union", [("literal", d) for d in
                                        ("idle", "listening", "thinking", "speaking", "held")])
    timer = types["Timer"][1]
    assert timer["kind"][1] == ("union", [("literal", k) for k in
                                          ("timer", "alarm", "reminder", "command")])
    assert timer["due"] == (False, ("name", "number"))
    assert types["Bindle"][1]["connected"] == (True, ("name", "number"))
    assert types["State"][1]["chat"] == (True, ("union", [("name", "Chat"), ("name", "null")]))
    assert types["Call"][1]["arguments"] == (
        False, ("generic", "Record", [("name", "string"), ("name", "unknown")]))
    assert types["Room"][1]["lights"] == (False, ("list", ("name", "Light")))
    pieces = types["Transcript"][1]["messages"][1]
    assert pieces[0] == "list" and pieces[1][1]["calls"][1][0] == "list"
    # And what it finds wrong: a number sent as text, a name it does not know.
    assert _misfit({"n": "1"}, ("object", {"n": (False, ("name", "number"))}), types, "x")
    assert _misfit("busy", types["Doing"], types, "x")


async def test_what_hobo_sends_is_what_the_page_reads():
    # src/lib/state.ts mirrors `Dashboard.state`: a field added to one and not the other
    # is never shown, or shown as missing, and no type check sees it. Nor one sent as
    # another type than it says: a number as text, a null where it has none.
    page = Path(__file__).parents[1] / "dashboard/src/lib/state.ts"
    types = _types(page.read_text())
    home, _ = fake_home()
    home.music.speakers[0].state = "PLAYING"
    timers = Timers()
    timers.timers = [Timer(due=1000.0, bindle="kitchen", name="pasta", length=600)]
    engine = _engine(FakeAssistant("Done.", [ToolCall("set_light", {}, "ok", True, took=0.1)]),
                     timers=timers)
    dashboard = Dashboard(engine, home, 0, known=lambda: ["attic"])
    Door(engine.cfg.server, lambda: {"attic": "its own"}, engine.turned_away).lets_in(
        "attic", "a guess", "10.0.0.66")
    engine.chat = Chat(NS(), 1, engine.assistant_for)
    try:
        session = await _say(engine)
        await session._turn.task
        # And one from the Telegram chat, which says what a bindle's leaves out.
        engine.turns.append(kept_turn("telegram", "hi", Answer(reply="Hello."), stt_ms=0.0,
                                      first_audio_ms=None, total_ms=5.0, chat=True))
        dashboard.recent.handle(logging.makeLogRecord(
            {"msg": "a line for the log", "levelno": logging.WARNING, "levelname": "WARNING",
             "name": "hobo"}))
        await home.calendar.refresh()
        dashboard.state()  # which has the speakers asked what they play
        await dashboard._asking
        state = dashboard.state()
    finally:
        await dashboard.close()
    # All of it, each part, list and object in it, but the bindles' conversations, which
    # are the stand-in's here: Talk is the real assistant's, below.
    _same("State", state, "State", {**types, "Talk": ("name", "unknown")})
    # With something in each list and part, so that the types of what is in them were
    # looked at too.
    assert all(state[part] for part in ("llm", "home", "calendar", "chat", "bindles", "away",
                                        "turns", "timers", "log"))
    assert state["calendar"]["events"] and state["away"][0]["refused"]
    assert any(t["tools"] for t in state["turns"]) and any(t.get("chat") for t in state["turns"])
    rooms = state["home"]["rooms"]
    assert any(r["lights"] for r in rooms) and any(r["music"] for r in rooms)
    # The conversation's figures come from the assistant itself, not the stand-in here.
    real = Assistant(LLMConfig(model="m"), home.tools, home.description, client=NS())
    _same("Talk", real.status(), "Talk", types)
    # With a message of each kind in it, and a call, so that their fields are compared.
    real.history.append({"role": "user", "content": "turn on the lights"})
    real._keep_calls("", [{"id": "c", "name": "set_light", "arguments": "{}", "result": "ok"}])
    transcript = real.transcript()
    assert [m["role"] for m in transcript["messages"]] == ["user", "assistant", "tool"]
    assert transcript["messages"][1]["calls"]
    _same("Transcript", transcript, "Transcript", types)


async def test_bindles_with_a_token_of_their_own_are_shown_when_not_connected(monkeypatch):
    # Offline, and with the last hello as one that was turned away for a wrong token, from
    # where and when. Not as the bindle turned away, red: anyone on the network may say
    # hello as it, and a board that was is shown so by its own lights.
    engine = _engine(FakeAssistant("Done."))
    known = ["kitchen", "attic", "hall"]
    dashboard = Dashboard(engine, HOME, 0, known=lambda: known)
    try:
        await _say(engine, "kitchen")
        door = Door(engine.cfg.server, lambda: {"hall": "the hall's"}, engine.turned_away)
        assert not door.lets_in("hall", "a guess", "10.0.0.66")
        assert dashboard.state()["away"] == [
            {"name": "attic", "light": "offline", "refused": None},
            {"name": "hall", "light": "offline", "refused": {
                "address": "10.0.0.66", "at": pytest.approx(time.time(), abs=5), "times": 1}}]
        # secrets.toml is read again a few seconds later, not at every look.
        known.append("bedroom")
        assert "bedroom" not in str(dashboard.state()["away"])
        monkeypatch.setattr(dashboard, "_known_at", 0.0)
        assert {"name": "bedroom", "light": "offline", "refused": None} in dashboard.state()[
            "away"]
    finally:
        await dashboard.close()


def test_a_bindles_lights_on_the_page_are_its_lights_on_a_board():
    # The page's ring and a board's are one: the same names, from Hobo for every bindle.
    root = Path(__file__).parents[3]
    board = (root / "firmware/main/lights.c").read_text()
    names = re.findall(r'"(\w+)"', re.search(r"NAMES\[\] = \{(.*?)\};", board, re.DOTALL)[1])
    page = (root / "packages/hobo/dashboard/src/lib/state.ts").read_text()
    union = re.search(r"export type BindleLight =(.*?)\n\n", page, re.DOTALL)[1]
    assert re.findall(r'"(\w+)"', union) == names
