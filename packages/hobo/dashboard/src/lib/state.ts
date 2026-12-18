// What Hobo's `/state` answers with (`Dashboard.state` in `dashboard.py`), and the
// asking for it.
import { useEffect, useState } from "react"

export type Doing = "idle" | "listening" | "thinking" | "speaking" | "held"

export type Bindle = {
  name: string
  doing: Doing
  camera: boolean
  room: string
  speaks_in: string
  saying: string
}

export type Turn = {
  at: number
  bindle: string
  heard: string
  reply: string
  tools: { name: string; ok: boolean }[]
  stt_ms: number
  tool_ms: number | null
  first_audio_ms: number | null
  total_ms: number
}

export type Timer = { label: string; due: number; bindle: string }

export type LogLine = { at: number; level: string; from: string; said: string }

export type State = {
  now: number
  started: number
  pretend: boolean
  llm: { model: string; url: string; context: number; vision: string }
  bindles: Bindle[]
  turns: Turn[]
  timers: Timer[]
  home: { description: string; notes: string[]; tools: string[] }
  log: LogLine[]
}

const EVERY_MS = 1000

/** The state, asked for anew every second, and whether Hobo answered the last time.
 * What was last shown stays up while it does not. */
export function useHobo(): { state: State | null; live: boolean } {
  const [state, setState] = useState<State | null>(null)
  const [live, setLive] = useState(true)

  useEffect(() => {
    let gone = false
    let again: ReturnType<typeof setTimeout>

    async function ask() {
      try {
        const answer = await fetch("state", { cache: "no-store" })
        if (!answer.ok) throw new Error(String(answer.status))
        const next: State = await answer.json()
        if (gone) return
        setState(next)
        setLive(true)
      } catch {
        if (gone) return
        setLive(false)
      }
      // The next only once this one is back, so a slow answer is not overtaken.
      again = setTimeout(ask, EVERY_MS)
    }

    ask()
    return () => {
      gone = true
      clearTimeout(again)
    }
  }, [])

  return { state, live }
}
