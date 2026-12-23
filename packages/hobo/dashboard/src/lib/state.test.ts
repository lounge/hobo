import { describe, expect, it } from "vitest"

import { KEPT_LINES, isNews, merge, type LogLine, type State } from "./state"

const line = (n: number): LogLine => ({
  n,
  at: n,
  level: "info",
  from: "hobo",
  said: `line ${n}`,
})

// What a first message holds, cut to what these tests look at: the rest is as Hobo
// sends it, and not read here.
const whole = (more: Partial<State> = {}) =>
  ({
    now: 100,
    started: 0,
    timers: [],
    log: [line(1), line(2)],
    calendar: null,
    ...more,
  }) as unknown as State

describe("isNews", () => {
  it("takes an object of parts", () => {
    expect(isNews({ now: 5, log: [] })).toBe(true)
    expect(isNews({ timers: [] })).toBe(true)
    expect(isNews({})).toBe(true)
  })

  it("refuses what merge could not add to the page", () => {
    for (const read of [null, undefined, 3, "text", [], [{ now: 1 }]]) {
      expect(isNews(read)).toBe(false)
    }
    expect(isNews({ now: "100" })).toBe(false)
    expect(isNews({ log: "a line" })).toBe(false)
    expect(isNews({ log: { n: 1 } })).toBe(false)
  })
})

describe("merge", () => {
  it("takes the first message of a stream as it is", () => {
    const first = whole()
    expect(merge(null, first, true)).toBe(first)
    // As it does after the stream is opened anew: what the page held is let go of.
    const again = whole({ log: [line(9)] })
    expect(merge(first, again, true)).toBe(again)
  })

  it("takes a message after the first as the whole, if there is none yet", () => {
    const news = whole()
    expect(merge(null, news, false)).toBe(news)
  })

  it("puts the parts sent in place of the page's, and keeps the rest", () => {
    const old = whole({ timers: [] })
    const timer = { label: "pasta" } as State["timers"][number]
    const next = merge(old, { timers: [timer], now: 120 }, false)
    expect(next.timers).toEqual([timer])
    expect(next.now).toBe(120)
    expect(next.started).toBe(0)
    expect(next.log).toBe(old.log)
  })

  it("takes a part sent as null: the calendar gone", () => {
    const old = whole({ calendar: { events: [], read: 1, failed: "" } })
    expect(merge(old, { calendar: null }, false).calendar).toBeNull()
  })

  it("adds the log's new lines after its own, and keeps the last KEPT_LINES", () => {
    const old = whole({ log: [line(1), line(2)] })
    expect(merge(old, { log: [line(3)] }, false).log.map((l) => l.n)).toEqual([
      1, 2, 3,
    ])
    const many = Array.from({ length: KEPT_LINES }, (_, i) => line(i + 3))
    const kept = merge(old, { log: many }, false).log
    expect(kept).toHaveLength(KEPT_LINES)
    expect(kept[0]?.n).toBe(3)
    expect(kept.at(-1)?.n).toBe(KEPT_LINES + 2)
  })

  it("keeps the log as it was when no line came", () => {
    const old = whole()
    expect(merge(old, { log: [] }, false).log).toBe(old.log)
    expect(merge(old, { now: 200 }, false).log).toBe(old.log)
  })
})
