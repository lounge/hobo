"""The information tools, against a pretend internet."""

import pytest
from brain.config import WeatherConfig
from brain.fakes import FAKE_FEEDS, fake_fetch
from brain.tools.base import ToolError
from brain.tools.info import FEED_TTL_S, LONG, Info, article_text, parse_feed, work_out

HOME = WeatherConfig(59.33, 18.07)


class Internet:
    """The pretend internet, counting what is asked of it and able to go down."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.down = False

    async def __call__(self, url: str, params: dict | None = None) -> bytes:
        self.asked.append(url)
        if self.down:
            raise ConnectionError("down")
        return await fake_fetch(url, params)


@pytest.fixture
def net():
    return Internet()


@pytest.fixture
def info(net):
    info = Info(HOME, FAKE_FEEDS, fetch=net, clock=lambda: info.time)
    info.time = 0.0
    return info


def _names(info: Info) -> list[str]:
    return [t.name for t in info.tools()]


async def test_weather_is_worded_for_speech(info):
    assert await info.get_weather("now") == (
        "Right now: 6 degrees, light drizzle, wind 3 metres per second.")
    assert await info.get_weather("tomorrow") == (
        "Tomorrow: drizzle, 2 to 7 degrees, 2 millimetres of precipitation, "
        "wind 7 metres per second at most.")
    today = await info.get_weather()
    assert today.startswith("Right now: 6 degrees") and "Today as a whole: heavy drizzle" in today


async def test_week_names_the_days_and_says_minus(info):
    lines = (await info.get_weather("week")).splitlines()
    assert len(lines) == 7
    assert lines[0].startswith("Today, Wednesday: ")
    assert lines[3] == "Saturday: light snow, minus 3 to 0 degrees, 3 millimetres of precipitation."
    assert lines[2] == "Friday: overcast, 1 to 4 degrees, 1 millimetre of precipitation."
    assert lines[5] == "Monday: partly cloudy, minus 6 to 0 degrees."


async def test_a_weekday_is_found_in_the_forecast(info):
    # The pretend forecast starts on Wednesday 16 December 2026.
    assert await info.get_weather("saturday") == (
        "Saturday: light snow, minus 3 to 0 degrees, 3 millimetres of precipitation, "
        "wind 3 metres per second at most.")
    assert (await info.get_weather("wednesday")).startswith("Today, Wednesday: heavy drizzle")


async def test_home_named_as_a_place_is_still_home(info, net):
    assert await info.get_weather("now", "home") == await info.get_weather("now")
    assert not any("geocoding" in url for url in net.asked)


async def test_weather_somewhere_else_says_where(info):
    assert (await info.get_weather("now", "paris")).startswith("In Paris, France. Right now: ")
    with pytest.raises(ToolError, match="No place called 'atlantis'") as e:
        await info.get_weather("now", "atlantis")
    assert e.value.final


async def test_unknown_when_can_be_tried_again(info):
    with pytest.raises(ToolError, match="now, today, tomorrow, week, monday") as e:
        await info.get_weather("next year")
    assert not e.value.final


def test_tools_are_offered_only_when_set_up(net):
    assert _names(Info(fetch=net)) == ["look_up", "read_more", "calculate"]
    assert _names(Info(HOME, fetch=net))[0] == "get_weather"
    assert "get_news" in _names(Info(feeds=FAKE_FEEDS, fetch=net))
    assert not WeatherConfig(latitude=59.33).configured


async def test_a_service_that_is_down_is_a_final_error(info, net):
    net.down = True
    for call in (info.get_weather(), info.get_news(), info.look_up("ada lovelace")):
        with pytest.raises(ToolError, match="Could not reach") as e:
            await call
        assert e.value.final  # nothing to answer with, so nothing may be made up


def test_feed_parsing_reads_rss_and_atom():
    rss = parse_feed(b"""<rss><channel><title>Feed</title><item><title><![CDATA[A &amp; B]]></title>
        <link>https://x.example/a</link><description>&lt;b&gt;Bold&lt;/b&gt; words</description>
        </item></channel></rss>""", "X")
    assert [(s.title, s.source, s.link, s.summary) for s in rss] == [
        ("A & B", "X", "https://x.example/a", "Bold words")]
    atom = parse_feed(b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>Feed</title><entry>
        <title type="text">Entry</title><link rel="enclosure" href="https://y.example/e.mp3"/>
        <link rel="alternate" href="https://y.example/e"/>
        <summary type="html">&lt;ul&gt;&lt;li&gt;One.&lt;/li&gt;&lt;li&gt;Two.&lt;/li&gt;&lt;/ul&gt;
        </summary></entry></feed>""", "Y")
    assert [(s.title, s.link, s.summary) for s in atom] == [
        ("Entry", "https://y.example/e", "One. Two.")]


async def test_headlines_take_turns_between_feeds_and_are_numbered(info):
    assert (await info.get_news()).splitlines() == [
        "1. Bridge over the sound reopens after storm, from Daily Planet.",
        "2. New train line approved, from The Bugle.",
        "3. Central bank holds its rate, from Daily Planet.",
        "4. Museum shows lost painting, from The Bugle.",
        "5. Record snowfall in the north, from Daily Planet.",
    ]


async def test_feeds_are_fetched_again_only_after_a_while(info, net):
    await info.get_news()
    await info.get_news()
    assert len(net.asked) == 2  # one request per feed
    info.time = FEED_TTL_S + 1
    await info.get_news()
    assert len(net.asked) == 4


async def test_one_feed_down_leaves_the_other(net):
    feeds = {**FAKE_FEEDS, "Gone": "https://gone.example/rss"}
    assert len((await Info(feeds=feeds, fetch=net).get_news()).splitlines()) == 5


def test_article_text_keeps_the_article_and_drops_the_rest():
    text = article_text("""<html><script>var x = "<p>script text that is long enough</p>";</script>
        <nav><p>A menu with enough words in it to look like a paragraph</p></nav>
        <article><p>By A. Reporter</p>
        <p>The first paragraph of the article, which is long enough to be taken as prose and
        to push the article past the length at which it is trusted.</p>
        <figure><p>A caption under a picture, also long enough to look like prose.</p></figure>
        <p>A second paragraph that was never closed, as HTML allows, and still counts for it.
        <p>A third paragraph follows it and is closed properly at its very end.</p></article>
        <p>Something after the article that is long enough but does not belong to it.</p></html>""")
    lines = text.splitlines()
    assert len(lines) == 3
    assert lines[0].startswith("The first paragraph") and lines[2].startswith("A third paragraph")
    assert "never closed, as HTML allows, and still counts for it." in lines[1]


def test_a_page_without_an_article_gives_its_paragraphs():
    text = article_text("<div><p>Short.</p><p>" + "Plain words in a paragraph. " * 3 + "</p></div>")
    assert text == ("Plain words in a paragraph. " * 3).strip()


@pytest.mark.parametrize("item", ["3", "number 3", "the third one", "central bank",
                                  "Central bank holds its rate",
                                  "3. Central bank holds its rate, from Daily Planet."])
async def test_read_more_finds_a_headline_by_number_or_title(info, item):
    await info.get_news()
    text = await info.read_more(item)
    assert text.startswith("Central bank holds its rate (Daily Planet):\nThe central bank left")
    assert "By A. Reporter" not in text and "headquarters" not in text
    assert "Markets moved little" in text


async def test_read_more_falls_back_to_the_feeds_summary(info):
    await info.get_news()  # the bridge story's page does not answer
    assert await info.read_more("1") == (
        "Bridge over the sound reopens after storm (Daily Planet):\n"
        "Traffic is moving again after two days.")


async def test_a_number_in_a_title_is_not_a_position(info):
    await info.get_news()
    with pytest.raises(ToolError, match="Nothing like '2 killed in storm'"):
        await info.read_more("2 killed in storm")


async def test_read_more_needs_something_to_have_been_mentioned(info):
    with pytest.raises(ToolError, match="Nothing to read more of yet"):
        await info.read_more("1")


async def test_look_up_and_read_more_of_the_page(info):
    found = (await info.look_up("who was ada lovelace")).splitlines()
    assert found[0].startswith("Ada Lovelace: Ada Lovelace was an English mathematician")
    assert found[1].startswith("Lovelace (crater): ")  # the next best page is offered too
    more = await info.read_more("ada lovelace")
    assert more.startswith("Ada Lovelace:\n") and "Lord Byron" in more
    assert len(more) <= LONG


async def test_look_up_that_finds_nothing_says_so(info):
    with pytest.raises(ToolError, match="Wikipedia has nothing on 'qwertyuiop'") as e:
        await info.look_up("qwertyuiop")
    assert e.value.final


@pytest.mark.parametrize(("expression", "result"), [
    ("2 + 3 * 4", "14"),
    ("(2 + 3) * 4", "20"),
    ("0.15 * 240", "36"),
    ("15% of 240", "36"),
    ("240 * 15%", "36"),
    ("17 % 5", "2"),
    ("1,250 / 4", "312.5"),
    ("2 ^ 10", "1024"),
    ("7 × 6 ÷ 4", "10.5"),
    ("sqrt(2)", "1.414214"),
    ("round(10 / 3, 2)", "3.33"),
    ("-3 - -5", "2"),
    ("0.1 + 0.2", "0.3"),
])
def test_sums(expression, result):
    assert work_out(expression) == result


@pytest.mark.parametrize("expression", [
    "__import__('os').system('true')", "open('x')", "x + 1", "'a' * 3", "(1).real", "[1, 2]",
    "lambda: 1", "2 +", "what is two plus two", "True + 1",
])
def test_anything_but_arithmetic_is_refused(expression):
    with pytest.raises(ToolError, match="Not a sum"):
        work_out(expression)


def test_sums_that_cannot_be_finished_are_final():
    for expression, why in (("1 / 0", "divides by zero"), ("9 ** 9 ** 9", "too large"),
                            ("2 ** 1000", "too large"), ("1 + " * 100 + "1", "too long")):
        with pytest.raises(ToolError, match=why) as e:
            work_out(expression)
        assert e.value.final


async def test_calculate_repeats_the_sum(info):
    assert await info.calculate(" 15% of 240 ") == "15% of 240 = 36"
