import type { Turn } from "./state"

/** The time of day of a moment in seconds since 1970. */
export const clock = (at: number) =>
  new Date(at * 1000).toLocaleTimeString([], { hour12: false })

export const ms = (n: number | null | undefined) =>
  n == null
    ? "–"
    : n >= 1000
      ? (n / 1000).toFixed(1) + " s"
      : Math.round(n) + " ms"

/** The hour and minute of a moment in seconds since 1970: 07:00. */
export const hhmm = (at: number) =>
  new Date(at * 1000).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  })

/** A moment in full: Saturday 19 December, 07:00. */
export const moment = (at: number) =>
  new Date(at * 1000).toLocaleString([], {
    weekday: "long",
    day: "numeric",
    month: "long",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  })

/** Midnight of the day a moment in seconds since 1970 is in, by this browser's clock,
 * in milliseconds. */
export function midnight(at: number) {
  const d = new Date(at * 1000)
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
}

/** Which day a moment is, seen from `now`: today, tomorrow, or its weekday. */
export function day(at: number, now: number) {
  // Rounded: the day the clocks change is 23 or 25 hours long.
  const ahead = Math.round((midnight(at) - midnight(now)) / 86_400_000)
  if (ahead === 0) return "today"
  if (ahead === 1) return "tomorrow"
  return new Date(at * 1000).toLocaleDateString([], { weekday: "long" })
}

/** A length of time as 1:02:03, or 2:03 under an hour. */
export function span(seconds: number) {
  seconds = Math.max(0, Math.round(seconds))
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  const s = seconds % 60
  const two = (n: number) => String(n).padStart(2, "0")
  return h ? `${h}:${two(m)}:${two(s)}` : `${m}:${two(s)}`
}

export function median(numbers: (number | null)[]) {
  const sorted = numbers
    .filter((n): n is number => n != null)
    .sort((a, b) => a - b)
  return sorted[Math.floor(sorted.length / 2)] ?? null
}

/** How long a turn took from the end of what was said to its first spoken word: the
 * figure the Turns panel shows, its bar, and the chart, which drew it three ways. A turn
 * that said nothing, or one from the Telegram chat, which speaks no word, counts whole.
 *
 * Never less than the hearing of it, which its bar draws first and the rest after: both
 * count from the end of speech (`_respond_inner` in `pipeline.py`), and nothing is said
 * before it is heard, but a turn kept from an older Hobo, or a line of `turns.jsonl` put
 * right by hand, would otherwise draw a part of less than nothing. */
export function firstWord(turn: Turn) {
  return Math.max(turn.stt_ms, turn.first_audio_ms ?? turn.total_ms)
}
