import { AlarmClock, Bell, Repeat, Timer as Countdown, Zap } from "lucide-react"

import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip"
import { day, hhmm, moment, span } from "@/lib/format"
import type { Timer } from "@/lib/state"
import { cn } from "@/lib/utils"

import { Panel } from "./panel"

// Each kind by its icon: an alarm looked like any timer. Named too, for whoever hovers
// over one, as "something to do" is not what a bolt says to everyone.
const KINDS = {
  timer: { Icon: Countdown, name: "Timer" },
  alarm: { Icon: AlarmClock, name: "Alarm" },
  reminder: { Icon: Bell, name: "Reminder" },
  command: { Icon: Zap, name: "Something to do" },
}

/** The timers set, the next due first. Not shown when none is: it comes as one is set,
 * and goes as the last rings out or is cancelled. */
export function Timers({ timers, now }: { timers: Timer[]; now: number }) {
  if (!timers.length) return null
  return (
    <Panel title="Timers">
      <ul className="divide-y">
        {timers.map((t) => (
          // By what it is and not where: by its place, a row that moved up when the
          // one above rang kept that one's open tooltip.
          <OneTimer
            key={`${t.due} ${t.bindle} ${t.label}`}
            timer={t}
            now={now}
          />
        ))}
      </ul>
    </Panel>
  )
}

/** A row, and, pointed at or tabbed to, what it does when it is due. */
function OneTimer({ timer: t, now }: { timer: Timer; now: number }) {
  const { Icon, name } = KINDS[t.kind] ?? KINDS.timer
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <li
          tabIndex={0}
          className="rounded-sm py-3 outline-none first:pt-0 last:pb-0 focus-visible:ring-[3px] focus-visible:ring-ring/50"
        >
          <Row timer={t} now={now} name={name} Icon={Icon} />
        </li>
      </TooltipTrigger>
      <TooltipContent side="right">
        <Does timer={t} />
      </TooltipContent>
    </Tooltip>
  )
}

// How each kind sounds before it is said. A command makes none: only a failure is said.
const SOUNDS = {
  timer: "rings",
  alarm: "rings until stopped",
  reminder: "chimes",
  command: "",
}

/** What happens when it is due: the command it runs, or that it runs none, and how it
 * sounds and what it says, as a model can fill in a command no one asked for. And
 * when, in full. An alarm with a command does both. */
function Does({ timer: t }: { timer: Timer }) {
  return (
    <div className="grid gap-1">
      {t.kind === "command" ? (
        <p>
          Runs <span className="font-medium">{t.command}</span>, without a word.
        </p>
      ) : t.command ? (
        <p>
          Runs <span className="font-medium">{t.command}</span>, and{" "}
          {SOUNDS[t.kind] ?? "chimes"}, then says “{t.says}”
        </p>
      ) : (
        <p>
          Runs no command: {SOUNDS[t.kind] ?? "chimes"}, then says “{t.says}”
        </p>
      )}
      <p className="opacity-70">
        {moment(t.due)}
        {t.again && `, then ${t.again}`}
      </p>
    </div>
  )
}

/** A timer set by how long counts down. One set for a time of day shows that time, and
 * under it whether it comes back: on which days if it does, which day if it does not. */
function Row({
  timer: t,
  now,
  name,
  Icon,
}: {
  timer: Timer
  now: number
  name: string
  Icon: (typeof KINDS)[keyof typeof KINDS]["Icon"]
}) {
  const left = t.due - now
  const figure = left <= 0 ? "due" : t.length ? span(left) : hhmm(t.due)
  return (
    <>
      <div className="flex items-center gap-2">
        <span title={name} className="shrink-0 text-muted-foreground">
          <Icon className="size-3.5" aria-label={name} />
        </span>
        <span className="truncate first-letter:uppercase">{t.label}</span>
        {t.bindle && (
          <span className="truncate text-xs text-muted-foreground">
            {t.bindle}
          </span>
        )}
        <span
          className={cn(
            "ml-auto shrink-0 font-medium tabular-nums",
            left <= 0 && "text-destructive"
          )}
        >
          {figure}
        </span>
      </div>
      {!t.length && (
        <div className="mt-1 flex items-center justify-end gap-1 text-xs text-muted-foreground">
          {t.again ? (
            <>
              <Repeat className="size-3" aria-label="Comes back" />
              {t.again} · {day(t.due, now)}
            </>
          ) : (
            <>once · {day(t.due, now)}</>
          )}
        </div>
      )}
    </>
  )
}
