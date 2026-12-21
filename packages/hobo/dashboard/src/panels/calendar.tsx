import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip"
import { hhmm, moment } from "@/lib/format"
import type { CalendarEvent, State } from "@/lib/state"
import { cn } from "@/lib/utils"

import { Empty, Panel } from "./panel"

// The days shown, from today: the copy Hobo keeps (`COMING_DAYS` in `calendars.py`).
const DAYS = 7

type Day = { key: number; label: string; events: CalendarEvent[] }

/** Midnight of the day a moment is in, by this browser's clock, in milliseconds. */
function midnight(ms: number) {
  const d = new Date(ms)
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
}

/** The coming days that have something in them, each with its events: one all day on
 * each of its days, first; another on the day it begins, or today if it began before. */
function byDay(events: CalendarEvent[], now: number): Day[] {
  const today = midnight(now * 1000)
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

/** How long ago the copy was read: "read 3 min ago". */
function readAgo(read: number, now: number) {
  if (!read) return "not read yet"
  const minutes = Math.floor((now - read) / 60)
  if (minutes < 1) return "read just now"
  if (minutes < 60) return `read ${minutes} min ago`
  return `read ${Math.floor(minutes / 60)} h ago`
}

/** The calendar's coming week, as an agenda: a heading for each day with something in
 * it. What is going on now is marked cyan, and drawn again as the clock ticks; what is
 * over today is muted. Not shown without [icloud], nor with nothing to show. */
export function Calendar({
  calendar,
  now,
}: {
  calendar: State["calendar"]
  now: number
}) {
  if (!calendar) return null
  const days = byDay(calendar.events, now)
  if (!days.length && !calendar.failed) return null
  return (
    <Panel
      title="Calendar"
      action={
        <span className="text-xs text-muted-foreground">
          {readAgo(calendar.read, now)}
        </span>
      }
    >
      <div className="grid gap-4">
        {calendar.failed && (
          <p role="alert" className="text-warn">
            {calendar.failed}
          </p>
        )}
        {days.length ? (
          days.map((day) => (
            <section key={day.key} className="grid gap-1.5">
              <h3 className="text-xs font-medium text-muted-foreground">
                {day.label}
              </h3>
              <ul className="grid gap-0.5">
                {day.events.map((e) => (
                  // By what it is, not where: a row that moved up kept the tooltip of
                  // the one that was there before.
                  <OneEvent
                    key={`${e.calendar} ${e.start} ${e.title}`}
                    event={e}
                    first={day.key}
                    now={now}
                  />
                ))}
              </ul>
            </section>
          ))
        ) : (
          <Empty>Nothing in the coming week.</Empty>
        )}
      </div>
    </Panel>
  )
}

/** When it is, on the day it is shown under (`first`, its midnight). */
function when(e: CalendarEvent, first: number) {
  if (e.all_day) return "all day"
  if (e.start * 1000 < first) return `until ${hhmm(e.end)}`
  return e.end > e.start ? `${hhmm(e.start)}–${hhmm(e.end)}` : hhmm(e.start)
}

/** A row, and, pointed at or tabbed to, when it is in full, where, and its notes. */
function OneEvent({
  event: e,
  first,
  now,
}: {
  event: CalendarEvent
  first: number
  now: number
}) {
  const going = !e.all_day && e.start <= now && now < e.end
  const over = !e.all_day && e.end <= now
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <li
          tabIndex={0}
          className={cn(
            "flex items-baseline gap-2 rounded-sm border-l-2 py-0.5 pl-2 outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50",
            going ? "border-highlight" : "border-transparent",
            over && "text-muted-foreground"
          )}
        >
          <span
            className={cn(
              "w-24 shrink-0 text-xs tabular-nums",
              going ? "font-medium text-highlight" : "text-muted-foreground"
            )}
          >
            {when(e, first)}
          </span>
          <span className="min-w-0 truncate">{e.title}</span>
          <span className="ml-auto max-w-[35%] shrink-0 truncate text-xs text-muted-foreground">
            {e.calendar}
          </span>
        </li>
      </TooltipTrigger>
      <TooltipContent side="right" className="max-w-xs">
        <div className="grid gap-1">
          <p className="font-medium">{e.title}</p>
          <p className="opacity-70">
            {e.all_day
              ? "All day"
              : `${moment(e.start)} to ${e.end - e.start < 86_400 ? hhmm(e.end) : moment(e.end)}`}
            {" · "}
            {e.calendar}
          </p>
          {e.place && <p>{e.place}</p>}
          {e.notes && (
            <p className="line-clamp-6 whitespace-pre-line">{e.notes}</p>
          )}
        </div>
      </TooltipContent>
    </Tooltip>
  )
}
