import { ChevronRight, Lightbulb, TriangleAlert, Volume2 } from "lucide-react"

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

function OneLight({ light }: { light: Light }) {
  return (
    <li
      className={cn(
        "flex items-baseline gap-2",
        !light.on && "text-muted-foreground"
      )}
    >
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

function Speaker({ music }: { music: Music }) {
  const playing = music.state === "playing"
  return (
    <li
      className={cn(
        "flex items-baseline gap-2",
        !playing && "text-muted-foreground"
      )}
    >
      <span className="min-w-0 wrap-anywhere">
        {playing && music.title ? music.title : "Speaker " + music.state}
        {music.with.length > 0 && " · with " + music.with.join(", ")}
      </span>
      {music.volume != null && (
        <span className="ml-auto shrink-0 text-xs tabular-nums">
          vol {music.volume}
        </span>
      )}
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

export function Home({ home }: { home: State["home"] }) {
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
}

/** What the model can do: the tools it is given, by name. */
export function Tools({ tools }: { tools: string[] }) {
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
}
