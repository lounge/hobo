// The calendar's coming week as the Calendar panel shows it, day by day.
import { midnight } from "./format"
import type { CalendarEvent } from "./state"

// The days shown, from today: the copy Hobo keeps (`COMING_DAYS` in `calendars.py`).
export const DAYS = 7

export type Day = { key: number; label: string; events: CalendarEvent[] }

/** The coming days that have something in them, each with its events: one all day on
 * each of its days, first; another on the day it begins, or today if it began before. */
export function byDay(events: CalendarEvent[], now: number): Day[] {
  const today = midnight(now)
  const days: Day[] = []
  for (let n = 0; n < DAYS; n++) {
    // By the calendar and not by 24 hours: the day the clocks change is 23 or 25 long.
    const start = new Date(today).setDate(new Date(today).getDate() + n)
    const end = new Date(start).setDate(new Date(start).getDate() + 1)
    const on = events.filter((e) => {
      const [from, to] = [e.start * 1000, e.end * 1000]
      if (from >= end || (to <= start && from < start)) return false
      return e.all_day || from >= start || n === 0
    })
    if (!on.length) continue
    on.sort(
      (a, b) =>
        Number(b.all_day) - Number(a.all_day) ||
        a.start - b.start ||
        a.title.localeCompare(b.title)
    )
    const date = new Date(start).toLocaleDateString([], {
      weekday: "long",
      day: "numeric",
      month: "long",
    })
    const near = n === 0 ? "Today · " : n === 1 ? "Tomorrow · " : ""
    days.push({ key: start, label: near + date, events: on })
  }
  return days
}
