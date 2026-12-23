import {
  AudioLines,
  ChevronRight,
  Lightbulb,
  TriangleAlert,
  Volume2,
} from "lucide-react"
import { memo } from "react"

import { Alert, AlertDescription } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import type { Light, Music, Room, State } from "@/lib/state"
import { cn } from "@/lib/utils"

import { Empty, Panel } from "./panel"

const CHEVRON =
  "size-3.5 shrink-0 text-muted-foreground transition-transform group-data-[state=open]:rotate-90"

// The icon a light or a speaker is listed by: what it is at a glance, in the one
// colour while it is on or playing.
const ICON = "size-3.5 shrink-0"

function OneLight({ light }: { light: Light }) {
  return (
    <li
      className={cn(
        "flex items-center gap-2",
        !light.on && "text-muted-foreground"
      )}
    >
      <Lightbulb className={cn(ICON, light.on && "text-highlight")} />
      <span className="truncate">{light.name}</span>
      <span className="ml-auto text-xs tabular-nums">
        {light.on == null
          ? "not reached"
          : !light.on
            ? "off"
            : light.brightness == null
              ? "on"
              : light.brightness + "%"}
      </span>
    </li>
  )
}

/** A room's speaker by its name and how loud it is set, and whether it plays, in a word
 * too, not by its colour alone. What it plays is in the `Playing` panel, where it was the
 * one long line in a list of short ones. */
function Speaker({ music }: { music: Music }) {
  const playing = music.state === "playing"
  return (
    <li
      className={cn(
        "flex items-center gap-2",
        !playing && "text-muted-foreground"
      )}
    >
      <Volume2 className={cn(ICON, playing && "text-highlight")} />
      <span className="truncate">{music.room}</span>
      <span className="ml-auto shrink-0 text-xs tabular-nums">
        {music.state === "not answering"
          ? "not answering"
          : [playing && "playing", music.volume != null && music.volume + "%"]
              .filter(Boolean)
              .join(" · ")}
      </span>
    </li>
  )
}

/** A room as one line: how many of its lights are on and whether music plays. It
 * opens to each light and the speaker. */
function OneRoom({ room }: { room: Room }) {
  const on = room.lights.filter((l) => l.on).length
  const playing = room.music?.state === "playing"
  return (
    <Collapsible asChild>
      <li className="py-2.5 first:pt-0 last:pb-0">
        <CollapsibleTrigger className="group flex w-full cursor-pointer items-center gap-2 text-left">
          <ChevronRight className={CHEVRON} />
          <span className="font-medium">{room.name}</span>
          <span className="ml-auto flex items-center gap-3 text-xs text-muted-foreground tabular-nums">
            {playing && <Volume2 className="size-3.5 text-highlight" />}
            {room.lights.length > 0 && (
              <span className="flex items-center gap-1">
                <Lightbulb
                  className={cn("size-3.5", on > 0 && "text-highlight")}
                />
                {on}/{room.lights.length}
              </span>
            )}
          </span>
        </CollapsibleTrigger>
        <CollapsibleContent>
          <ul className="mt-2 grid gap-1 pl-5.5">
            {room.lights.map((light) => (
              <OneLight key={light.name} light={light} />
            ))}
            {room.music && <Speaker music={room.music} />}
          </ul>
        </CollapsibleContent>
      </li>
    </Collapsible>
  )
}

export const Home = memo(function Home({ home }: { home: State["home"] }) {
  return (
    <Panel title="Home">
      <div className="grid gap-4">
        {home.notes.map((note) => (
          <Alert key={note} className="border-warn/40 text-warn">
            <TriangleAlert />
            <AlertDescription className="text-warn">{note}</AlertDescription>
          </Alert>
        ))}
        {home.rooms.length > 0 ? (
          <ul className="divide-y">
            {home.rooms.map((room) => (
              <OneRoom key={room.name} room={room} />
            ))}
          </ul>
        ) : (
          <Empty>No lights or speakers.</Empty>
        )}
      </div>
    </Panel>
  )
})

type Group = { title: string; artist: string; rooms: string[] }

/** What plays, once for each set of rooms that play it together: each speaker of a
 * group says the same, and with whom. */
function groups(rooms: Room[]): Group[] {
  const found: Group[] = []
  const placed = new Set<string>()
  for (const { music } of rooms) {
    if (music?.state !== "playing" || placed.has(music.room)) continue
    const together = [music.room, ...music.with]
    together.forEach((room) => placed.add(room))
    found.push({ title: music.title, artist: music.artist, rooms: together })
  }
  return found
}

/** What the speakers play and where. Not shown while nothing plays, nor in a home
 * without speakers: it comes as music starts, a few seconds after (the speakers are
 * asked in the background), and goes as the last stops. */
export const Playing = memo(function Playing({ rooms }: { rooms: Room[] }) {
  const playing = groups(rooms)
  if (!playing.length) return null
  return (
    <Panel title="Playing">
      <ul className="divide-y">
        {playing.map((group) => (
          <li
            key={group.rooms.join()}
            className="flex gap-2.5 py-3 first:pt-0 last:pb-0"
          >
            <AudioLines className="mt-0.5 size-3.5 shrink-0 text-highlight" />
            <div className="grid min-w-0 gap-0.5">
              <span className="font-medium wrap-anywhere">
                {group.title || "No title"}
              </span>
              {group.artist && (
                <span className="wrap-anywhere text-muted-foreground">
                  {group.artist}
                </span>
              )}
              <span className="text-xs text-muted-foreground">
                {group.rooms.join(", ")}
              </span>
            </div>
          </li>
        ))}
      </ul>
    </Panel>
  )
})

/** What the model can do: the tools it is given, by name. */
export const Tools = memo(function Tools({ tools }: { tools: string[] }) {
  return (
    <Panel
      title="Tools"
      action={
        <span className="text-xs text-muted-foreground tabular-nums">
          {tools.length}
        </span>
      }
    >
      {tools.length ? (
        <ul className="flex flex-wrap gap-1.5">
          {tools.map((name) => (
            <li key={name}>
              <Badge variant="secondary" className="font-mono font-normal">
                {name}
              </Badge>
            </li>
          ))}
        </ul>
      ) : (
        <Empty>None.</Empty>
      )}
    </Panel>
  )
})
