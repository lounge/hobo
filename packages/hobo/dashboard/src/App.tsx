import { useCallback, useEffect, useState, type ReactNode } from "react"

import { Guard } from "@/components/guard"
import { Badge } from "@/components/ui/badge"
import { span } from "@/lib/format"
import { useHobo, type State } from "@/lib/state"
import { cn } from "@/lib/utils"
import { Login } from "@/login"
import { Bindles } from "@/panels/bindles"
import { Calendar } from "@/panels/calendar"
import { Home, Playing, Tools } from "@/panels/home"
import { Log } from "@/panels/log"
import { Speed } from "@/panels/speed"
import { Timers } from "@/panels/timers"
import { Turns } from "@/panels/turns"

/** One thing about Hobo in the top bar: what it is, small, over its value. */
function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0 wrap-anywhere lg:px-4 lg:first:pl-0">
      <dt className="text-[0.65rem] font-medium tracking-widest text-muted-foreground uppercase">
        {label}
      </dt>
      <dd className="font-medium tabular-nums">{children}</dd>
    </div>
  )
}

function Header({ state, live }: { state: State | null; live: boolean }) {
  // The bindle's and not Hobo's: each that is connected says which it wakes with.
  const wakeWords = [
    ...new Set(state?.bindles.map((b) => b.wake_word).filter(Boolean)),
  ]
  return (
    <header className="flex flex-wrap items-center gap-x-6 gap-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="font-heading text-2xl font-semibold tracking-tight">
          Hobo
        </h1>
        {/* Told to a screen reader when it changes: Hobo going away is not seen. */}
        <div
          role="status"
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
        {state?.pretend && (
          <Badge variant="outline" className="border-warn/50 text-warn">
            pretend home
          </Badge>
        )}
        {state?.llm.thinks && (
          // Each reply waits for its thoughts, which are never said: only slower.
          <Badge variant="outline" className="border-warn/50 text-warn">
            the model thinks before it answers
          </Badge>
        )}
      </div>
      {state && (
        // In columns where the facts would not fit in one row beside the name: a
        // row of them wrapped in two leaves a divider hanging at the end of the first.
        <dl className="grid w-full grid-cols-[repeat(auto-fill,minmax(8rem,1fr))] gap-x-6 gap-y-3 text-xs lg:ml-auto lg:flex lg:w-auto lg:gap-0 lg:divide-x">
          <Fact label="Model">{state.llm.model}</Fact>
          {state.llm.vision && (
            <Fact label="Sees with">{state.llm.vision}</Fact>
          )}
          {wakeWords.length > 0 && (
            <Fact label="Wakes with">{wakeWords.join(", ")}</Fact>
          )}
          {state.llm.context > 0 && (
            <Fact label="Context">
              {state.llm.context.toLocaleString()} tokens
            </Fact>
          )}
          <Fact label="Up">{span(state.now - state.started)}</Fact>
        </dl>
      )}
    </header>
  )
}

/** Whether this browser may see what Hobo shows, which one on another machine may
 * once it has given the token. Until Hobo has said, nothing is shown; a Hobo that
 * cannot be asked, the dashboard, which says so and waits for it. */
export function App() {
  const [allowed, setAllowed] = useState<boolean | null>(null)
  useEffect(() => {
    fetch("login").then(
      (answer) => setAllowed(answer.status !== 401),
      () => setAllowed(true)
    )
  }, [])
  const refused = useCallback(() => setAllowed(false), [])
  if (allowed === null) return null
  if (!allowed) return <Login onIn={() => setAllowed(true)} />
  return <Dashboard onRefused={refused} />
}

/** Drawn anew every second, for Hobo's clock. The parts that do not count time are
 * `memo`, drawn again only when Hobo sends what they show anew: what is not sent keeps
 * its place in the state as it was. */
function Dashboard({ onRefused }: { onRefused: () => void }) {
  const { state, live } = useHobo(onRefused)
  return (
    <div className="mx-auto grid max-w-6xl gap-6 px-5 py-8 text-sm md:px-8">
      <Guard name="The top bar" data={state}>
        <Header state={state} live={live} />
      </Guard>
      {state && (
        <main className="grid gap-6">
          <Guard name="The chart" data={state.turns}>
            <Speed turns={state.turns} />
          </Guard>
          <div className="grid items-start gap-6 lg:grid-cols-3">
            <div className="grid min-w-0 gap-6">
              <Guard name="The bindles" data={state.bindles}>
                <Bindles
                  bindles={state.bindles}
                  away={state.away}
                  chat={state.chat}
                  now={state.now}
                />
              </Guard>
              <Guard name="The timers" data={state.timers}>
                <Timers timers={state.timers} now={state.now} />
              </Guard>
              <Guard name="The calendar" data={state.calendar}>
                <Calendar calendar={state.calendar} now={state.now} />
              </Guard>
              <Guard name="The music" data={state.home}>
                <Playing rooms={state.home?.rooms} />
              </Guard>
              <Guard name="The home" data={state.home}>
                <Home home={state.home} />
              </Guard>
              <Guard name="The tools" data={state.home}>
                <Tools tools={state.home?.tools} />
              </Guard>
            </div>
            <div className="grid min-w-0 gap-6 lg:col-span-2">
              <Guard name="The turns" data={state.turns}>
                <Turns turns={state.turns} />
              </Guard>
              <Guard name="The log" data={state.log}>
                <Log lines={state.log} />
              </Guard>
            </div>
          </div>
        </main>
      )}
    </div>
  )
}

export default App
