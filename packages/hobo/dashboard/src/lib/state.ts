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
  talk: Talk
}

/** The bindle's conversation: `Assistant.status` in `llm.py`. */
export type Talk = {
  rude: boolean
  messages: number
  max_messages: number
  /** Tokens the last turn took of the model's `context`; 0 where that is not known. */
  used: number
  context: number
  /** The part of the context past which the oldest half is dropped. */
  full: number
}

export type Call = {
  name: string
  ok: boolean
  arguments: Record<string, unknown>
  /** What the tool answered the model, cut short if it was long. */
  result: string
  /** How long the tool itself ran. */
  ms: number
}

export type Turn = {
  at: number
  bindle: string
  heard: string
  reply: string
  /** The reply as the conversation keeps it, where rude mode said it otherwise. */
  kept: string
  tools: Call[]
  stt_ms: number
  tool_ms: number | null
  first_audio_ms: number | null
  total_ms: number
}

export type Timer = { label: string; due: number; bindle: string }

export type LogLine = { at: number; level: string; from: string; said: string }

export type Light = {
  name: string
  /** null: the light cannot be reached, so its state is not known. */
  on: boolean | null
  brightness: number | null
}

/** What a room's speaker was doing when it was last asked, a few seconds ago. */
export type Music = {
  room: string
  state: string
  volume: number | null
  title: string
  /** The other rooms it plays together with. */
  with: string[]
}

export type Room = { name: string; lights: Light[]; music: Music | null }

export type State = {
  now: number
  started: number
  pretend: boolean
  llm: { model: string; url: string; context: number; vision: string }
  bindles: Bindle[]
  turns: Turn[]
  timers: Timer[]
  home: {
    description: string
    notes: string[]
    tools: string[]
    rooms: Room[]
  }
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
