import { memo, useId, useSyncExternalStore } from "react"
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceLine,
  XAxis,
  YAxis,
} from "recharts"

import { Card, CardContent } from "@/components/ui/card"
import {
  ChartContainer,
  ChartLegend,
  ChartLegendContent,
  ChartTooltip,
  type ChartConfig,
} from "@/components/ui/chart"
import { clock, hhmm, median, ms } from "@/lib/format"
import type { Turn } from "@/lib/state"
import { cn } from "@/lib/utils"

/** A ring, as the moment a command was carried out is drawn. */
function Ring() {
  return (
    <i className="size-2 shrink-0 rounded-full border-[1.5px] border-(--color-done)" />
  )
}

// The time to the first word and its two parts, each a line of its own from the
// same floor: the two below add up to the one above. The whole is in the colour of
// the text, which the page's figures are in too. Over them, a ring where the command
// was carried out: a moment, not a part, and only in a turn that did something.
const CHART = {
  first: { label: "first word, in all", color: "var(--foreground)" },
  thinking: {
    label: "from hearing it to the first word",
    color: "var(--chart-1)",
  },
  hearing: { label: "hearing it", color: "var(--chart-2)" },
  done: { label: "carried out", color: "var(--foreground)", icon: Ring },
} satisfies ChartConfig

const LINES = ["first", "thinking", "hearing"] as const
const ROWS = ["first", "done", "thinking", "hearing"] as const
// The legend's order, which Recharts otherwise takes from the names: the ring last,
// after the lines it is drawn over.
const LEGEND: string[] = ["first", "hearing", "thinking", "done"]
const SAID: Record<(typeof ROWS)[number], string> = {
  first: "first word",
  done: "carried out",
  thinking: "from there",
  hearing: "hearing it",
}

// A screen narrower than Tailwind's `sm`, as on a phone, where the chart is drawn
// taller too. All the turns kept would leave each some 5 pixels, too few to tell one
// from the next, and the rings would run into each other: it shows the latest half.
const NARROW = "(width < 40rem)"
const ON_A_PHONE = 25

// Made once: given another at each drawing, React would stop following the window and
// follow it anew every time.
function followNarrow(changed: () => void) {
  const query = window.matchMedia(NARROW)
  query.addEventListener("change", changed)
  return () => query.removeEventListener("change", changed)
}
const isNarrow = () => window.matchMedia(NARROW).matches

/** Whether the screen is narrow, followed as the window is resized or turned. */
function useNarrow() {
  return useSyncExternalStore(followNarrow, isNarrow)
}

type Point = {
  at: number
  heard: string
  hearing: number
  thinking: number
  first: number
  /** Null in a turn that did nothing, and in one kept from before it was counted. */
  done: number | null
}

/** The turn under the pointer: what was said, and where its time went. */
function About({ payload }: { payload?: { payload: Point }[] }) {
  const point = payload?.[0]?.payload
  if (!point) return null
  return (
    <div className="grid max-w-64 gap-1.5 rounded-lg border bg-popover px-3 py-2 text-xs shadow-xl">
      <div className="font-medium wrap-anywhere">{point.heard}</div>
      <div className="grid grid-cols-[auto_1fr_auto] items-center gap-x-2 text-muted-foreground">
        {ROWS.map((row) => {
          const n = point[row]
          if (n == null) return null
          return (
            <div
              key={row}
              className={cn("contents", row === "first" && "text-foreground")}
            >
              {row === "done" ? (
                <Ring />
              ) : (
                <i
                  className="size-2 rounded-xs"
                  style={{ background: CHART[row].color }}
                />
              )}
              <span>{SAID[row]}</span>
              <span
                className={cn(
                  "text-right tabular-nums",
                  row === "first" && "font-medium"
                )}
              >
                {ms(n)}
              </span>
            </div>
          )
        })}
      </div>
      <div className="text-muted-foreground tabular-nums">
        {clock(point.at)}
      </div>
    </div>
  )
}

function Figure({ label, children }: { label: string; children: string }) {
  return (
    <div>
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="text-2xl font-semibold tracking-tight tabular-nums">
        {children}
      </div>
    </div>
  )
}

/** How long the last turns took from the end of what was said to the first spoken
 * word, oldest first, with its two parts under it: hearing the command, and the time
 * from there. The typical turn is drawn across. A turn that said nothing counts whole.
 * The Telegram chat's are left out: they have no voice, and the whole reply is waited
 * for before it is sent, so they would draw the typical turn as slower than it is.
 * A ring marks when the command was carried out: before the first word as a rule, but
 * after it when rude mode's groan is said at once to cover a look, and the ring stands
 * above the line. A phone shows the latest half of the turns, so that each still has
 * room to be told apart. */
export const Speed = memo(function Speed({ turns }: { turns: Turn[] }) {
  const narrow = useNarrow()
  // The fills' ids are the page's, not the chart's: "first" alone could be another's.
  const ids = useId()
  // The page is drawn anew every second, for its clock. The chart is not (`memo`): only
  // when Hobo sends the turns anew, as one is added, or the screen turns narrow or wide.
  const points: Point[] = turns
    .filter((t) => !t.chat)
    .slice(0, narrow ? ON_A_PHONE : undefined)
    .map((t) => {
      const first = Math.max(t.stt_ms, t.first_audio_ms ?? t.total_ms)
      return {
        at: t.at,
        heard: t.heard,
        hearing: t.stt_ms,
        thinking: first - t.stt_ms,
        first,
        done: t.done_ms ?? null,
      }
    })
    .reverse()
  const typical = median(points.map((p) => p.first))
  if (points.length < 2 || typical == null) return null
  return (
    <Card className="min-w-0 shadow-none [--card-spacing:--spacing(5)]">
      <CardContent className="grid gap-4">
        <div className="flex flex-wrap items-end gap-x-10 gap-y-3">
          <div>
            <div className="text-xs font-medium tracking-widest text-muted-foreground uppercase">
              Time to the first word, typically
            </div>
            <div className="mt-1 text-4xl font-semibold tracking-tight tabular-nums">
              {ms(typical)}
            </div>
          </div>
          <Figure label="latest">{ms(points[points.length - 1].first)}</Figure>
          <Figure label="slowest">
            {ms(Math.max(...points.map((p) => p.first)))}
          </Figure>
          <div className="ml-auto self-start text-xs text-muted-foreground">
            the last {points.length} turns
          </div>
        </div>
        <ChartContainer
          config={CHART}
          className="aspect-auto h-72 w-full sm:h-56"
        >
          <ComposedChart data={points} margin={{ left: 0, right: 8, top: 4 }}>
            <defs>
              {LINES.map((line) => (
                <linearGradient
                  key={line}
                  id={`${ids}${line}`}
                  x1="0"
                  y1="0"
                  x2="0"
                  y2="1"
                >
                  {/* The whole is all but a line: its parts fill what is under it. */}
                  <stop
                    offset="5%"
                    stopColor={`var(--color-${line})`}
                    stopOpacity={line === "first" ? 0.08 : 0.45}
                  />
                  <stop
                    offset="95%"
                    stopColor={`var(--color-${line})`}
                    stopOpacity={line === "first" ? 0 : 0.05}
                  />
                </linearGradient>
              ))}
            </defs>
            <CartesianGrid vertical={false} strokeOpacity={0.5} />
            <XAxis
              dataKey="at"
              // Not `clock` cut to five letters: where the hour has one
              // digit, as in Japanese, that kept the colon after the minutes.
              tickFormatter={hhmm}
              tickLine={false}
              axisLine={false}
              minTickGap={60}
            />
            <YAxis
              tickFormatter={(n: number) => (n / 1000).toFixed(1) + " s"}
              tickLine={false}
              axisLine={false}
              tickCount={4}
              width={40}
            />
            <ChartTooltip
              cursor={{ stroke: "var(--muted-foreground)", strokeOpacity: 0.5 }}
              content={<About />}
            />
            <ReferenceLine
              y={typical}
              stroke="var(--muted-foreground)"
              strokeWidth={1}
              strokeDasharray="4 4"
            />
            {LINES.map((line) => (
              <Area
                key={line}
                dataKey={line}
                type="monotone"
                stroke={`var(--color-${line})`}
                strokeWidth={line === "first" ? 2 : 1.5}
                fill={`url(#${ids}${line})`}
                activeDot={{ r: 3.5, stroke: "var(--card)", strokeWidth: 2 }}
                isAnimationActive={false}
              />
            ))}
            {/* Rings alone: a line through them would say something was done in
                the turns between that did nothing. */}
            <Line
              dataKey="done"
              stroke="none"
              dot={{
                r: 3,
                fill: "var(--card)",
                stroke: "var(--color-done)",
                strokeWidth: 1.5,
              }}
              activeDot={{
                r: 3.5,
                fill: "var(--color-done)",
                stroke: "var(--card)",
                strokeWidth: 2,
              }}
              isAnimationActive={false}
            />
            {/* Where the labels do not fit in a row, whole ones move to the next,
                each kept beside its mark rather than broken word by word. */}
            <ChartLegend
              content={
                <ChartLegendContent className="flex-wrap gap-y-1 *:whitespace-nowrap" />
              }
              itemSorter={(item) => LEGEND.indexOf(String(item.dataKey))}
            />
          </ComposedChart>
        </ChartContainer>
      </CardContent>
    </Card>
  )
})
