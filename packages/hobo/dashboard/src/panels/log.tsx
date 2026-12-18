import { useLayoutEffect, useRef } from "react"

import { ScrollArea } from "@/components/ui/scroll-area"
import { clock } from "@/lib/format"
import type { LogLine } from "@/lib/state"

import { Panel } from "./panel"

const LOOKS: Record<string, string> = {
  warning: "text-warn",
  error: "text-destructive",
  critical: "text-destructive",
}

// As near the end as this counts as being at it.
const NEAR_PX = 30

export function Log({ lines }: { lines: LogLine[] }) {
  const area = useRef<HTMLDivElement>(null)
  // The log follows its end only if it was there: someone reading further up is
  // left where they are.
  const atEnd = useRef(true)
  const last = lines.length ? lines[lines.length - 1].at : 0

  const view = () =>
    area.current?.querySelector<HTMLElement>("[data-slot=scroll-area-viewport]")

  useLayoutEffect(() => {
    const v = view()
    if (v && atEnd.current) v.scrollTop = v.scrollHeight
  }, [lines.length, last])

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
    <Panel title="Log">
      {/* No taller than its lines until there are many. */}
      <ScrollArea
        ref={area}
        className="*:data-[slot=scroll-area-viewport]:max-h-80"
      >
        <pre className="pr-3 font-mono text-xs/relaxed wrap-anywhere whitespace-pre-wrap">
          {lines.map((line, n) => (
            <div key={`${line.at}-${n}`} className={LOOKS[line.level]}>
              <span className="text-muted-foreground">{clock(line.at)} </span>
              {line.from} {line.said}
            </div>
          ))}
        </pre>
      </ScrollArea>
    </Panel>
  )
}
