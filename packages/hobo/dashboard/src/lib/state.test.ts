import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import {
  KEPT_LINES,
  follow,
  isNews,
  merge,
  type LogLine,
  type State,
} from "./state"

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

/** The browser's stream, told what happens to it. */
class FakeStream {
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSED = 2
  static opened: FakeStream[] = []
  readyState = FakeStream.CONNECTING
  onopen?: () => void
  onerror?: () => void
  onmessage?: (message: { data: string }) => void

  constructor() {
    FakeStream.opened.push(this)
  }

  opens() {
    this.readyState = FakeStream.OPEN
    this.onopen?.()
  }

  says(news: unknown) {
    this.sends(JSON.stringify(news))
  }

  sends(data: string) {
    this.onmessage?.({ data })
  }

  /** `given_up`: on an answer that is not a stream; else the browser tries again. */
  fails(given_up: boolean) {
    this.readyState = given_up ? FakeStream.CLOSED : FakeStream.CONNECTING
    this.onerror?.()
  }

  close() {
    this.readyState = FakeStream.CLOSED
  }
}

describe("follow", () => {
  let told: string[]
  let answer: number | null // what `login` answers with; null: nothing is there
  let stop: () => void

  const latest = () => FakeStream.opened.at(-1)!
  const seconds = (n: number) => vi.advanceTimersByTimeAsync(n * 1000)

  beforeEach(() => {
    vi.useFakeTimers()
    FakeStream.opened = []
    told = []
    answer = 200
    vi.stubGlobal("EventSource", FakeStream)
    vi.stubGlobal("fetch", () =>
      answer === null
        ? Promise.reject(new Error("away"))
        : Promise.resolve({ status: answer })
    )
    stop = follow({
      live: (live) => told.push(live ? "live" : "lost"),
      news: (_, whole) => told.push(whole ? "whole" : "part"),
      tick: () => told.push("tick"),
      refused: () => told.push("refused"),
    })
  })

  afterEach(() => {
    stop()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it("takes the first message of each stream as the whole", () => {
    latest().opens()
    latest().says({ now: 1 })
    latest().says({ now: 2 })
    // A network error: the browser opens the same stream again.
    latest().fails(false)
    latest().opens()
    latest().says({ now: 3 })
    expect(told.filter((t) => t !== "live")).toEqual([
      "whole",
      "part",
      "lost",
      "whole",
    ])
    expect(FakeStream.opened).toHaveLength(1)
  })

  it("ticks only while the stream is open", async () => {
    await seconds(3)
    expect(told).toEqual([])
    latest().opens()
    await seconds(2)
    expect(told).toEqual(["live", "tick", "tick"])
    latest().fails(false)
    await seconds(3)
    expect(told.slice(3)).toEqual(["lost"])
  })

  it("opens anew a stream gone silent, and not one that keeps talking", async () => {
    latest().opens()
    for (let i = 0; i < 6; i++) {
      await seconds(10) // as often as Hobo says something at the least
      latest().says({ now: i })
    }
    expect(FakeStream.opened).toHaveLength(1)
    const silent = latest()
    await seconds(27)
    expect(told.at(-1)).toBe("lost")
    expect(FakeStream.opened).toHaveLength(2)
    expect(silent.readyState).toBe(FakeStream.CLOSED)
    latest().opens()
    latest().says({ now: 9 })
    expect(told.at(-1)).toBe("whole")
  })

  it("asks for the token when Hobo does, and else tries again", async () => {
    answer = null
    latest().fails(true)
    await seconds(4)
    expect(FakeStream.opened).toHaveLength(1)
    await seconds(3)
    expect(FakeStream.opened).toHaveLength(2)
    expect(told).toEqual(["lost"])
    answer = 401
    latest().fails(true)
    await seconds(0)
    expect(told).toEqual(["lost", "lost", "refused"])
  })

  it("starts again from the whole after what it cannot read", async () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {})
    for (const unreadable of ["not JSON", "[]"]) {
      latest().opens()
      latest().says({ now: 1 })
      latest().sends(unreadable)
      expect(told.at(-1)).toBe("lost")
      expect(latest().readyState).toBe(FakeStream.CLOSED)
      const before = FakeStream.opened.length
      await seconds(7)
      expect(FakeStream.opened).toHaveLength(before + 1)
    }
    latest().opens()
    latest().says({ now: 2 })
    expect(told.at(-1)).toBe("whole")
    expect(error).toHaveBeenCalledTimes(2)
    error.mockRestore()
  })

  it("lets go of the stream when it is stopped", async () => {
    latest().opens()
    stop()
    expect(latest().readyState).toBe(FakeStream.CLOSED)
    await seconds(60)
    expect(told).toEqual(["live"])
    expect(FakeStream.opened).toHaveLength(1)
  })
})
