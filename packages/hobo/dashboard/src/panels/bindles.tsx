import { Badge } from "@/components/ui/badge"
import type { Bindle, Doing, Talk } from "@/lib/state"
import { cn } from "@/lib/utils"

import { Conversation } from "./conversation"
import { Empty, Panel } from "./panel"

const LOOKS: Record<Doing, string> = {
  idle: "text-muted-foreground",
  listening: "border-highlight/50 bg-highlight/10 text-highlight",
  thinking: "border-highlight/50 bg-highlight/10 text-highlight",
  speaking: "border-highlight/50 bg-highlight/10 text-highlight",
  held: "border-warn/50 bg-warn/10 text-warn",
}

const thousands = (n: number) =>
  n >= 1000 ? (n / 1000).toFixed(n >= 10000 ? 0 : 1) + "k" : String(n)

/** How full the conversation is, with a mark where its oldest half is dropped: by
 * tokens where the model's context is known, else by messages. */
function Fill({ talk }: { talk: Talk }) {
  if (!talk.messages) return null
  const byTokens = talk.context > 0 && talk.used > 0
  const used = byTokens ? talk.used : talk.messages
  const of = byTokens ? talk.context : talk.max_messages
  const limit = byTokens ? talk.full : 1
  const near = used / of > limit * 0.85
  return (
    <div className="mt-3 grid gap-1.5">
      <div
        role="meter"
        aria-label="How full the conversation is"
        aria-valuemin={0}
        aria-valuemax={of}
        aria-valuenow={used}
        className="relative h-1 rounded-full bg-muted"
      >
        <i
          className={cn(
            "block h-full rounded-full",
            near ? "bg-warn" : "bg-foreground/50"
          )}
          style={{ width: Math.min(100, (100 * used) / of) + "%" }}
        />
        {limit < 1 && (
          <i
            className="absolute -top-0.5 h-2 w-px bg-foreground/40"
            style={{ left: limit * 100 + "%" }}
          />
        )}
      </div>
      <div className="text-xs text-muted-foreground tabular-nums">
        {byTokens
          ? `${thousands(used)} of ${thousands(of)} tokens`
          : `${used} of ${of} messages`}
        {near && " · the oldest half goes soon"}
      </div>
    </div>
  )
}

function One({ bindle }: { bindle: Bindle }) {
  const more = [
    bindle.room && "in " + bindle.room,
    bindle.speaks_in && "replies on Sonos",
    bindle.camera && "camera",
  ].filter(Boolean)
  return (
    <li className="py-4 first:pt-0 last:pb-0">
      <div className="flex items-center gap-2">
        <span className="font-medium">{bindle.name}</span>
        <Badge variant="outline" className={cn(LOOKS[bindle.doing])}>
          {bindle.doing}
        </Badge>
        {bindle.talk.rude && (
          <Badge variant="outline" className="border-warn/50 text-warn">
            rude
          </Badge>
        )}
        <Conversation bindle={bindle} />
      </div>
      {more.length > 0 && (
        <div className="text-xs text-muted-foreground">{more.join(" · ")}</div>
      )}
      {bindle.saying && (
        <p className="mt-2 wrap-anywhere text-muted-foreground">
          “{bindle.saying.trim()}”
        </p>
      )}
      <Fill talk={bindle.talk} />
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
