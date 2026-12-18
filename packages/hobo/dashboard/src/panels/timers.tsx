import { span } from "@/lib/format"
import type { Timer } from "@/lib/state"
import { cn } from "@/lib/utils"

import { Empty, Panel } from "./panel"

export function Timers({ timers, now }: { timers: Timer[]; now: number }) {
  return (
    <Panel title="Timers">
      {timers.length ? (
        <ul className="divide-y">
          {timers.map((t, n) => {
            const left = t.due - now
            return (
              <li
                key={n}
                className="flex flex-wrap items-baseline gap-2 py-2.5 first:pt-0 last:pb-0"
              >
                <span>{t.label}</span>
                {t.bindle && (
                  <span className="text-xs text-muted-foreground">
                    {t.bindle}
                  </span>
                )}
                <span
                  className={cn(
                    "ml-auto font-medium tabular-nums",
                    left <= 0 && "text-destructive"
                  )}
                >
                  {left <= 0 ? "due" : span(left)}
                </span>
              </li>
            )
          })}
        </ul>
      ) : (
        <Empty>None set.</Empty>
      )}
    </Panel>
  )
}
