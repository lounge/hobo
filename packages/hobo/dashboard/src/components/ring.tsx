import type { BindleLight } from "@/lib/state"
import { cn } from "@/lib/utils"

/** The board's seven lights (firmware/main/lights.c), in the page's colours: its white is
 * the foreground, so that it is seen on a light page too. Off, they are faint, so that
 * the ring is seen to be there. */
const COLOUR: Record<BindleLight, string> = {
  idle: "bg-muted-foreground/25",
  listening: "bg-highlight",
  answer: "bg-answer",
  waiting: "bg-highlight",
  speaking: "bg-foreground",
  held: "bg-foreground/35",
  trouble: "bg-warn",
  offline: "bg-warn",
  broken: "bg-destructive",
}

/** As a board's move: the whole ring breathing or pulsing. Waiting moves light by light. */
const MOVES: Partial<Record<BindleLight, string>> = {
  speaking: "motion-safe:animate-ring-breathe",
  offline: "motion-safe:animate-ring-pulse",
}

/** What each says, for those who do not see it. */
const SAYS: Record<BindleLight, string> = {
  idle: "off",
  listening: "listening",
  answer: "listening for the answer to what it asked",
  waiting: "Hobo is working on it",
  speaking: "speaking",
  held: "holding the reply while someone talks",
  trouble: "something was not done",
  offline: "offline",
  broken: "turned away",
}

const COUNT = 7
const RADIUS = 8 // px, of the 22 px ring, to the middle of each 5 px light: apart, as on a board

/** A bindle's ring of lights, as a board shows them, for every bindle: the Mac's has
 * none of its own. */
export function Ring({ light }: { light: BindleLight }) {
  return (
    <span
      role="img"
      aria-label={"Lights: " + SAYS[light]}
      title={SAYS[light]}
      className={cn("relative inline-block size-5.5 shrink-0", MOVES[light])}
    >
      {Array.from({ length: COUNT }, (_, i) => {
        // From the top, clockwise, the way the one going round goes.
        const angle = (2 * Math.PI * i) / COUNT
        return (
          <i
            key={i}
            className={cn(
              "absolute size-1.25 rounded-full",
              COLOUR[light],
              light === "waiting" && "motion-safe:animate-ring-chase"
            )}
            style={{
              left: `calc(50% + ${RADIUS * Math.sin(angle)}px - 2.5px)`,
              top: `calc(50% - ${RADIUS * Math.cos(angle)}px - 2.5px)`,
              // Each a seventh of a turn after the one before: the bright one goes round.
              animationDelay:
                light === "waiting" ? `${i / COUNT - 1}s` : undefined,
            }}
          />
        )
      })}
    </span>
  )
}
