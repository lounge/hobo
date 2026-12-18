import { Badge } from "@/components/ui/badge"
import type { Bindle, Doing } from "@/lib/state"
import { cn } from "@/lib/utils"

import { Empty, Panel } from "./panel"

const LOOKS: Record<Doing, string> = {
  idle: "text-muted-foreground",
  listening: "border-good/50 bg-good/10 text-good",
  thinking: "border-busy/50 bg-busy/10 text-busy",
  speaking: "border-busy/50 bg-busy/10 text-busy",
  held: "border-warn/50 bg-warn/10 text-warn",
}

function One({ bindle }: { bindle: Bindle }) {
  const more = [
    bindle.room && "in " + bindle.room,
    bindle.speaks_in && "replies on Sonos",
    bindle.camera && "camera",
  ].filter(Boolean)
  return (
    <li className="py-3 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{bindle.name}</span>
        <Badge variant="outline" className={cn(LOOKS[bindle.doing])}>
          {bindle.doing}
        </Badge>
        {more.length > 0 && (
          <span className="text-xs text-muted-foreground">
            {more.join(" · ")}
          </span>
        )}
      </div>
      {bindle.saying && (
        <p className="mt-1.5 wrap-anywhere text-muted-foreground">
          “{bindle.saying.trim()}”
        </p>
      )}
    </li>
  )
}

export function Bindles({ bindles }: { bindles: Bindle[] }) {
  return (
    <Panel title="Bindles">
      {bindles.length ? (
        <ul className="divide-y">
          {bindles.map((b) => (
            <One key={b.name} bindle={b} />
          ))}
        </ul>
      ) : (
        <Empty>None connected.</Empty>
      )}
    </Panel>
  )
}
