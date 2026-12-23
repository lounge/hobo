import { useRef, useState, type ComponentProps, type ReactNode } from "react"

import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip"

/** A tooltip that a tap opens too, and a second tap, or one elsewhere, closes. Radix's
 * opens on hover and focus alone, by design, so on a phone what a timer does, or where an
 * event is, could not be seen at all. A click does the same with a mouse, which hovering
 * has opened it for already: it pins it, or closes it.
 *
 * `children` is the one element it is about, which is to take focus (`tabIndex`), so
 * that it opens to the keyboard as well. */
export function Tip({
  tip,
  side = "right",
  className,
  children,
}: {
  tip: ReactNode
  side?: ComponentProps<typeof TooltipContent>["side"]
  className?: string
  children: ReactNode
}) {
  const [open, setOpen] = useState(false)
  // Whether it was open as the tap began: Radix closes it then, and the click after is
  // to leave it closed, not to open it again.
  const wasOpen = useRef(false)
  return (
    <Tooltip open={open} onOpenChange={setOpen}>
      <TooltipTrigger
        asChild
        onPointerDown={() => {
          wasOpen.current = open
        }}
        onClick={(event) => {
          event.preventDefault() // or Radix closes it at every click
          setOpen(!wasOpen.current)
        }}
      >
        {children}
      </TooltipTrigger>
      <TooltipContent side={side} className={className}>
        {tip}
      </TooltipContent>
    </Tooltip>
  )
}
