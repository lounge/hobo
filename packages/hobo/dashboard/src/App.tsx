import type { ReactNode } from "react"

import { Badge } from "@/components/ui/badge"
import { span } from "@/lib/format"
import { useHobo, type State } from "@/lib/state"
import { cn } from "@/lib/utils"
import { Bindles } from "@/panels/bindles"
import { Home } from "@/panels/home"
import { Log } from "@/panels/log"
import { Speed } from "@/panels/speed"
import { Timers } from "@/panels/timers"
import { Turns } from "@/panels/turns"

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <span>
      {label} <b className="font-medium text-foreground">{children}</b>
    </span>
  )
}

function Header({ state, live }: { state: State | null; live: boolean }) {
  return (
    <header className="flex flex-wrap items-baseline gap-x-5 gap-y-1.5">
      <h1 className="font-heading text-xl font-semibold tracking-tight">
        Hobo
      </h1>
      {state && (
        <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 text-xs text-muted-foreground">
          <Fact label="model">{state.llm.model}</Fact>
          {state.llm.context > 0 && (
            <Fact label="context">{state.llm.context} tokens</Fact>
          )}
          {state.llm.vision && (
            <Fact label="sees with">{state.llm.vision}</Fact>
          )}
          <Fact label="up">{span(state.now - state.started)}</Fact>
          {state.pretend && (
            <Badge
              variant="outline"
              className="border-warn/50 bg-warn/10 text-warn"
            >
              pretend home
            </Badge>
          )}
        </div>
      )}
      <div
        className={cn(
          "ml-auto flex items-center gap-1.5 text-xs",
          live ? "text-muted-foreground" : "text-destructive"
        )}
      >
        <i
          className={cn(
            "size-2 rounded-full",
            live ? "bg-good" : "bg-destructive"
          )}
        />
        {live ? "live" : "Hobo does not answer"}
      </div>
    </header>
  )
}

export function App() {
  const { state, live } = useHobo()
  return (
    <div className="mx-auto grid max-w-7xl gap-4 p-4 text-sm md:p-6">
      <Header state={state} live={live} />
      {state && (
        <main className="grid items-start gap-4 lg:grid-cols-3">
          <div className="grid min-w-0 gap-4">
            <Bindles bindles={state.bindles} />
            <Timers timers={state.timers} now={state.now} />
            <Home home={state.home} />
          </div>
          <div className="grid min-w-0 gap-4 lg:col-span-2">
            <Speed turns={state.turns} />
            <Turns turns={state.turns} />
            <Log lines={state.log} />
          </div>
        </main>
      )}
    </div>
  )
}

export default App
