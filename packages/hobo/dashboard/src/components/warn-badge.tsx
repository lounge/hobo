import type { ReactNode } from "react"

import { Badge } from "@/components/ui/badge"

/** A word in amber beside what it is said of, for what is not as it should be: a bindle
 * in rude mode or offline, the pretend home, a model that thinks. Said in a word, not by
 * its colour alone. */
export function WarnBadge({ children }: { children: ReactNode }) {
  return (
    <Badge variant="outline" className="border-warn/50 text-warn">
      {children}
    </Badge>
  )
}
