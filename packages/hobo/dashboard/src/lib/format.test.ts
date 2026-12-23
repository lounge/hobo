import { describe, expect, it } from "vitest"

import { day, firstWord, median, midnight } from "./format"
import type { Turn } from "./state"

const turn = (more: Partial<Turn>): Turn => ({
  at: 0,
  bindle: "kitchen",
  heard: "turn on the lights",
  reply: "Done.",
  kept: "",
  tools: [],
  stt_ms: 300,
  tool_ms: null,
  first_audio_ms: 900,
  total_ms: 1500,
  ...more,
})

describe("firstWord", () => {
  it("is when the first word was said", () => {
    expect(firstWord(turn({}))).toBe(900)
  })

  it("is the whole turn where nothing was said, and in the chat", () => {
    expect(firstWord(turn({ first_audio_ms: null }))).toBe(1500)
    expect(firstWord(turn({ chat: true, first_audio_ms: null }))).toBe(1500)
  })

  it("is never less than the hearing, which its bar draws first", () => {
    expect(firstWord(turn({ stt_ms: 1000, first_audio_ms: 900 }))).toBe(1000)
  })
})

describe("days", () => {
  const at = (date: string, time: string) =>
    new Date(`${date}T${time}:00`).getTime() / 1000

  it("runs where the clocks change (vite.config.ts), or these would prove nothing", () => {
    expect(new Date(2026, 0, 15).getTimezoneOffset()).toBe(-60)
    expect(new Date(2026, 6, 15).getTimezoneOffset()).toBe(-120)
  })

  it("finds midnight on a day of 23 hours", () => {
    // The clocks go forward at 02:00 on 29 March 2026 here.
    expect(midnight(at("2026-03-29", "23:30"))).toBe(
      new Date(2026, 2, 29).getTime()
    )
    expect(midnight(at("2026-03-30", "00:30"))).toBe(
      new Date(2026, 2, 30).getTime()
    )
  })

  it("says today and tomorrow across a change of the clocks", () => {
    const now = at("2026-03-28", "23:00")
    expect(day(at("2026-03-28", "23:59"), now)).toBe("today")
    expect(day(at("2026-03-29", "23:30"), now)).toBe("tomorrow")
    expect(day(at("2026-10-25", "23:30"), at("2026-10-24", "00:30"))).toBe(
      "tomorrow"
    )
  })
})

describe("median", () => {
  it("leaves out what is missing, and is null of nothing", () => {
    expect(median([3, null, 1, 2])).toBe(2)
    expect(median([null])).toBeNull()
    expect(median([])).toBeNull()
  })
})
