"""The calendar: days in words, iCalendar, CalDAV as iCloud speaks it, and the tools over a
pretend iCloud."""

import asyncio
import os
import threading
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from hobo.config import ICloudConfig
from hobo.day_words import day_said
from hobo.fakes import FakeICloud
from hobo.tools import calendars
from hobo.tools.base import ToolError, utterance
from hobo.tools.calendars import (
    CalDAVError,
    Calendar,
    Calendars,
    Event,
    ICloud,
    LoginRefused,
    as_ics,
    parse_events,
)

MONDAY = date(2026, 12, 21)
NOW = datetime(2026, 12, 21, 9, 30)  # a Monday, during the dentist


@pytest.mark.parametrize("day, said, expected", [
    ("today", "", (MONDAY, None)),
    ("", "", (MONDAY, None)),
    ("tomorrow", "", (date(2026, 12, 22), None)),
    ("day after tomorrow", "", (date(2026, 12, 23), None)),
    ("friday", "", (date(2026, 12, 25), None)),
    ("Fri", "", (date(2026, 12, 25), None)),
    ("monday", "", (MONDAY, None)),  # today: it is Monday
    ("next monday", "", (date(2026, 12, 28), None)),
    ("2026-12-26", "", (date(2026, 12, 26), None)),
    ("2026-12-26T12:00", "", (date(2026, 12, 26), None)),
    ("the 3rd", "", (date(2027, 1, 3), None)),  # this month's has gone by
    ("the 28th", "", (date(2026, 12, 28), None)),
    ("3 January", "", (date(2027, 1, 3), None)),
    ("January 3rd 2027", "", (date(2027, 1, 3), None)),
    ("Saturday 2 January", "", (date(2027, 1, 2), None)),  # the date, not the coming Saturday
    ("this week", "", (MONDAY, 7)),
    ("next week", "", (date(2026, 12, 28), 7)),
    ("weekend", "", (date(2026, 12, 26), 2)),
    ("friday", "what's on friday next week", (date(2027, 1, 1), None)),
    # Gone by: it was the coming one.
    ("last friday", "", (date(2026, 12, 18), None)),
    ("last monday", "", (date(2026, 12, 14), None)),  # not today, though it is Monday
    ("friday", "what was on friday last week", (date(2026, 12, 18), None)),
    ("last week", "", (date(2026, 12, 14), 7)),
    ("last weekend", "", (date(2026, 12, 19), 2)),
])
def test_a_day_in_words(day, said, expected):
    assert day_said(day, NOW, said) == expected


@pytest.mark.parametrize("day, said, expected", [
    # Worked out by the model from the year it learnt in: what was said wins.
    ("2024-12-27", "add lunch with Anna on Friday at 12", date(2026, 12, 25)),
    ("tomorrow", "what's on Friday", date(2026, 12, 25)),
    ("2025-01-03", "put the dentist in my calendar on the 3rd at 9", date(2027, 1, 3)),
    # Two days said: the model's, each in a call of its own.
    ("saturday", "what's on friday and saturday", date(2026, 12, 26)),
    # A date gone by, with no year said, is the next one.
    ("2024-12-26", "add it then", date(2026, 12, 26)),
    # A day gone by, said so, is not next year's.
    ("2026-12-18", "what was on last Friday", date(2026, 12, 18)),
    ("friday", "what was on last Friday", date(2026, 12, 18)),
    # A year said is kept.
    ("2025-03-01", "what was on 1 March 2025", date(2025, 3, 1)),
    ("2026-12-24", "what's on the 24th of dec", date(2026, 12, 24)),
    # A word that begins as a month's name is no month: "3 maybe" was 3 January.
    ("today", "am I free at 3 maybe", date(2026, 12, 21)),
    ("today", "remind me at 4 marching band practice", date(2026, 12, 21)),
])
def test_what_was_said_wins_over_the_model(day, said, expected):
    assert day_said(day, NOW, said)[0] == expected


@pytest.mark.parametrize("day, said, expected", [
    # As an alarm takes it: at one at night, "tomorrow" is the day they wake to.
    ("tomorrow", "", date(2026, 12, 21)),
    ("day after tomorrow", "", date(2026, 12, 22)),
    ("today", "what's on tomorrow", date(2026, 12, 21)),
    # The calendar's, as ever.
    ("today", "", date(2026, 12, 21)),
    ("yesterday", "", date(2026, 12, 20)),
])
def test_tomorrow_in_the_small_hours_is_the_day_about_to_begin(day, said, expected):
    assert day_said(day, datetime(2026, 12, 21, 1, 30), said)[0] == expected
    assert day_said("tomorrow", datetime(2026, 12, 21, 5, 0))[0] == date(2026, 12, 22)


@pytest.mark.parametrize("day, said, now, expected", [
    # The next day of that number that there is: these were refused as no day.
    ("the 30th", "", datetime(2027, 1, 31, 9), date(2027, 3, 30)),  # February has none
    ("the 29th", "", datetime(2027, 1, 30, 9), date(2027, 3, 29)),  # nor a 29th, in 2027
    ("the 29th", "", datetime(2028, 1, 30, 9), date(2028, 2, 29)),  # in a leap year it has
    ("the 31st", "", datetime(2026, 11, 5, 9), date(2026, 12, 31)),  # November has none
    ("the 30th", "", datetime(2027, 1, 5, 9), date(2027, 1, 30)),
    ("tomorrow", "what's on the 30th", datetime(2027, 1, 31, 9), date(2027, 3, 30)),
    # The 29th of February, gone by or not in this year, is the next one there is. A year
    # on from a leap day is no date: the model's 2024-02-29 raised.
    ("2024-02-29", "", datetime(2027, 3, 1, 9), date(2028, 2, 29)),
    ("29 February", "", datetime(2027, 1, 10, 9), date(2028, 2, 29)),
    ("29 February", "", datetime(2028, 3, 1, 9), date(2032, 2, 29)),
    ("2028-02-29", "", datetime(2028, 2, 1, 9), date(2028, 2, 29)),
])
def test_a_day_that_some_months_or_years_have_not_is_the_next_there_is(day, said, now,
                                                                       expected):
    assert day_said(day, now, said)[0] == expected


# A date that is none, with its year or in any year, is no day either.
@pytest.mark.parametrize("day", ["banana", "31 April", "29 February 2027", "2027-02-29"])
def test_a_day_that_is_none_is_said(day):
    with pytest.raises(ToolError, match=f"'{day}' is not a day"):
        day_said(day, NOW)


ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VTIMEZONE
TZID:Asia/Tokyo
BEGIN:STANDARD
DTSTART:19700101T000000
TZOFFSETFROM:+0900
TZOFFSETTO:+0900
END:STANDARD
END:VTIMEZONE
BEGIN:VEVENT
UID:a
DTSTART;TZID=Asia/Tokyo:20261222T180000
DTEND;TZID=Asia/Tokyo:20261222T190000
SUMMARY:Call with Tokyo
LOCATION:Online
DESCRIPTION:The agenda\\, as sent
END:VEVENT
BEGIN:VEVENT
UID:b
DTSTART;VALUE=DATE:20261223
SUMMARY:Anna's birthday
END:VEVENT
BEGIN:VEVENT
UID:c
DTSTART:20261201T170000Z
DURATION:PT1H30M
RRULE:FREQ=WEEKLY
EXDATE:20261229T170000Z
SUMMARY:Football
ATTENDEE;CN=Bob:mailto:bob@example.com
ATTENDEE:mailto:eve@example.com
END:VEVENT
BEGIN:VEVENT
UID:d
DTSTART:20261224T120000
SUMMARY:Lunch
END:VEVENT
BEGIN:VEVENT
UID:e
DTSTART:20261224T150000Z
SUMMARY:Called off
STATUS:CANCELLED
END:VEVENT
END:VCALENDAR
"""


@pytest.fixture
def in_stockholm():
    """This process's time zone, Stockholm's for the test and as it was after it."""
    was = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Stockholm"
    time.tzset()
    yield
    if was is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = was
    time.tzset()


def test_icalendar_is_read_in_local_time(in_stockholm):
    start = datetime(2026, 12, 21)
    events = parse_events(ICS, "Home", start, start + timedelta(days=14))
    by_title = {e.title: e for e in events}
    assert sorted(by_title) == ["Anna's birthday", "Call with Tokyo", "Football", "Lunch"]
    tokyo = by_title["Call with Tokyo"]
    assert (tokyo.start, tokyo.end) == (datetime(2026, 12, 22, 10), datetime(2026, 12, 22, 11))
    assert (tokyo.place, tokyo.notes, tokyo.calendar) == ("Online", "The agenda, as sent", "Home")
    birthday = by_title["Anna's birthday"]
    assert birthday.all_day and (birthday.start, birthday.end) == (
        datetime(2026, 12, 23), datetime(2026, 12, 24))
    # Once a week, but not on the 29th; an hour and a half long.
    football = [e for e in events if e.title == "Football"]
    assert [e.start for e in football] == [datetime(2026, 12, 22, 18)]
    assert football[0].end == datetime(2026, 12, 22, 19, 30)
    assert football[0].attendees == ["Bob", "eve@example.com"]
    assert by_title["Lunch"].start == datetime(2026, 12, 24, 12)  # no zone: as written


def test_an_event_added_reads_back_the_same():
    start = datetime(2026, 12, 25, 12)
    written = as_ics(Event("Lunch with Anna", start, start + timedelta(hours=1)), "x@hobo")
    [event] = parse_events(written, "Home", datetime(2026, 12, 25), datetime(2026, 12, 26))
    assert (event.title, event.start, event.end) == ("Lunch with Anna", start,
                                                     start + timedelta(hours=1))
    day = datetime(2026, 12, 25)
    written = as_ics(Event("Holiday", day, day + timedelta(days=1), all_day=True), "y@hobo")
    assert "DTSTART;VALUE=DATE:20261225" in written


class Answer:
    def __init__(self, status: int, body: str = "", location: str = "") -> None:
        self.status_code = status
        self.content = body.encode()
        self.headers = {"location": location} if location else {}

    def close(self) -> None:
        pass


def _multistatus(*responses: str) -> str:
    return ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" '
            'xmlns:c="urn:ietf:params:xml:ns:caldav">' + "".join(responses)
            + "</d:multistatus>")


def _response(href: str, props: str, missing: str = "") -> str:
    found = f"<d:propstat><d:prop>{props}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
    gone = (f"<d:propstat><d:prop>{missing}</d:prop><d:status>HTTP/1.1 404 Not Found"
            "</d:status></d:propstat>") if missing else ""
    return f"<d:response><d:href>{href}</d:href>{found}{gone}</d:response>"


class ICloudServer:
    """iCloud's CalDAV as it answers, noting each request, or otherwise where `answers`
    says, by the method and the address."""

    def __init__(self) -> None:
        self.asked: list[tuple] = []
        self.refuse = False
        self.answers: dict[tuple[str, str], Answer] = {}

    def __call__(self, method, url, data=b"", headers=None, auth=None, allow_redirects=True,
                 **_):
        # `ICloud` follows redirects itself, and sees where each leads (`_ask`).
        assert allow_redirects is False, "requests would follow a redirect itself"
        self.asked.append((method, url, headers, auth, data.decode()))
        if self.refuse:
            return Answer(401)
        if (method, url) in self.answers:
            return self.answers[method, url]
        if (method, url) == ("PROPFIND", "https://caldav.icloud.com/"):
            return Answer(207, _multistatus(_response(
                "/", "<d:current-user-principal><d:href>/123/principal/</d:href>"
                     "</d:current-user-principal>")))
        if (method, url) == ("PROPFIND", "https://caldav.icloud.com/123/principal/"):
            return Answer(301, location="https://p01-caldav.icloud.com/123/principal/")
        if (method, url) == ("PROPFIND", "https://p01-caldav.icloud.com/123/principal/"):
            return Answer(207, _multistatus(_response(
                "/123/principal/", "<c:calendar-home-set><d:href>"
                                   "https://p01-caldav.icloud.com:443/123/calendars/</d:href>"
                                   "</c:calendar-home-set>")))
        if (method, url) == ("PROPFIND", "https://p01-caldav.icloud.com:443/123/calendars/"):
            return Answer(207, _multistatus(
                _response("/123/calendars/", "<d:resourcetype><d:collection/></d:resourcetype>"),
                _response("/123/calendars/home/",
                          "<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
                          "<d:displayname>Home</d:displayname><c:supported-calendar-component-set>"
                          '<c:comp name="VEVENT"/></c:supported-calendar-component-set>'),
                _response("/123/calendars/tasks",
                          "<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
                          "<d:displayname>Reminders</d:displayname>"
                          '<c:supported-calendar-component-set><c:comp name="VTODO"/>'
                          "</c:supported-calendar-component-set>"),
                _response("/123/calendars/work/",
                          "<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>",
                          missing="<d:displayname/>"),
            ))
        if method == "REPORT":
            return Answer(207, _multistatus(_response(
                "/123/calendars/home/a.ics", "<c:calendar-data>"
                + ICS.replace("&", "&amp;").replace("<", "&lt;") + "</c:calendar-data>")))
        if method == "PUT":
            return Answer(201)
        return Answer(404)


def test_icloud_is_asked_as_caldav_says():
    server = ICloudServer()
    icloud = ICloud("me@example.com", "app-password", request=server)
    found = icloud.calendars()
    # Not the reminders, nor the home of them all; one with no name goes by its address.
    assert found == [Calendar("Home", "https://p01-caldav.icloud.com:443/123/calendars/home/"),
                     Calendar("work", "https://p01-caldav.icloud.com:443/123/calendars/work/")]
    # The password with every request, the one after a redirect to another host too.
    assert {auth for *_, auth, _ in server.asked} == {("me@example.com", "app-password")}
    start = datetime(2026, 12, 21)
    events = icloud.read(found[0], start, start + timedelta(days=7))
    assert "Football" in {e.title for e in events}
    method, url, headers, _, body = server.asked[-1]
    assert (method, url, headers["Depth"]) == ("REPORT", found[0].url, "1")
    assert 'comp-filter name="VEVENT"' in body and "<c:time-range start=" in body
    assert icloud.add(found[0], Event("Lunch", start, start + timedelta(hours=1)), "a@hobo")
    method, url, headers, _, body = server.asked[-1]
    assert method == "PUT" and url == found[0].url + "a@hobo.ics"
    assert headers["If-None-Match"] == "*" and "SUMMARY:Lunch" in body
    # One of that uid there already: an add that took too long reached it all the same.
    server.answers["PUT", url] = Answer(412)
    assert icloud.add(found[0], Event("Lunch", start, start + timedelta(hours=1)),
                      "a@hobo") is False


@pytest.mark.parametrize("answer", [
    # A redirect to http://, and an address in an answer that is one.
    Answer(301, location="http://p01-caldav.icloud.com/123/principal/"),
    Answer(207, _multistatus(_response(
        "/123/principal/", "<c:calendar-home-set><d:href>http://p01-caldav.icloud.com/123/"
                           "calendars/</d:href></c:calendar-home-set>"))),
])
def test_the_password_is_sent_over_https_alone(answer):
    server = ICloudServer()
    server.answers["PROPFIND", "https://caldav.icloud.com/123/principal/"] = answer
    with pytest.raises(CalDAVError, match="over https alone"):
        ICloud("me@example.com", "app-password", request=server).calendars()
    assert [url for _, url, *_ in server.asked] == [
        "https://caldav.icloud.com/", "https://caldav.icloud.com/123/principal/"]


def test_a_refused_login_is_its_own_failure():
    server = ICloudServer()
    server.refuse = True
    with pytest.raises(LoginRefused):
        ICloud("me@example.com", "wrong", request=server).calendars()
    assert "app-specific password" in calendars.trouble(LoginRefused())


@pytest.fixture
def icloud():
    return FakeICloud(now=NOW)


def _calendar(icloud, **settings) -> Calendars:
    return Calendars(icloud, ICloudConfig(**settings), now=lambda: NOW)


async def test_a_day_is_listed_with_times_and_titles(icloud):
    said = await _calendar(icloud).calendar_events(day="today")
    assert said.startswith(calendars.HEADING)
    assert "Monday 21 December (today): 09:00 to 10:00 Dentist (now); 09:00 to 10:00 Video call " \
           "with Sam (now)." in said
    # Where and why are for an event asked about, not for everyone in the room to hear.
    assert "Main Street" not in said and "insurance" not in said


async def test_several_days_say_which_are_empty(icloud):
    said = await _calendar(icloud).calendar_events(day="tomorrow", days=4)
    assert "Tuesday 22 December (tomorrow): 12:00 to 13:00 Lunch with Anna." in said
    assert "Wednesday 23 December: all day Anna's birthday." in said
    assert ("Thursday 24 December: 18:30 to 19:30 Football practice; 19:00 to 22:00 Dinner "
            "at Bob's." in said)
    assert "Friday" not in said and said.endswith("Nothing on the other days.")
    said = await _calendar(icloud).calendar_events(day="2027-01-10")
    assert said.startswith("Nothing in the calendar on Sunday 10 January 2027.")


async def test_days_with_nothing_to_come_say_what_is_next(icloud):
    # "What's next on my calendar" was told only that today had nothing.
    said = await _calendar(icloud).calendar_events(day="friday")
    assert said == ("Nothing in the calendar on Friday 25 December.\n"
                    f"{calendars.HEADING}\n"
                    "The next: Thursday 31 December: 18:30 to 19:30 Football practice.")
    # Late in the day, with today's over: tomorrow's.
    late = Calendars(icloud, ICloudConfig(), now=lambda: datetime(2026, 12, 21, 23, 0))
    said = await late.calendar_events(day="today")
    assert said.startswith(calendars.HEADING) and "09:00 to 10:00 Dentist" in said
    assert said.endswith("The next: Tuesday 22 December (tomorrow): 12:00 to 13:00 Lunch "
                         "with Anna.")
    # With something still to come, that is the answer.
    said = await _calendar(icloud).calendar_events(day="today")
    assert "The next" not in said
    # And a day gone by is not followed by what is next.
    said = await _calendar(icloud).calendar_events(day="2026-12-20")
    assert "The next" not in said


async def test_an_event_found_by_its_title_comes_with_its_details(icloud):
    said = await _calendar(icloud).calendar_events(find="dentist appointment")
    assert "Monday 21 December (today), 09:00 to 10:00: Dentist, at Main Street 12. Notes: " \
           "Bring the insurance card." in said
    said = await _calendar(icloud).calendar_events(find="football")
    assert said.count("Football practice") == 5 and "And 8 more like it." in said
    said = await _calendar(icloud).calendar_events(find="dinner with bob")
    assert "Dinner at Bob's" in said and "With Bob." in said
    said = await _calendar(icloud).calendar_events(find="haircut")
    assert said == "Nothing like 'haircut' is in the calendar in the coming 90 days."


async def test_only_the_calendars_chosen_are_read(icloud):
    said = await _calendar(icloud, calendars=["home"]).calendar_events(day="today", days=4)
    assert "Dentist" in said and "Anna's birthday" not in said and "Football" not in said


class Failing(FakeICloud):
    def __init__(self, failing: set[str]) -> None:
        super().__init__(now=NOW)
        self.failing = failing
        self.reads = 0

    def read(self, calendar, start, end):
        self.reads += 1
        if calendar.name in self.failing or "*" in self.failing:
            raise ConnectionError("down")
        return super().read(calendar, start, end)


async def test_a_calendar_that_cannot_be_read_leaves_the_others():
    tools = _calendar(Failing({"Work"}))
    said = await tools.calendar_events(day="today", days=4)
    assert "Dentist" in said and "Could not read the calendar Work." in said
    with pytest.raises(ToolError, match="could not be read \\(down\\)") as refused:
        await _calendar(Failing({"*"})).calendar_events()
    assert refused.value.final


async def test_the_coming_week_is_answered_from_its_copy():
    icloud = Failing(set())
    tools = _calendar(icloud)
    await tools.refresh()
    assert tools.read_at and not tools.failed
    assert {e.title for e in tools.coming} >= {"Dentist", "Lunch with Anna", "Anna's birthday"}
    reads = icloud.reads
    assert "Lunch with Anna" in await tools.calendar_events(day="tomorrow")
    assert icloud.reads == reads  # not asked again
    await tools.calendar_events(day="2027-01-10")  # beyond the copy
    assert icloud.reads > reads
    # A failure keeps the copy, and says what went wrong.
    icloud.failing = {"*"}
    await tools.refresh()
    assert tools.coming and "could not be read" in tools.failed
    assert tools.shown()["failed"] == tools.failed


@pytest.mark.parametrize("at, said, clock, expected", [
    ("12:00", "add lunch with Anna tomorrow at 12", 24, "12:00"),
    ("19:00", "add the dentist tomorrow at 7", 24, "07:00"),  # as said, on a 24-hour clock
    ("7", "add dinner tomorrow at 7 in the evening", 24, "19:00"),
    ("1", "add lunch tomorrow at 1", 12, "13:00"),  # by day, where nothing says which
    ("9", "add the dentist tomorrow at 9", 12, "09:00"),
    ("noon", "add lunch tomorrow at noon", 24, "12:00"),
])
async def test_an_event_is_added_at_the_hour_meant(icloud, at, said, clock, expected):
    tools = Calendars(icloud, now=lambda: NOW, clock=clock)
    utterance.set(said)
    reply = await tools.add_event(title="Lunch", day="tomorrow", at=at)
    [(_, calendar, added)] = icloud.log
    assert (calendar, added["title"], added["day"], added["at"], added["minutes"]) == (
        "Home", "lunch", date(2026, 12, 22), expected, 60)
    assert f"Tuesday 22 December (tomorrow), at {expected}." in reply


async def test_an_event_without_a_time_is_all_day(icloud):
    tools = _calendar(icloud, add_to="Family")
    await tools.refresh()
    utterance.set("put Anna's party in the calendar on Saturday")
    reply = await tools.add_event(title="Anna's party", day="saturday")
    assert icloud.log[-1][1:] == ("Family", {
        "title": "anna's party", "day": date(2026, 12, 26), "all_day": True, "at": "",
        "minutes": 24 * 60})
    assert "to the calendar Family, Saturday 26 December, all day." in reply
    # In the copy at once, for the dashboard; and read anew soon.
    assert "Anna's party" in {e.title for e in tools.coming} and tools._stale


async def test_an_event_added_again_after_an_add_that_took_too_long_is_added_once(
        icloud, monkeypatch):
    # The add given up on was done by its thread all the same; the one tried again, with a
    # new uid, was a second event.
    monkeypatch.setattr(calendars, "WAIT_S", 0.05)
    slow, done = icloud.add, threading.Event()

    def late(*args):
        time.sleep(0.1)
        slow(*args)
        done.set()

    icloud.add = late
    calendar = _calendar(icloud)
    utterance.set("add lunch with Anna tomorrow at 12")
    with pytest.raises(ToolError, match="did not answer in time"):
        await calendar.add_event("Lunch with Anna", "tomorrow", "12:00")
    await asyncio.to_thread(done.wait, 2)
    icloud.add = slow
    assert (await calendar.add_event("Lunch with Anna", "tomorrow", "12:00")).startswith("OK")
    assert [e for e in icloud.log if e[0] == "add_event"] == [
        ("add_event", "Home", {"title": "lunch with anna", "day": date(2026, 12, 22),
                               "all_day": False, "at": "12:00", "minutes": 60})]
    utterance.set("")


async def test_what_went_wrong_at_a_read_is_told_and_then_that_nothing_is(icloud):
    # The home's note of a failure at startup stayed on the dashboard after it was read.
    calendar, told = _calendar(icloud), []
    calendar.on_read = told.append
    read = icloud.read
    icloud.read = lambda *args: (_ for _ in ()).throw(TimeoutError())
    await calendar.refresh()
    icloud.read = read
    await calendar.refresh()
    assert told == ["iCloud's calendar did not answer in time.", ""]


async def test_an_unknown_calendar_to_add_to_is_said(icloud):
    with pytest.raises(ToolError, match=r"no calendar called Garage.*There are: Home, Family"):
        await _calendar(icloud, add_to="Garage").add_event(title="Lunch", day="today")


async def test_the_copy_is_read_again_after_an_event_is_added(icloud, monkeypatch):
    monkeypatch.setattr(calendars, "LOOK_EVERY_S", 0.01)
    tools = _calendar(icloud)
    running = asyncio.create_task(tools.run())
    try:
        while not tools.read_at:
            await asyncio.sleep(0.01)
        first = tools.read_at
        icloud.held["Home"].append(Event("Added on the phone", NOW, NOW, "Home"))
        tools._stale = True
        while tools.read_at == first:
            await asyncio.sleep(0.01)
        assert "Added on the phone" in {e.title for e in tools.coming}
    finally:
        running.cancel()


async def test_a_copy_that_cannot_be_read_is_tried_less_often_and_read_once_it_can(
        monkeypatch):
    monkeypatch.setattr(calendars, "LOOK_EVERY_S", 0.001)
    monkeypatch.setattr(calendars, "RETRY_S", 0.05)
    icloud = Failing(set())
    clock = NS(now=NOW)
    tools = Calendars(icloud, now=lambda: clock.now)
    await tools.refresh()
    each = icloud.reads  # one for each calendar
    icloud.failing = {"*"}
    clock.now = NOW + timedelta(days=1)  # past midnight, and iCloud away
    running = asyncio.create_task(tools.run())
    try:
        await asyncio.sleep(0.3)
        # Tried at 0, 0.05 and 0.15 s: not at each of some 300 looks at the clock.
        assert 0 < icloud.reads - each <= 4 * each
        # Back, and a question answered: the new day is read at the next look, not after
        # the wait, which is an hour now.
        monkeypatch.setattr(calendars, "RETRY_S", 3600)
        icloud.failing = set()
        await tools.calendar_events(day="2027-01-10")  # beyond the copy: iCloud is asked
        async with asyncio.timeout(2):
            while tools._span[0].date() != clock.now.date():
                await asyncio.sleep(0.001)
        assert not tools.failed
    finally:
        running.cancel()
