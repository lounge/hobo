# The dashboard's page

The page Hobo's dashboard serves: React, Tailwind and [shadcn/ui](https://ui.shadcn.com),
built with Vite. The built page is in git (`../src/hobo/dashboard_dist/`), so Hobo runs
without Node. Needs Node 24 (`.node-version`).

```sh
npm install
npm run dev      # live reload, showing what a running Hobo sends
npm run build    # into ../src/hobo/dashboard_dist/: commit it with the change
npm run lint
npm run typecheck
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
  (everything once, then each change). A field added to `Dashboard.state` in
  `dashboard.py` goes here too.
- `src/panels/`: one file per part of the page, each in a `Guard`. A panel of what the
  home is doing (Timers, Playing, Calendar) returns `null` while it has nothing to show,
  and comes as it does; one about Hobo itself (Bindles, Home, Tools, Turns, Log) says
  that it is empty.
- `src/components/`: the page's own parts. `ring.tsx` is a bindle's ring of lights (as
  `firmware/main/lights.c`); `guard.tsx` keeps a part that fails from taking the page down.
- `src/components/ui/`: shadcn's, added with `npx shadcn@latest add <name>`, never edited
  by hand.

Black and white; cyan (`--highlight`) for what is alive or lit; violet (`--answer`) for a
bindle listening for an answer, as on a board, and for the chart's second part beside cyan;
amber and red for what is wrong.

The content policy (`POLICY` in `dashboard.py`) lets the page fetch from Hobo alone, so
fonts and icons come from npm, built in. Everything shown was said in a room or written by
a model, so it goes in as text only: no `dangerouslySetInnerHTML` (`test_dashboard.py`
checks).
