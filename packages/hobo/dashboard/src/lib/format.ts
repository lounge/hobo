/** The time of day of a moment in seconds since 1970. */
export const clock = (at: number) =>
  new Date(at * 1000).toLocaleTimeString([], { hour12: false })

export const ms = (n: number | null | undefined) =>
  n == null
    ? "–"
    : n >= 1000
      ? (n / 1000).toFixed(1) + " s"
      : Math.round(n) + " ms"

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
