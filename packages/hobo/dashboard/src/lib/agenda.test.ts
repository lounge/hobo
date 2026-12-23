import { describe, expect, it } from "vitest"

import { DAYS, byDay } from "./agenda"
import type { CalendarEvent } from "./state"

// Seconds since 1970 of a time of day in the tests' zone (vite.config.ts).
const at = (date: string, time = "00:00") =>
  new Date(`${date}T${time}:00`).getTime() / 1000

const event = (
  title: string,
  start: number,
  end: number,
  all_day = false
): CalendarEvent => ({
  title,
  start,
  end,
  all_day,
  calendar: "Home",
  place: "",
  notes: "",
})

const shown = (events: CalendarEvent[], now: number) =>
  byDay(events, now).map((d) => [
    d.label.split(" · ")[0],
    d.events.map((e) => e.title),
  ])

describe("byDay", () => {
  const now = at("2026-12-22", "09:00")

  it("names today and tomorrow, and leaves out days with nothing", () => {
    const days = byDay(
      [
        event("dentist", at("2026-12-23", "10:00"), at("2026-12-23", "11:00")),
        event("standup", at("2026-12-22", "09:30"), at("2026-12-22", "09:45")),
        event("party", at("2026-12-26", "18:00"), at("2026-12-26", "23:00")),
      ],
      now
    )
    expect(days.map((d) => d.events.map((e) => e.title))).toEqual([
      ["standup"],
      ["dentist"],
      ["party"],
    ])
    expect(days[0]?.label).toMatch(/^Today · /)
    expect(days[1]?.label).toMatch(/^Tomorrow · /)
    expect(days[2]?.label).not.toMatch(/ · /)
    // Each day by its midnight: what React keys it by.
    expect(days[1]?.key).toBe(at("2026-12-23") * 1000)
  })

  it("puts what is all day first, then the rest by when, then by title", () => {
    const day = "2026-12-22"
    const days = byDay(
      [
        event("b", at(day, "12:00"), at(day, "13:00")),
        event("a", at(day, "12:00"), at(day, "13:00")),
        event("early", at(day, "10:00"), at(day, "11:00")),
        event("holiday", at(day), at("2026-12-23"), true),
      ],
      now
    )
    expect(days[0]?.events.map((e) => e.title)).toEqual([
      "holiday",
      "early",
      "a",
      "b",
    ])
  })

  it("shows what is all day on each of its days", () => {
    const trip = event("trip", at("2026-12-23"), at("2026-12-26"), true)
    expect(shown([trip], now)).toEqual([
      ["Tomorrow", ["trip"]],
      [expect.any(String), ["trip"]],
      [expect.any(String), ["trip"]],
    ])
  })

  it("shows the rest on the day they begin, or today if they began before", () => {
    const night = event(
      "night",
      at("2026-12-21", "22:00"),
      at("2026-12-23", "02:00")
    )
    // Today, as it is still going on; not tomorrow, where it also ends.
    expect(shown([night], now)).toEqual([["Today", ["night"]]])
    const over = event(
      "over",
      at("2026-12-21", "10:00"),
      at("2026-12-22", "00:00")
    )
    expect(shown([over], now)).toEqual([])
  })

  it(`goes no further than ${DAYS} days`, () => {
    const last = event(
      "last",
      at("2026-12-28", "10:00"),
      at("2026-12-28", "11:00")
    )
    const beyond = event(
      "beyond",
      at("2026-12-29", "10:00"),
      at("2026-12-29", "11:00")
    )
    expect(shown([last, beyond], now).map(([, titles]) => titles)).toEqual([
      ["last"],
    ])
  })

  it("goes by the calendar on the days the clocks change, not by 24 hours", () => {
    // 29 March 2026 is 23 hours long here, 25 October 25 hours.
    const spring = at("2026-03-28", "12:00")
    const late = event(
      "late",
      at("2026-03-29", "23:30"),
      at("2026-03-29", "23:45")
    )
    const next = event(
      "next",
      at("2026-03-30", "00:30"),
      at("2026-03-30", "01:00")
    )
    expect(shown([late, next], spring)).toEqual([
      ["Tomorrow", ["late"]],
      [expect.any(String), ["next"]],
    ])
    const autumn = at("2026-10-24", "12:00")
    const early = event(
      "early",
      at("2026-10-25", "00:15"),
      at("2026-10-25", "00:30")
    )
    const lateToo = event(
      "late",
      at("2026-10-25", "23:30"),
      at("2026-10-25", "23:45")
    )
    expect(shown([early, lateToo], autumn)).toEqual([
      ["Tomorrow", ["early", "late"]],
    ])
  })
})
