import { Badge } from "@/components/ui/badge"
import { clock, median, ms } from "@/lib/format"
import type { Turn } from "@/lib/state"

import { Empty, Panel } from "./panel"

const KEY = [
  ["bg-good", "hearing it"],
  ["bg-busy", "until the first word is spoken"],
  ["bg-muted-foreground/40", "the rest of the reply"],
]

/** How long the turn took, as long as it is beside the longest shown. */
function Bar({ turn, longest }: { turn: Turn; longest: number }) {
  const first = turn.first_audio_ms ?? turn.total_ms
  const part = (n: number) => ({
    width: (100 * Math.max(0, n)) / longest + "%",
  })
  return (
    <div className="mt-2 flex h-1.5 max-w-md overflow-hidden rounded-full bg-muted">
      <i className="bg-good" style={part(turn.stt_ms)} />
      <i className="bg-busy" style={part(first - turn.stt_ms)} />
      <i
        className="bg-muted-foreground/40"
        style={part(turn.total_ms - first)}
      />
    </div>
  )
}

function One({ turn, longest }: { turn: Turn; longest: number }) {
  return (
    <li className="py-3 wrap-anywhere first:pt-0 last:pb-0">
      <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted-foreground tabular-nums">
        <span>{clock(turn.at)}</span>
        <span>{turn.bindle}</span>
        <span>heard {ms(turn.stt_ms)}</span>
        <span>first tool {ms(turn.tool_ms)}</span>
        <span>first word {ms(turn.first_audio_ms)}</span>
        <span>all {ms(turn.total_ms)}</span>
      </div>
      <p className="mt-1 font-medium">{turn.heard}</p>
      {turn.tools.length > 0 && (
        <div className="my-1.5 flex flex-wrap gap-1">
          {turn.tools.map((call, n) => (
            <Badge
              key={n}
              variant={call.ok ? "secondary" : "destructive"}
              className="font-mono"
            >
              {call.name}
            </Badge>
          ))}
        </div>
      )}
      <p className="text-muted-foreground">{turn.reply || "(nothing said)"}</p>
      <Bar turn={turn} longest={longest} />
    </li>
  )
}

export function Turns({ turns }: { turns: Turn[] }) {
  const longest = Math.max(1, ...turns.map((t) => t.total_ms))
  const typical = median(turns.map((t) => t.first_audio_ms))
  return (
    <Panel
      title="Last heard and answered"
      note={
        typical == null
          ? undefined
          : `First word after ${ms(typical)}, typically, in the last ${turns.length}.`
      }
    >
      <div className="mb-3 flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
        {KEY.map(([colour, what]) => (
          <span key={what} className="flex items-center gap-1.5">
            <i className={"size-2 rounded-xs " + colour} />
            {what}
          </span>
        ))}
      </div>
      {turns.length ? (
        <ul className="divide-y">
          {turns.map((t) => (
            <One key={t.at} turn={t} longest={longest} />
          ))}
        </ul>
      ) : (
        <Empty>Nothing yet.</Empty>
      )}
    </Panel>
  )
}
