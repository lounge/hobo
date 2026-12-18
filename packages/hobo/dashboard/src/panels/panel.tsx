import type { ReactNode } from "react"

import {
  Card,
  CardAction,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"

/** One titled part of the page. The title is small and quiet: what is in the panel
 * is what is looked at. */
export function Panel({
  title,
  action,
  children,
}: {
  title: string
  /** Something to work the panel with, or a word about it, at its top right. */
  action?: ReactNode
  children: ReactNode
}) {
  return (
    <Card className="min-w-0 shadow-none [--card-spacing:--spacing(5)]">
      <CardHeader>
        <CardTitle className="text-xs font-medium tracking-widest text-muted-foreground uppercase">
          {title}
        </CardTitle>
        {action && <CardAction>{action}</CardAction>}
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  )
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="text-muted-foreground">{children}</p>
}
