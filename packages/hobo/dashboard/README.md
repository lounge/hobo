# The dashboard's page

The web page Hobo's dashboard serves: React, Tailwind and
[shadcn/ui](https://ui.shadcn.com), built with Vite. Hobo itself needs none of it to
run: the built page is in git, at `../src/hobo/dashboard_dist/`, and `dashboard.py`
serves it from there.

Needs Node 24 (`.node-version`).

```sh
npm install
npm run dev      # the page with live reload, showing what a running Hobo sends
npm run build    # into ../src/hobo/dashboard_dist/; commit what it writes with the change
npm run lint
npm run typecheck
```

`npm run dev` asks Hobo's dashboard at `http://127.0.0.1:8767`, so start Hobo first
(`uv run hobo --dry-run`). `HOBO_DASHBOARD` names another address. A dashboard served
beyond its machine is HTTPS, and Node is told to trust Hobo's certificate:

```sh
HOBO_DASHBOARD=https://localhost:8767 \
NODE_EXTRA_CA_CERTS=../../../config/hobo-ca.pem npm run dev
```

Served so, it asks other machines for Hobo's token first (`src/login.tsx`).

- `src/lib/state.ts` holds the shape of what Hobo shows and listens to the stream
  it arrives by (`/events`: everything once, then each part as it changes). A
  field added to `Dashboard.state` in `dashboard.py` is added there too.
- `src/panels/` has one file for each part of the page.
- `src/components/` has the page's own parts: `ring.tsx` is a bindle's ring of
  lights, as a board's (`firmware/main/lights.c`), and `guard.tsx` keeps a part
  that fails from taking the page with it.
- `src/components/ui/` are shadcn's components, added with
  `npx shadcn@latest add <name>` and not edited by hand.

The page is served under a content policy that lets it fetch from nowhere but Hobo
(`POLICY` in `dashboard.py`): fonts and icons come from npm packages and are built in,
and nothing is loaded from a CDN.

Everything shown was said in a room or written by a model, so it is only ever put in
as text: no `dangerouslySetInnerHTML`.
