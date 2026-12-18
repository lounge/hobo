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

/** Which day a moment is, seen from `now`: today, tomorrow, or its weekday. */
export function day(at: number, now: number) {
  const midnight = (seconds: number) => {
    const d = new Date(seconds * 1000)
    return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  }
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
  return sorted.length ? sorted[Math.floor(sorted.length / 2)] : null
}
