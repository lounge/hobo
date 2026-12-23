import type { ReactNode } from "react"

import { Ring } from "@/components/ring"
import { Badge } from "@/components/ui/badge"
import { WarnBadge } from "@/components/warn-badge"
import { day, hhmm, span } from "@/lib/format"
import type { Away, Bindle, Chat, Doing, State, Talk } from "@/lib/state"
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

/** A bindle, or the Telegram chat: its name, what it is doing, its conversation, a
 * line about it, and how full the conversation is. A bindle's ring of lights where it
 * has one (the chat has none), and in words what the ring says that `doing` does not:
 * the colour alone told listening for an answer from listening, and that something was
 * not done from nothing. */
function Talker({
  talker,
  light,
  about,
  children,
}: {
  talker: Bindle | Chat
  light?: Bindle["light"]
  about: string
  /** Under the line about it: what it says, or what keeps it from working. */
  children?: ReactNode
}) {
  return (
    <li className="py-4 first:pt-0 last:pb-0">
      <div className="flex items-center gap-2">
        <span className="font-medium">{talker.name}</span>
        {light && <Ring light={light} />}
        <Badge variant="outline" className={cn(LOOKS[talker.doing])}>
          {light === "answer" ? "listening for the answer" : talker.doing}
        </Badge>
        {light === "trouble" && <WarnBadge>not done</WarnBadge>}
        {talker.talk.rude && <WarnBadge>rude</WarnBadge>}
        <Conversation bindle={talker} />
      </div>
      {about && (
        <div className="text-xs text-muted-foreground tabular-nums">
          {about}
        </div>
      )}
      {children}
      <Fill talk={talker.talk} />
    </li>
  )
}

function One({ bindle, now }: { bindle: Bindle; now: number }) {
  const more = [
    bindle.room && "in " + bindle.room,
    bindle.camera && "camera",
    // Since it connected, as Hobo's own is since it started: a board that keeps
    // restarting, or losing its Wi-Fi, is never up for long.
    bindle.connected != null && "up " + span(now - bindle.connected),
  ].filter(Boolean)
  return (
    <Talker talker={bindle} light={bindle.light} about={more.join(" · ")}>
      {bindle.saying && (
        <p className="mt-2 wrap-anywhere text-muted-foreground">
          “{bindle.saying.trim()}”
        </p>
      )}
    </Talker>
  )
}

/** The Telegram chat, as a bindle of its own: whether it is answering, its conversation,
 * and what keeps it from Telegram. No ring: it has no lights. */
function Typed({ chat }: { chat: Chat }) {
  return (
    <Talker talker={chat} about="the Telegram chat · in no room">
      {chat.trouble && (
        <div className="mt-1 text-xs text-warn">{chat.trouble}</div>
      )}
    </Talker>
  )
}

/** A bindle with a token of its own that is not connected, as its lights would be as far
 * as Hobo can tell, with the last hello as it that was turned away. Not said to be the
 * board's: anyone on the network may say hello as it. */
function Gone({ away, now }: { away: Away; now: number }) {
  const refused = away.refused
  return (
    <li className="py-4 first:pt-0 last:pb-0">
      <div className="flex items-center gap-2">
        <span className="font-medium text-muted-foreground">{away.name}</span>
        <Ring light={away.light} />
        <WarnBadge>offline</WarnBadge>
      </div>
      {refused && (
        <div className="text-xs text-destructive">
          {"A hello as it was turned away for a wrong token" +
            (refused.times > 1 ? `, ${refused.times} times` : "") +
            `, the last ${day(refused.at, now)} at ${hhmm(refused.at)}, from ` +
            (refused.address || "an unknown address") +
            ". If that was the board, its token is not the one Hobo has for it: " +
            "set it up again with hobo-board-setup."}
        </div>
      )}
    </li>
  )
}

export function Bindles({
  bindles,
  away,
  chat,
  now,
}: {
  bindles: Bindle[]
  away: Away[]
  chat: State["chat"]
  now: number
}) {
  return (
    <Panel title="Bindles">
      {bindles.length || away.length || chat ? (
        <ul className="divide-y">
          {bindles.map((b) => (
            <One key={b.name} bindle={b} now={now} />
          ))}
          {chat && <Typed chat={chat} />}
          {away.map((a) => (
            <Gone key={a.name} away={a} now={now} />
          ))}
        </ul>
      ) : (
        <Empty>None connected.</Empty>
      )}
    </Panel>
  )
}
