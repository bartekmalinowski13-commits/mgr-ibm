# web (`@bomagent/web`)

The BOM Agent single-page app (ADR-0014: React, Vite, TanStack Router/Query/Table,
Tailwind, components from `@bomagent/ui`), following `docs/design/UX_GUIDELINES.md`.

- **Responsibility:** the user interface of the SaaS: sign-in (mock IdP locally, Cognito in
  AWS from M6, e-mail + password through Supabase Auth when `/config.json` has
  `auth.mode = "supabase"`), a public privacy notice at `/privacy`, organisation onboarding and switching, projects and uploads, new run
  (variant A / B / both), live run progress (SSE over fetch), BOM table with the
  provenance stripe and item panel (rationale, knowledge-base sources, findings,
  correction as a new version), CSV export, audit log with chain verification, settings
  (members, invitations, API keys, usage and limits, SSO placeholder). PL + EN.
- **Sign-in edge cases (Supabase):** e-mail link results in the URL fragment are read in
  `router.tsx` before the router is created (it patches `window.history`; covered by
  `router.fragment.test.tsx` and the mocked `e2e/auth-return.spec.ts`). A failed token refresh
  ends the session at once only when the server refuses it (400/401/403); other failures are
  retried with backoff while the access token lives and for about two minutes (loading state)
  after it, then the sign-in page says the session expired.
  Sign-up answers the same for a new and a registered address, and the confirmation e-mail
  can be sent again.
- **Talks to:** only the `/v1` API through the typed `@bomagent/api-client`.
- **Errors and retries:** `problemMessage()` localises problems by slug, else the server detail,
  else a message for the HTTP status (413, 429, 5xx, generic). Creating requests reuse one
  idempotency key per user intent (`lib/idempotency.ts`): a retry of the same form replays, a
  changed form or a submit after success gets a new key. Destructive admin actions confirm first.
- **Live run view:** only a terminal status ends a run. The event stream may stop early
  (deploy, timeout, network), so the run is polled until it is over (every 10 s as a safety net
  while the stream is healthy, every 3-5 s once it ended early; a watched pair makes about 24
  requests a minute of the 120 allowed per user); with "both" the status chip
  and Stop cover both runs. The A/B comparison opens on runs of one design version and warns when
  the picked runs read different ones.
- **Words, not codes:** a rejected file shows the reason for its ingest error code
  (`projects.fileErrors.*`; `lib/fileErrors.test.ts` reads the codes from the Python sources, so a
  new parser code needs a PL and EN message), audit codes and field names are translated, and
  people are shown by member name, never by subject id (`lib/people.ts`);
  the audit log names a removed member by the e-mail recorded in its events. New run waits for a
  newer draft that is still being checked instead of preselecting an older version.
  `locales.test.ts` checks that every literal `t("...")` key exists.
- **CSV:** in the Polish UI the BOM and comparison exports use `;` (the API's
  `delimiter=semicolon`), otherwise `,`.
- **Design:** "fabrication drawing" structure (ADR-0019) in the BMP brand (ADR-0020): every
  screen is a drawing sheet with a title block; tokens in `src/styles.css` (Mgła / white sheet /
  Oberżyna ink, Oberżyna board panel with copper holes, provenance deep lavender = LLM agent,
  deep copper = rule, grey = design file, ink = person, also coded by glyph shape); Instrument
  Sans only (self-hosted in `src/fonts/`, tabular figures for technical data), BMP logo in
  `screens/BmpLogo.tsx`. Component preview: `/design`. Screens: Start, run (`/runs/:id`, sheet
  2), BOM (`/runs/:id/bom`, sheet 3), A/B comparison (sheet 4).

## Run locally
```bash
# API + workers + fresh database on :8000 (needs PostgreSQL 16 + pgvector)
BOMAGENT_DEV_ADMIN_URL=postgresql+psycopg://postgres:...@localhost:5432/postgres \
  uv run python tools/devstack.py
pnpm --filter @bomagent/web dev          # http://127.0.0.1:5173, proxies /v1 to :8000
```
The compose stack (`just up-core`) also serves the API on :8000 and works the same way.

## Test
```bash
pnpm --filter @bomagent/web typecheck test lint
just e2e        # Playwright scenarios from docs/platform/TESTING.md + axe (WCAG 2.2 AA)
# ADR-0019 screens against a mocked API (no stack): axe at 1440/375 px + screenshots
pnpm --filter @bomagent/web exec playwright test e2e/visual.spec.ts
# VISUAL_DIR=<dir> writes the screenshots elsewhere; PW_CHROMIUM_PATH=<chrome> uses a
# pre-installed browser of another Playwright build
```
