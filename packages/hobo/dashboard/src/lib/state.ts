// What Hobo's dashboard shows (`Dashboard.state` in `dashboard.py`), and the stream
// it arrives by.
import { useEffect, useState } from "react"

export type Doing = "idle" | "listening" | "thinking" | "speaking" | "held"

/** What a board's ring of lights shows of a bindle, by its names (`NAMES` in
 * firmware/main/lights.c), as Hobo works it out for every bindle (`Session._light`). */
export type BindleLight =
  | "idle"
  | "listening"
  | "answer"
  | "waiting"
  | "speaking"
  | "held"
  | "trouble"
  | "offline"
  | "broken"

export type Bindle = {
  name: string
  doing: Doing
  light: BindleLight
  camera: boolean
  room: string
  /** The file name of the model it wakes with; "" from a bindle that does not say. */
  wake_word: string
  /** When it connected, in seconds since 1970: how long it has been up, as Hobo sees it.
   * Missing from a Hobo started before it was sent, which serves the page built since. */
  connected?: number
  saying: string
  talk: Talk
}

/** A bindle with a token of its own that is not connected: its lights "offline", as far as
 * Hobo can tell. A board turned away for a wrong token shows red, and does not try again,
 * but anyone on the network may say hello as it. */
export type Away = {
  name: string
  light: BindleLight
  /** The last hello as it that was turned away for a wrong token, since it was last let
   * in: the board's own, or another machine's (`TurnedAway` in `pipeline.py`). Missing
   * from a Hobo started before it was sent. */
  refused?: {
    address: string
    /** In seconds since 1970. */
    at: number
    /** How many since it was last let in. */
    times: number
  } | null
}

/** The Telegram chat, shown beside the bindles (`Dashboard._chat` in `dashboard.py`):
 * a conversation of its own, in no room, with no lights. */
export type Chat = {
  name: string
  /** "thinking" while it answers a message, else "idle". */
  doing: Doing
  /** What keeps it from Telegram now, in words; "" while what comes is read. */
  trouble: string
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
  /** By name. A turn kept from before Hobo refused any other (`_run_tool` in `llm.py`)
   * may hold a string, a list or null. */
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
  /** When the last of its tools that worked had finished: the command was carried
   * out. Null if none did; missing in a turn kept from before it was counted. */
  done_ms?: number | null
  first_audio_ms: number | null
  total_ms: number
  /** A turn from the Telegram chat: written, not said. Its times count from the
   * message's coming, `stt_ms` what taking it in took (a picture's download), and it
   * has no first word, as nothing is spoken. Missing from a bindle's. */
  chat?: boolean
}

export type Timer = {
  /** What it is called beside its icon, without when it comes back: "pasta", "wake up",
   * "call mom"; "alarm" or "10 minute timer" for one without a name. */
  label: string
  kind: "timer" | "alarm" | "reminder" | "command"
  /** When it comes back: "every day", "on weekdays"; "" if it rings once. */
  again: string
  /** Seconds, if it was set by how long; 0 if it was set for a time of day. */
  length: number
  due: number
  bindle: string
  /** What it does when it is due, if anything: "turn off the kitchen lights". */
  command: string
  /** What it says when it is due, "This is your alarm.", unless it is a command alone. */
  says: string
}

export type LogLine = {
  /** Its number among the lines logged since Hobo started. */
  n: number
  at: number
  level: string
  from: string
  said: string
}

/** A bindle's conversation as the model is given it: `Assistant.transcript`, asked
 * for at `/conversation/<bindle>` when it is opened. */
export type Transcript = {
  system: string
  messages: {
    role: "user" | "assistant" | "tool"
    content: string
    /** The tools an assistant's message calls; `arguments` is JSON as written. */
    calls: { name: string; arguments: string }[]
  }[]
}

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
  /** What it plays, and who by: "" when it plays nothing, or does not say. */
  title: string
  artist: string
  /** The other rooms it plays together with. */
  with: string[]
}

export type Room = { name: string; lights: Light[]; music: Music | null }

/** An event in the coming week, from the copy Hobo keeps (`Calendars.coming`). */
export type CalendarEvent = {
  title: string
  /** Seconds since 1970, as the timers' are; one all day from midnight to midnight. */
  start: number
  end: number
  all_day: boolean
  /** The calendar it is in, by name. */
  calendar: string
  place: string
  notes: string
}

export type State = {
  now: number
  started: number
  pretend: boolean
  llm: {
    model: string
    url: string
    context: number
    vision: string
    /** It thinks before it answers, though told not to: `Thinking` in `llm.py`. */
    thinks: boolean
  }
  bindles: Bindle[]
  /** The bindles with a token of their own that are not connected. */
  away: Away[]
  /** The Telegram chat; null without [telegram]. Missing from a Hobo started before it
   * was sent. */
  chat?: Chat | null
  turns: Turn[]
  timers: Timer[]
  /** The calendar's coming week as last read; null without [icloud]. */
  calendar: {
    events: CalendarEvent[]
    /** When it was last read, in seconds since 1970; 0: not yet. */
    read: number
    /** What went wrong when it was last read, if anything: the events are older. */
    failed: string
  } | null
  home: {
    description: string
    notes: string[]
    tools: string[]
    rooms: Room[]
  }
  log: LogLine[]
}

// As many lines of the log as the page holds: as many as Hobo does.
export const KEPT_LINES = 200

/** Whether a message of the stream, as read from its JSON, is parts of the state that the
 * page can take: an object, its `now` a number and its `log` a list where they are sent,
 * which `merge` itself relies on. What is in each part is not checked here: a part of a
 * shape a panel did not expect is caught by that panel's `Guard`, and the rest is shown. */
export function isNews(read: unknown): read is Partial<State> {
  if (typeof read !== "object" || read === null || Array.isArray(read))
    return false
  const { now, log } = read as { now?: unknown; log?: unknown }
  return (
    (now === undefined || typeof now === "number") &&
    (log === undefined || Array.isArray(log))
  )
}

/** What the page shows after a message of the stream: the first of a stream (`whole`)
 * holds everything, and is taken as it is. Each after it holds only the parts that
 * changed, which take the place of the page's, and the lines the log has gained, which
 * go after its own, up to `KEPT_LINES` of them. */
export function merge(
  old: State | null,
  news: Partial<State>,
  whole: boolean
): State {
  if (whole || !old) return news as State
  const log = news.log?.length
    ? [...old.log, ...news.log].slice(-KEPT_LINES)
    : old.log
  return { ...old, ...news, log }
}

// Hobo sends something at least every ten seconds (`QUIET_S` in `dashboard.py`). A
// stream silent for much longer than that is taken as lost, though the browser still
// holds it open: a Hobo that hangs, or a network gone while this machine slept, leaves
// it so, and the page said "live" over what it showed last for as long as it stayed.
const SILENT_MS = 25_000
// How long after the browser gives up on the stream it is opened anew.
const AGAIN_MS = 5_000

/** What `follow` tells of the stream. */
type Told = {
  /** Whether the stream is open and being written to. */
  live: (live: boolean) => void
  /** A message; `whole` for the first of a stream, which holds everything. */
  news: (news: Partial<State>, whole: boolean) => void
  /** Each second while the stream is open. */
  tick: () => void
  /** Hobo asks for its token instead. */
  refused: () => void
}

/** Follow Hobo's stream (`/events`) until the function returned is called. The browser
 * opens the stream again by itself after a network error, and this opens anew one gone
 * silent, given up on, or that sent what the page could not read. Apart from `useHobo`,
 * so that its tests need no page (`state.test.ts`). */
export function follow(told: Told): () => void {
  let stream: EventSource
  let heard = 0 // Date.now() when the stream last said anything
  let shut = 0 // Date.now() when the browser, or this page, gave up on it
  // The first message of a stream holds everything, the log from its start.
  let first = true
  const open = () => {
    stream = new EventSource("events")
    heard = Date.now()
    stream.onopen = () => {
      first = true
      heard = Date.now()
      told.live(true)
    }
    stream.onerror = () => {
      told.live(false)
      // The browser opens the stream again by itself after a network error, but
      // gives up on an answer that is not the stream: Hobo asking for its token,
      // which was changed, or a proxy's error while Hobo is away (`npm run dev`).
      if (stream.readyState !== EventSource.CLOSED) return
      shut = Date.now()
      fetch("login").then(
        (answer) => {
          if (answer.status === 401) told.refused()
        },
        () => {}
      )
    }
    stream.onmessage = (message: MessageEvent<string>) => {
      let news: unknown
      try {
        news = JSON.parse(message.data)
      } catch {
        news = undefined // not JSON at all
      }
      if (!isNews(news)) {
        // What it held is not sent again until it changes, and the message after, of
        // the changes alone, is no whole to start from: one taken as the first left
        // every part empty. Opened anew a while later, as one the browser gave up on,
        // the stream begins with everything again.
        console.error(
          "Hobo sent what the page cannot read:",
          message.data.slice(0, 200)
        )
        told.live(false)
        stream.close()
        shut = Date.now()
        return
      }
      heard = Date.now()
      told.live(true)
      const whole = first
      first = false
      told.news(news, whole)
    }
  }
  open()
  // Not while Hobo is away: a timer that counted on would be made up.
  const ticking = setInterval(() => {
    if (stream.readyState === EventSource.CLOSED) {
      if (Date.now() - shut > AGAIN_MS) open()
      return
    }
    if (stream.readyState !== EventSource.OPEN) return
    if (Date.now() - heard > SILENT_MS) {
      told.live(false)
      // Opened anew: the browser waits on a silent stream for ever.
      stream.close()
      open()
      return
    }
    told.tick()
  }, 1000)
  return () => {
    stream.close()
    clearInterval(ticking)
  }
}

/** What Hobo last sent of each part, and whether its stream is open and being written to
 * (`follow`). Hobo sends everything when the stream opens, then each part as it changes
 * and the lines the log has gained. What was last shown stays up while Hobo is away.
 * `onRefused` is called when Hobo asks for its token instead.
 *
 * `now` is Hobo's clock, ticking here between its messages: timers count down by it
 * whatever this machine's own clock says. */
export function useHobo(onRefused: () => void): {
  state: State | null
  live: boolean
} {
  const [state, setState] = useState<State | null>(null)
  const [live, setLive] = useState(false)
  // How far Hobo's clock is ahead of this page's, in seconds.
  const [ahead, setAhead] = useState(0)
  const [now, setNow] = useState(() => Date.now() / 1000)

  useEffect(
    () =>
      follow({
        live: setLive,
        news: (news, whole) => {
          // Not at the next tick: back after a while, Hobo's timers were counted for a
          // moment from when it went away.
          setNow(Date.now() / 1000)
          if (news.now != null) setAhead(news.now - Date.now() / 1000)
          setState((old) => merge(old, news, whole))
        },
        tick: () => setNow(Date.now() / 1000),
        refused: onRefused,
      }),
    [onRefused]
  )

  return { state: state && { ...state, now: now + ahead }, live }
}
