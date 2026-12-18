import { useMemo } from "react"
import {
  Bar,
  BarChart,
  CartesianGrid,
  ReferenceLine,
  XAxis,
  YAxis,
} from "recharts"

import {
  ChartContainer,
  ChartLegend,
  ChartLegendContent,
  ChartTooltip,
  type ChartConfig,
} from "@/components/ui/chart"
import { clock, median, ms } from "@/lib/format"
import type { Turn } from "@/lib/state"

import { Panel } from "./panel"

const PARTS = {
  hearing: { label: "hearing it", color: "var(--series-1)" },
  thinking: { label: "until the first word", color: "var(--series-2)" },
} satisfies ChartConfig

type Point = { at: number; heard: string; hearing: number; thinking: number }

/** What a bar stands for, shown beside it while the pointer is on it. */
function About({ payload }: { payload?: { payload: Point }[] }) {
  const point = payload?.[0]?.payload
  if (!point) return null
  return (
    <div className="grid max-w-64 gap-1 rounded-lg border bg-background px-2.5 py-1.5 text-xs shadow-xl">
      <div className="font-medium wrap-anywhere">{point.heard}</div>
      <div className="grid grid-cols-[auto_1fr_auto] items-center gap-x-2 text-muted-foreground">
        {(["hearing", "thinking"] as const).map((part) => (
          <div key={part} className="contents">
            <i
              className="size-2 rounded-xs"
              style={{ background: PARTS[part].color }}
            />
            <span>{PARTS[part].label}</span>
            <span className="text-foreground tabular-nums">
              {ms(point[part])}
            </span>
          </div>
        ))}
        <i />
        <span>first word</span>
        <span className="font-medium text-foreground tabular-nums">
          {ms(point.hearing + point.thinking)}
        </span>
      </div>
      <div className="text-muted-foreground tabular-nums">
        {clock(point.at)}
      </div>
    </div>
  )
}

/** How long each of the last turns took to its first spoken word, oldest first,
 * with the typical one drawn across. */
export function Speed({ turns }: { turns: Turn[] }) {
  // The page is drawn anew every second; the chart only when a turn has been added.
  const latest = turns[0]?.at
  const points = useMemo<Point[]>(
    () =>
      turns
        .map((t) => ({
          at: t.at,
          heard: t.heard,
          hearing: t.stt_ms,
          thinking: Math.max(0, (t.first_audio_ms ?? t.total_ms) - t.stt_ms),
        }))
        .reverse(),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [latest, turns.length]
  )
  const typical = median(points.map((p) => p.hearing + p.thinking))
  if (points.length < 2 || typical == null) return null
  return (
    <Panel
      title="Time to the first word"
      note={`From the end of what was said, in the last ${points.length} turns. A turn that said nothing counts whole.`}
    >
      <ChartContainer config={PARTS} className="aspect-auto h-44 w-full">
        <BarChart
          data={points}
          barCategoryGap={3}
          margin={{ right: 76 }}
          accessibilityLayer
        >
          <CartesianGrid vertical={false} />
          <XAxis
            dataKey="at"
            tickFormatter={(at: number) => clock(at).slice(0, 5)}
            tickLine={false}
            axisLine={false}
            minTickGap={40}
          />
          <YAxis
            tickFormatter={(n: number) => (n / 1000).toFixed(1) + " s"}
            tickLine={false}
            axisLine={false}
            width={44}
          />
          <ChartTooltip cursor={{ opacity: 0.4 }} content={<About />} />
          <ChartLegend content={<ChartLegendContent />} />
          <Bar
            dataKey="hearing"
            stackId="turn"
            fill="var(--color-hearing)"
            stroke="var(--card)"
            strokeWidth={1}
            maxBarSize={24}
            isAnimationActive={false}
          />
          <Bar
            dataKey="thinking"
            stackId="turn"
            fill="var(--color-thinking)"
            stroke="var(--card)"
            strokeWidth={1}
            radius={[4, 4, 0, 0]}
            maxBarSize={24}
            isAnimationActive={false}
          />
          <ReferenceLine
            y={typical}
            stroke="var(--muted-foreground)"
            strokeWidth={1.5}
            strokeDasharray="6 4"
            label={{
              value: `typical ${ms(typical)}`,
              position: "right",
              fill: "var(--muted-foreground)",
              fontSize: 11,
            }}
          />
        </BarChart>
      </ChartContainer>
    </Panel>
  )
}
