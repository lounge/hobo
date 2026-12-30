# The dashboard's page

The page Hobo's dashboard serves: React, Tailwind and [shadcn/ui](https://ui.shadcn.com),
built with Vite. The built page is in git (`../src/hobo/dashboard_dist/`), so Hobo runs
without Node. Needs Node 24 (`.node-version`).

```sh
npm install
npm run dev      # live reload, showing what a running Hobo sends
npm run build    # into ../src/hobo/dashboard_dist/: commit it with the change
npm run lint     # ESLint with the types, and Prettier's check
npm run format   # Prettier, which leaves shadcn's src/components/ui/ as it was added
npm run typecheck
npm test         # Vitest: what src/lib/ works out, where the clocks change
```

`npm run dev` reads Hobo's dashboard at `http://127.0.0.1:8767` (start `uv run hobo
--dry-run` first), or at `HOBO_DASHBOARD`. A dashboard served beyond its machine is HTTPS
and asks other machines for the token (`src/login.tsx`); tell Node to trust Hobo's
certificate:

```sh
HOBO_DASHBOARD=https://localhost:8767 \
NODE_EXTRA_CA_CERTS=../../../config/hobo-ca.pem npm run dev
```

- `src/lib/state.ts`: the shape of what Hobo shows, and the `/events` stream it comes by
  (everything once, then each change: `merge`). A field added to `Dashboard.state` in
  `dashboard.py` goes here too, with its type: `test_dashboard.py` compares the two,
  field by field and type by type.
- `src/lib/format.ts`: times, days and the time to a turn's first word (`firstWord`), one
  way for the whole page; `agenda.ts` the calendar's days; `keys.ts` React's keys for
  rows, by what each is. Each has its `.test.ts` beside it.
- `src/panels/`: one file per part of the page, each in a `Guard`. A panel of what the
  home is doing (Timers, Playing, Calendar) returns `null` while it has nothing to show,
  and comes as it does; one about Hobo itself (Bindles, Home, Tools, Turns, Log) says
  that it is empty.
- `src/components/`: the page's own parts. `ring.tsx` is a bindle's ring of lights (as
  `firmware/main/lights.c`); `guard.tsx` keeps a part that fails from taking the page down;
  `tip.tsx` is a tooltip a tap opens too, as Radix's does not on a phone; `warn-badge.tsx`
  the amber word for what is not as it should be.
- `src/components/ui/`: shadcn's, added with `npx shadcn@latest add <name>`, never edited
  by hand.
- `src/assets/`: the page's icon, 64 px for the tab and 180 px for a phone's home screen
  (`index.html` links both; Vite puts them in `assets/`, which Hobo serves without the
  token, as the login page needs them too). Made from a larger picture, squared, with
  `sips -z`.

Black and white; cyan (`--highlight`) for what is alive or lit; violet (`--answer`) for a
bindle listening for an answer, as on a board, and for the chart's second part beside cyan;
amber and red for what is wrong. A state is never told by its colour alone: a word or an
icon goes with it ("listening for the answer", "not done", "playing", "now", a failed
call's cross).

The content policy (`POLICY` in `dashboard.py`) lets the page fetch from Hobo alone, so
fonts and icons come from npm, built in. Everything shown was said in a room or written by
a model, so it goes in as text only: no `dangerouslySetInnerHTML` (`test_dashboard.py`
checks).
