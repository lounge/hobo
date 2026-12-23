"""The weather in words, from Open-Meteo's forecast: "4 degrees", never "4°C", as it is
read by the LLM and then spoken (`Info.get_weather`)."""

from __future__ import annotations

from datetime import date, datetime

from ..day_words import tomorrow
from ..words import DAYS

# Open-Meteo's weather codes (WMO 4677), in words.
SKY = {
    0: "clear sky", 1: "mostly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "light freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain",
    66: "light freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "heavy showers",
    85: "light snow showers", 86: "snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail",
}


def _degrees(value: float) -> str:
    n = round(value)
    return f"minus {-n}" if n < 0 else str(n)


def _wind(value: float) -> str:
    return f"wind {round(value)} metres per second"


def _day(daily: dict, i: int) -> str:
    low, high = daily["temperature_2m_min"][i], daily["temperature_2m_max"][i]
    text = (f"{SKY.get(daily['weather_code'][i], 'unsettled')}, "
            f"{_degrees(low)} to {_degrees(high)} degrees")
    wet = daily["precipitation_sum"][i] or 0
    if wet >= 0.5:
        mm = max(1, round(wet))
        text += f", {mm} millimetre{'' if mm == 1 else 's'} of precipitation"
    return text


def describe_weather(forecast: dict, when: str, asked: datetime | None = None) -> str:
    """One of Open-Meteo's forecasts as a sentence or, for the week, a line per day, asked
    for at `asked` by the clock at home."""
    current, daily = forecast["current"], forecast["daily"]
    now = (f"{_degrees(current['temperature_2m'])} degrees, "
           f"{SKY.get(current['weather_code'], 'unsettled')}, {_wind(current['wind_speed_10m'])}")
    if when == "now":
        return f"Right now: {now}."
    if when == "today":
        return f"Right now: {now}. Today as a whole: {_day(daily, 0)}."
    days = [date.fromisoformat(day) for day in daily["time"]]
    # Today by its name too: left as "Today", a model retelling the week calls it some weekday.
    names = [f"Today, {days[0]:%A}", *(f"{day:%A}" for day in days[1:])]
    if when == "week":
        return "\n".join(f"{name}: {_day(daily, i)}." for i, name in enumerate(names))
    # The forecast is seven days long, so every weekday is in it once. Tomorrow by the
    # day at home, where it was asked: in the small hours the day about to begin, and a
    # place far ahead of home may already be in it.
    coming = tomorrow(asked or datetime.now())
    i = (days.index(coming) if coming in days else 1) if when == "tomorrow" else (
        [day.weekday() for day in days].index(DAYS.index(when)))
    name = "Tomorrow" if when == "tomorrow" else names[i]
    return f"{name}: {_day(daily, i)}, {_wind(daily['wind_speed_10m_max'][i])} at most."
