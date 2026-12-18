import { ChevronRight, TriangleAlert } from "lucide-react"

import { Alert, AlertDescription } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import type { State } from "@/lib/state"

import { Panel } from "./panel"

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
        <pre className="font-mono text-xs/relaxed wrap-anywhere whitespace-pre-wrap">
          {home.description}
        </pre>
        <Collapsible>
          <CollapsibleTrigger className="group flex cursor-pointer items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
            <ChevronRight className="size-3.5 transition-transform group-data-[state=open]:rotate-90" />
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
