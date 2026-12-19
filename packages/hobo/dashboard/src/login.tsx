import { useState, type FormEvent } from "react"

import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Input } from "@/components/ui/input"

/** Asks a browser on another machine for Hobo's token, once: Hobo answers with a
 * cookie that lets it see the rest, which this page cannot read and which is not the
 * token (`_login` in `dashboard.py`). */
export function Login({ onIn }: { onIn: () => void }) {
  const [token, setToken] = useState("")
  const [trouble, setTrouble] = useState("")
  const [asking, setAsking] = useState(false)

  async function give(event: FormEvent) {
    event.preventDefault()
    setAsking(true)
    setTrouble("")
    try {
      const answer = await fetch("login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      })
      if (answer.ok) onIn()
      else
        setTrouble(
          answer.status === 401
            ? "That is not Hobo's token."
            : `Hobo answered ${answer.status}.`
        )
    } catch {
      setTrouble("Hobo does not answer.")
    } finally {
      setAsking(false)
    }
  }

  return (
    <div className="mx-auto grid min-h-svh max-w-sm content-center px-5 py-8 text-sm">
      <Card className="shadow-none [--card-spacing:--spacing(5)]">
        <CardHeader>
          <CardTitle className="text-2xl font-semibold tracking-tight">
            Hobo
          </CardTitle>
          <CardDescription>
            What Hobo hears and says is shown to those who give its token:{" "}
            <code>token</code> under <code>[server]</code> in its{" "}
            <code>secrets.toml</code>. This browser is asked once.
          </CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4">
          <form onSubmit={give} className="grid gap-3">
            {/* For the password manager, which keeps a password under a name. */}
            <input
              type="text"
              name="username"
              autoComplete="username"
              value="Hobo"
              readOnly
              hidden
            />
            <Input
              type="password"
              name="password"
              autoComplete="current-password"
              aria-label="Hobo's token"
              placeholder="Token"
              autoFocus
              value={token}
              aria-invalid={trouble !== "" || undefined}
              onChange={(event) => setToken(event.target.value)}
            />
            {trouble && <p className="text-destructive">{trouble}</p>}
            <Button type="submit" disabled={asking || token === ""}>
              Open the dashboard
            </Button>
          </form>
          {location.protocol === "https:" && (
            <p className="text-muted-foreground">
              Install{" "}
              <a href="hobo-ca.crt" className="text-foreground underline">
                Hobo's certificate
              </a>{" "}
              on this device once, and the browser knows it is Hobo it talks to.
              The README says how.
            </p>
          )}
        </CardContent>
      </Card>
    </div>
  )
}
