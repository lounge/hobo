import {
  ChevronRight,
  Lightbulb,
  LightbulbOff,
  TriangleAlert,
  Volume2,
} from "lucide-react"

import { Alert, AlertDescription } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import type { Light, Music, Room, State } from "@/lib/state"
import { cn } from "@/lib/utils"

import { Panel } from "./panel"

function OneLight({ light }: { light: Light }) {
  const Icon = light.on ? Lightbulb : LightbulbOff
  return (
    <li
      className={cn(
        "flex items-center gap-1.5",
        !light.on && "text-muted-foreground"
      )}
    >
      <Icon className={cn("size-3.5 shrink-0", light.on && "text-warn")} />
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
    <div
      className={cn(
        "flex items-start gap-1.5",
        !playing && "text-muted-foreground"
      )}
    >
      <Volume2
        className={cn("mt-0.5 size-3.5 shrink-0", playing && "text-busy")}
      />
      <span className="min-w-0 wrap-anywhere">
        {playing && music.title ? music.title : music.state}
        {music.with.length > 0 && (
          <span className="text-muted-foreground">
            {" "}
            · with {music.with.join(", ")}
          </span>
        )}
      </span>
      {music.volume != null && (
        <span className="ml-auto shrink-0 text-xs tabular-nums">
          vol {music.volume}
        </span>
      )}
    </div>
  )
}

function OneRoom({ room }: { room: Room }) {
  const on = room.lights.filter((l) => l.on).length
  return (
    <li className="py-2.5 first:pt-0 last:pb-0">
      <div className="mb-1 flex items-baseline gap-2">
        <span className="font-medium">{room.name}</span>
        {room.lights.length > 0 && (
          <span className="ml-auto text-xs text-muted-foreground tabular-nums">
            {on} of {room.lights.length} on
          </span>
        )}
      </div>
      <ul className="grid gap-0.5">
        {room.lights.map((light) => (
          <OneLight key={light.name} light={light} />
        ))}
      </ul>
      {room.music && (
        <div className={cn(room.lights.length > 0 && "mt-1")}>
          <Speaker music={room.music} />
        </div>
      )}
    </li>
  )
}

const TRIGGER =
  "group flex cursor-pointer items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
const CHEVRON =
  "size-3.5 transition-transform group-data-[state=open]:rotate-90"

export function Home({ home }: { home: State["home"] }) {
  return (
    <Panel title="Home">
      <div className="grid gap-3">
        {home.notes.map((note) => (
          <Alert key={note} className="border-warn/40 text-warn">
            <TriangleAlert />
            <AlertDescription className="text-warn">{note}</AlertDescription>
          </Alert>
        ))}
        {home.rooms.length > 0 && (
          <ul className="divide-y">
            {home.rooms.map((room) => (
              <OneRoom key={room.name} room={room} />
            ))}
          </ul>
        )}
        {/* Open where there are no rooms to show: it is then all there is. */}
        <Collapsible defaultOpen={home.rooms.length === 0}>
          <CollapsibleTrigger className={TRIGGER}>
            <ChevronRight className={CHEVRON} />
            As the model is told
          </CollapsibleTrigger>
          <CollapsibleContent className="mt-2">
            <pre className="font-mono text-xs/relaxed wrap-anywhere whitespace-pre-wrap">
              {home.description}
            </pre>
          </CollapsibleContent>
        </Collapsible>
        <Collapsible>
          <CollapsibleTrigger className={TRIGGER}>
            <ChevronRight className={CHEVRON} />
            {home.tools.length} tools
          </CollapsibleTrigger>
          <CollapsibleContent className="mt-2 flex flex-wrap gap-1">
            {home.tools.map((name) => (
              <Badge key={name} variant="secondary" className="font-mono">
                {name}
              </Badge>
            ))}
          </CollapsibleContent>
        </Collapsible>
      </div>
    </Panel>
  )
}
