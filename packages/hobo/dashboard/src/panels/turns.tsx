import { ChevronRight, X } from "lucide-react"
import { memo } from "react"

import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import { ScrollArea } from "@/components/ui/scroll-area"
import { clock, firstWord, ms } from "@/lib/format"
import type { Call, Turn } from "@/lib/state"
import { cn } from "@/lib/utils"

import { Empty, Panel } from "./panel"

/** One tool call: what it was asked, what it answered and how long it took. */
function Detail({ call }: { call: Call }) {
  // Anything but an object, as it came: as entries, a string was listed letter by
  // letter, and null took the panel down.
  const named =
    typeof call.arguments === "object" &&
    call.arguments !== null &&
    !Array.isArray(call.arguments)
  const asked = named ? Object.entries(call.arguments) : []
  return (
    <div className="rounded-lg bg-muted/50 p-3">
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
      {!named && (
        <div className="mt-1.5 font-mono text-xs wrap-anywhere">
          {JSON.stringify(call.arguments)}
        </div>
      )}
      <pre className="mt-1.5 max-h-40 overflow-auto font-mono text-xs whitespace-pre-wrap text-muted-foreground">
        {call.result}
      </pre>
    </div>
  )
}

/** Where the turn's time went, in the chart's colours: hearing it, from there to the
 * first word, and the rest of the reply. As long as the turn took beside the longest
 * shown, so a slow one is seen down the list. */
function Bar({ turn, longest }: { turn: Turn; longest: number }) {
  const first = firstWord(turn)
  const part = (n: number) => ({
    width: (100 * Math.max(0, n)) / longest + "%",
  })
  return (
    <div className="mt-2.5 flex h-1 max-w-md gap-0.5 overflow-hidden rounded-full">
      <i className="rounded-full bg-chart-2" style={part(turn.stt_ms)} />
      <i
        className="rounded-full bg-chart-1"
        style={part(first - turn.stt_ms)}
      />
      <i
        className="rounded-full bg-muted-foreground/30"
        style={part(turn.total_ms - first)}
      />
    </div>
  )
}

/** The bar's parts in figures. A turn from the Telegram chat was not heard, and says
 * no first word: its reply is sent whole. */
function Timing({ turn }: { turn: Turn }) {
  const steps = turn.chat
    ? ([
        ["taken in", turn.stt_ms],
        ["first tool", turn.tool_ms],
        ["carried out", turn.done_ms ?? null],
        ["replied", turn.total_ms],
      ] as const)
    : ([
        ["heard", turn.stt_ms],
        ["first tool", turn.tool_ms],
        ["carried out", turn.done_ms ?? null],
        ["first word", turn.first_audio_ms],
        ["all", turn.total_ms],
      ] as const)
  return (
    <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted-foreground">
      {steps.map(([what, n]) => (
        <span key={what}>
          {what} <span className="text-foreground tabular-nums">{ms(n)}</span>
        </span>
      ))}
    </div>
  )
}

function One({ turn, longest }: { turn: Turn; longest: number }) {
  const failed = turn.tools.some((call) => !call.ok)
  return (
    <Collapsible asChild>
      <li className="py-4 wrap-anywhere first:pt-0 last:pb-0">
        <div className="flex items-start gap-4">
          <div className="min-w-0 flex-1">
            <p className="font-medium">{turn.heard}</p>
            <p className="mt-0.5 text-muted-foreground">
              {turn.reply || "(nothing said)"}
            </p>
          </div>
          <CollapsibleTrigger
            className="group flex shrink-0 cursor-pointer items-center gap-1 rounded-md py-0.5 pl-2 text-muted-foreground hover:text-foreground"
            // Each its own: a list of buttons all named alike says nothing of which.
            aria-label={`Where the time went for “${turn.heard}”, and what its tools did`}
          >
            <span className="font-medium text-foreground tabular-nums">
              {ms(firstWord(turn))}
            </span>
            <ChevronRight className="size-4 transition-transform group-data-[state=open]:rotate-90" />
          </CollapsibleTrigger>
        </div>
        <div className="mt-1.5 flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
          <span className="tabular-nums">{clock(turn.at)}</span>
          <span>{turn.bindle}</span>
          {turn.tools.map((call, n) => (
            <span
              key={n}
              className={cn(
                "inline-flex items-center gap-0.5 font-mono",
                !call.ok && "text-destructive"
              )}
            >
              {/* Which call failed marked, not by its red alone. */}
              {!call.ok && <X className="size-3" aria-label="failed:" />}
              {call.name}
            </span>
          ))}
          {failed && <span className="text-destructive">failed</span>}
        </div>
        <Bar turn={turn} longest={longest} />
        <CollapsibleContent className="mt-3 grid max-w-2xl gap-2">
          <Timing turn={turn} />
          {turn.tools.map((call, n) => (
            <Detail key={n} call={call} />
          ))}
          {turn.kept && (
            <p className="text-xs text-muted-foreground">
              First worded, and kept in the conversation, as: “{turn.kept}”
            </p>
          )}
        </CollapsibleContent>
      </li>
    </Collapsible>
  )
}

export const Turns = memo(function Turns({ turns }: { turns: Turn[] }) {
  const longest = Math.max(1, ...turns.map((t) => t.total_ms))
  return (
    <Panel
      title="Heard and answered"
      action={
        turns.length > 0 && (
          <span className="text-xs text-muted-foreground">
            time to the first word
          </span>
        )
      }
    >
      {turns.length ? (
        // No taller than a screen's worth: the log below stays within reach.
        <ScrollArea className="*:data-[slot=scroll-area-viewport]:max-h-[34rem]">
          <ul className="divide-y pr-4">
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
})
