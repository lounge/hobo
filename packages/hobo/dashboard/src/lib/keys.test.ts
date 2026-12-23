import { describe, expect, it } from "vitest"

import { keyed } from "./keys"

type Alarm = { due: number; bindle: string; label: string }

describe("keyed", () => {
  const what = (a: Alarm) => [a.due, a.bindle, a.label]

  it("tells apart two items the same in all that is shown of them", () => {
    // Two unnamed alarms for 07:00 on the kitchen's bindle: one key, before.
    const alarm = { due: 1000, bindle: "kitchen", label: "alarm" }
    const keys = keyed([alarm, { ...alarm }], what).map((k) => k.key)
    expect(new Set(keys).size).toBe(2)
  })

  it("keys an item by what it is, not where it is in the list", () => {
    const pasta = { due: 2000, bindle: "kitchen", label: "pasta" }
    const tea = { due: 3000, bindle: "kitchen", label: "tea" }
    const before = keyed([pasta, tea], what)
    const after = keyed([tea], what)
    expect(after[0]?.key).toBe(before[1]?.key)
    expect(after[0]?.item).toBe(tea)
  })

  it("does not take one item's fields run together for another's", () => {
    const a = { due: 1, bindle: "a b", label: "c" }
    const b = { due: 1, bindle: "a", label: "b c" }
    const [ka, kb] = keyed([a, b], what).map((k) => k.key)
    expect(ka).not.toBe(kb)
  })
})
