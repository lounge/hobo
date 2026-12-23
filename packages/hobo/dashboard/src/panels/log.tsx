import { memo, useLayoutEffect, useRef, useState } from "react"

import { Input } from "@/components/ui/input"
import { ScrollArea } from "@/components/ui/scroll-area"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { clock } from "@/lib/format"
import type { LogLine } from "@/lib/state"

import { Empty, Panel } from "./panel"

const LOOKS: Record<string, string> = {
  warning: "text-warn",
  error: "text-destructive",
  critical: "text-destructive",
}

// Which lines each choice lets through.
const LEVELS = {
  all: () => true,
  warnings: (level: string) => level in LOOKS,
  errors: (level: string) => level === "error" || level === "critical",
}
type Level = keyof typeof LEVELS
const isLevel = (name: string): name is Level => name in LEVELS

// As near the end as this counts as being at it.
const NEAR_PX = 30

export const Log = memo(function Log({ lines }: { lines: LogLine[] }) {
  const [level, setLevel] = useState<Level>("all")
  const [words, setWords] = useState("")
  const area = useRef<HTMLDivElement>(null)
  // The log follows its end only if it was there: someone reading further up is
  // left where they are.
  const atEnd = useRef(true)

  // Every word asked for, anywhere in the line: "kitchen stt" finds a bindle's turns.
  const wanted = words.toLowerCase().split(/\s+/).filter(Boolean)
  const shown = lines.filter((line) => {
    if (!LEVELS[level](line.level)) return false
    const text = `${line.from} ${line.said}`.toLowerCase()
    return wanted.every((word) => text.includes(word))
  })
  const last = shown.at(-1)?.n ?? 0

  const view = () =>
    area.current?.querySelector<HTMLElement>("[data-slot=scroll-area-viewport]")

  useLayoutEffect(() => {
    const v = view()
    if (v && atEnd.current) v.scrollTop = v.scrollHeight
  }, [shown.length, last])

  useLayoutEffect(() => {
    const v = view()
    if (!v) return
    const moved = () => {
      atEnd.current = v.scrollHeight - v.scrollTop - v.clientHeight < NEAR_PX
    }
    v.addEventListener("scroll", moved, { passive: true })
    return () => v.removeEventListener("scroll", moved)
  }, [])

  return (
    <Panel
      title="Log"
      action={
        <div className="flex flex-wrap items-center justify-end gap-2">
          {shown.length !== lines.length && (
            <span className="text-xs text-muted-foreground tabular-nums">
              {shown.length} of {lines.length}
            </span>
          )}
          <Input
            type="search"
            value={words}
            onChange={(event) => setWords(event.target.value)}
            placeholder="Find"
            aria-label="Find in the log"
            className="h-7 w-36"
          />
          <ToggleGroup
            type="single"
            variant="outline"
            size="sm"
            value={level}
            // A second click on the one chosen would choose none: it stays.
            onValueChange={(next) => isLevel(next) && setLevel(next)}
            aria-label="Which lines to show"
          >
            {Object.keys(LEVELS).map((name) => (
              <ToggleGroupItem key={name} value={name} className="text-xs">
                {name}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        </div>
      }
    >
      {/* No taller than its lines until there are many. */}
      <ScrollArea
        ref={area}
        className="*:data-[slot=scroll-area-viewport]:max-h-80"
      >
        {shown.length === 0 && lines.length > 0 && <Empty>No such line.</Empty>}
        <pre className="pr-3 font-mono text-xs/relaxed wrap-anywhere whitespace-pre-wrap">
          {shown.map((line) => (
            <div key={line.n} className={LOOKS[line.level]}>
              <span className="text-muted-foreground">{clock(line.at)} </span>
              {/* Said in words too: not everyone tells amber and red from the rest. */}
              {line.level in LOOKS && (
                <span className="font-semibold">
                  {line.level.toUpperCase()}{" "}
                </span>
              )}
              {line.from} {line.said}
            </div>
          ))}
        </pre>
      </ScrollArea>
    </Panel>
  )
})
