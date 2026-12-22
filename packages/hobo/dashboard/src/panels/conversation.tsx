import { MessagesSquare } from "lucide-react"
import { useEffect, useState } from "react"

import { Button } from "@/components/ui/button"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet"
import type { Bindle, Transcript } from "@/lib/state"

/** A bindle, or the Telegram chat: what has a conversation to open. */
type Talker = Pick<Bindle, "name" | "talk">
import { cn } from "@/lib/utils"

type Message = Transcript["messages"][number]

const WHO: Record<Message["role"], string> = {
  user: "heard",
  assistant: "Hobo",
  tool: "a tool answered",
}

function One({ message }: { message: Message }) {
  return (
    <li
      className={cn(
        "rounded-lg border p-2.5",
        message.role === "user" && "bg-muted/60",
        message.role === "tool" && "border-dashed"
      )}
    >
      <div className="mb-1 text-xs text-muted-foreground">
        {WHO[message.role]}
      </div>
      {message.calls.map((call, n) => (
        <div key={n} className="font-mono text-xs wrap-anywhere">
          <span className="font-medium">{call.name}</span>{" "}
          <span className="text-muted-foreground">{call.arguments}</span>
        </div>
      ))}
      {message.content && (
        <p
          className={cn(
            "wrap-anywhere whitespace-pre-wrap",
            message.role === "tool" && "font-mono text-xs text-muted-foreground"
          )}
        >
          {message.content}
        </p>
      )}
    </li>
  )
}

/** Asks Hobo for the conversation while it is open, and again when a message has
 * been added to it. */
function useTranscript(bindle: Talker, open: boolean) {
  const [found, setFound] = useState<Transcript | null>(null)
  const [failed, setFailed] = useState(false)
  const { name } = bindle
  // Asked again after each turn. The count of messages alone stayed the same when the
  // oldest half was dropped and grew back to it, and the old one was left showing.
  const { messages, used, rude } = bindle.talk

  useEffect(() => {
    if (!open) return
    let gone = false
    fetch("conversation/" + encodeURIComponent(name), { cache: "no-store" })
      .then((answer) => {
        if (!answer.ok) throw new Error(String(answer.status))
        return answer.json()
      })
      .then((transcript: Transcript) => {
        if (gone) return
        setFound(transcript)
        setFailed(false)
      })
      .catch(() => !gone && setFailed(true))
    return () => {
      gone = true
    }
  }, [open, name, messages, used, rude])

  return { found, failed }
}

/** A button that opens what the model holds of the bindle's conversation: why it
 * answered as it did is usually in there. */
export function Conversation({ bindle }: { bindle: Talker }) {
  const [open, setOpen] = useState(false)
  const { found, failed } = useTranscript(bindle, open)
  return (
    <Sheet open={open} onOpenChange={setOpen}>
      <SheetTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          className="ml-auto text-muted-foreground"
          aria-label={`The conversation with ${bindle.name}`}
          title="The conversation, as the model is given it"
        >
          <MessagesSquare />
        </Button>
      </SheetTrigger>
      <SheetContent className="gap-0 sm:max-w-xl">
        <SheetHeader>
          <SheetTitle>The conversation with {bindle.name}</SheetTitle>
          <SheetDescription>
            As the model is given it with the next command: the prompt, then
            what was heard, what the tools answered and what Hobo said.
          </SheetDescription>
        </SheetHeader>
        <div className="grid gap-3 overflow-y-auto px-4 pb-4 text-sm">
          {failed && (
            <p className="text-destructive">
              Hobo did not give it: the bindle may have gone.
            </p>
          )}
          {found && (
            <>
              <details className="rounded-lg border p-2.5">
                <summary className="cursor-pointer text-xs text-muted-foreground">
                  The prompt before it ({found.system.length} characters)
                </summary>
                <pre className="mt-2 font-mono text-xs/relaxed wrap-anywhere whitespace-pre-wrap">
                  {found.system}
                </pre>
              </details>
              {found.messages.length ? (
                <ol className="grid gap-2">
                  {found.messages.map((message, n) => (
                    <One key={n} message={message} />
                  ))}
                </ol>
              ) : (
                <p className="text-muted-foreground italic">
                  Nothing has been said yet, or it was long enough ago to have
                  been forgotten.
                </p>
              )}
            </>
          )}
        </div>
      </SheetContent>
    </Sheet>
  )
}
