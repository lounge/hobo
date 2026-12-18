import type { ReactNode } from "react"

import { Badge } from "@/components/ui/badge"
import { span } from "@/lib/format"
import { useHobo, type State } from "@/lib/state"
import { cn } from "@/lib/utils"
import { Bindles } from "@/panels/bindles"
import { Home, Tools } from "@/panels/home"
import { Log } from "@/panels/log"
import { Speed } from "@/panels/speed"
import { Timers } from "@/panels/timers"
import { Turns } from "@/panels/turns"

/** One thing about Hobo in the top bar: what it is, small, over its value. */
function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="px-4 first:pl-0">
      <dt className="text-[0.65rem] font-medium tracking-widest text-muted-foreground uppercase">
        {label}
      </dt>
      <dd className="font-medium tabular-nums">{children}</dd>
    </div>
  )
}

function Header({ state, live }: { state: State | null; live: boolean }) {
  return (
    <header className="flex flex-wrap items-center gap-x-6 gap-y-3">
      <h1 className="font-heading text-2xl font-semibold tracking-tight">
        Hobo
      </h1>
      {state?.pretend && (
        <Badge variant="outline" className="border-warn/50 text-warn">
          pretend home
        </Badge>
      )}
      <div className="ml-auto flex flex-wrap items-center gap-x-4 gap-y-3">
        {state && (
          <dl className="flex flex-wrap gap-y-2 divide-x text-xs">
            <Fact label="Model">{state.llm.model}</Fact>
            {state.llm.context > 0 && (
              <Fact label="Context">
                {state.llm.context.toLocaleString()} tokens
              </Fact>
            )}
            {state.llm.vision && (
              <Fact label="Sees with">{state.llm.vision}</Fact>
            )}
            <Fact label="Up">{span(state.now - state.started)}</Fact>
          </dl>
        )}
        <div
          className={cn(
            "flex items-center gap-2 rounded-full border px-2.5 py-1 text-xs",
            live
              ? "text-muted-foreground"
              : "border-destructive/50 text-destructive"
          )}
        >
          <i
            className={cn(
              "size-2 rounded-full",
              live ? "bg-highlight" : "bg-destructive"
            )}
          />
          {live ? "live" : "Hobo does not answer"}
        </div>
      </div>
    </header>
  )
}

export function App() {
  const { state, live } = useHobo()
  return (
    <div className="mx-auto grid max-w-6xl gap-6 px-5 py-8 text-sm md:px-8">
      <Header state={state} live={live} />
      {state && (
        <main className="grid gap-6">
          <Speed turns={state.turns} />
          <div className="grid items-start gap-6 lg:grid-cols-3">
            <div className="grid min-w-0 gap-6">
              <Bindles bindles={state.bindles} />
              <Timers timers={state.timers} now={state.now} />
              <Home home={state.home} />
              <Tools tools={state.home.tools} />
            </div>
            <div className="grid min-w-0 gap-6 lg:col-span-2">
              <Turns turns={state.turns} />
              <Log lines={state.log} />
            </div>
          </div>
        </main>
      )}
    </div>
  )
}

export default App
