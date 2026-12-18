import { ChevronRight } from "lucide-react"

import { Badge } from "@/components/ui/badge"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import { ScrollArea } from "@/components/ui/scroll-area"
import { clock, median, ms } from "@/lib/format"
import type { Call, Turn } from "@/lib/state"

import { Empty, Panel } from "./panel"

const KEY = [
  ["bg-series-1", "hearing it"],
  ["bg-series-2", "until the first word is spoken"],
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
      <i className="bg-series-1" style={part(turn.stt_ms)} />
      <i className="bg-series-2" style={part(first - turn.stt_ms)} />
      <i
        className="bg-muted-foreground/40"
        style={part(turn.total_ms - first)}
      />
    </div>
  )
}

/** One tool call: what it was asked, what it answered and how long it took. */
function Detail({ call }: { call: Call }) {
  const asked = Object.entries(call.arguments)
  return (
    <div className="rounded-lg border bg-muted/40 p-2.5">
      <div className="flex items-baseline gap-2">
        <span className="font-mono text-xs font-medium">{call.name}</span>
        {!call.ok && <span className="text-xs text-destructive">failed</span>}
        <span className="ml-auto text-xs text-muted-foreground tabular-nums">
          {ms(call.ms)}
        </span>
      </div>
      {asked.length > 0 && (
        <dl className="mt-1.5 grid grid-cols-[auto_1fr] gap-x-3 font-mono text-xs">
          {asked.map(([name, value]) => (
            <div key={name} className="contents">
              <dt className="text-muted-foreground">{name}</dt>
              <dd>
                {typeof value === "string" ? value : JSON.stringify(value)}
              </dd>
            </div>
          ))}
        </dl>
      )}
      <pre className="mt-1.5 max-h-40 overflow-auto font-mono text-xs whitespace-pre-wrap text-muted-foreground">
        {call.result}
      </pre>
    </div>
  )
}

function One({ turn, longest }: { turn: Turn; longest: number }) {
  const more = turn.tools.length > 0 || !!turn.kept
  return (
    <Collapsible asChild>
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
        {more && (
          <CollapsibleTrigger
            className="group my-1.5 flex cursor-pointer flex-wrap items-center gap-1 text-left"
            aria-label="What the tools were asked and answered"
          >
            <ChevronRight className="size-3.5 text-muted-foreground transition-transform group-hover:text-foreground group-data-[state=open]:rotate-90" />
            {turn.tools.map((call, n) => (
              <Badge
                key={n}
                variant={call.ok ? "secondary" : "destructive"}
                className="font-mono"
              >
                {call.name}
              </Badge>
            ))}
            {turn.tools.length === 0 && (
              <span className="text-xs text-muted-foreground">
                as it was first worded
              </span>
            )}
          </CollapsibleTrigger>
        )}
        <CollapsibleContent className="mb-2 grid max-w-2xl gap-1.5">
          {turn.tools.map((call, n) => (
            <Detail key={n} call={call} />
          ))}
          {turn.kept && (
            <p className="text-xs text-muted-foreground">
              First worded, and kept in the conversation, as: “{turn.kept}”
            </p>
          )}
        </CollapsibleContent>
        <p className="text-muted-foreground">
          {turn.reply || "(nothing said)"}
        </p>
        <Bar turn={turn} longest={longest} />
      </li>
    </Collapsible>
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
        // No taller than a screen's worth: the log below stays within reach.
        <ScrollArea className="*:data-[slot=scroll-area-viewport]:max-h-[36rem]">
          <ul className="divide-y pr-3">
            {turns.map((t) => (
              <One key={t.at} turn={t} longest={longest} />
            ))}
          </ul>
        </ScrollArea>
      ) : (
        <Empty>Nothing yet.</Empty>
      )}
    </Panel>
  )
}
