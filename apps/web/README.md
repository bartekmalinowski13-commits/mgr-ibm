# web (`@bomagent/web`)

The BOM Agent single-page app (ADR-0014: React, Vite, TanStack Router/Query/Table,
Tailwind, components from `@bomagent/ui`), following `docs/design/UX_GUIDELINES.md`.

- **Responsibility:** the user interface of the SaaS: sign-in (mock IdP locally, Cognito in
  AWS from M6, e-mail + password through Supabase Auth when `/config.json` has
  `auth.mode = "supabase"`), organisation onboarding and switching, projects and uploads (with a collapsible parse report per file), new run
  (variant A / B / both; with `research_mode: false` in `/config.json`, i.e. on-prem, only variant B and
  no variant badges), live run progress (SSE over fetch), BOM table with the
  provenance stripe, a "Needs review" queue (errors, warnings, missing MPN/manufacturer/value; J/K
  move within it) and item panel (rationale, knowledge-base sources, findings,
  correction as a new version), CSV export, audit log with chain verification, settings
  (members, invitations, API keys, usage and limits, SSO placeholder). PL + EN + DE.
- **Languages:** `src/locales/{pl,en,de}.json`; the sidebar button cycles pl, en, de, and a German browser
  starts in German. `de.json` is a machine-drafted translation pending native review. Every key of
  `en.json` must exist in `pl.json` and `de.json` with the same `{{placeholders}}`
  (`src/lib/i18n.test.ts`).
- **Talks to:** only the `/v1` API through the typed `@bomagent/api-client`.
- **Errors and retries:** `problemMessage()` localises problems by slug, else the server detail,
  else a message for the HTTP status (413, 429, 5xx, generic). Creating requests reuse one
  idempotency key per user intent (`lib/idempotency.ts`): a retry of the same form replays, a
  changed form or a submit after success gets a new key. Destructive admin actions confirm first.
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

## Sign-in with your identity provider

The SPA reads its auth configuration from the server's `/config.json`. For any OpenID Connect
provider (Microsoft Entra ID, AD FS, Keycloak, Authentik) the server emits:

```json
{"auth": {"mode": "oidc", "issuer": "https://idp.example/realms/acme", "clientId": "...",
          "redirectUri": "https://app.example/auth/callback", "scopes": "openid email profile"}}
```

- The SPA is a public client: authorization code flow with PKCE (S256), `state` and `nonce`; no
  client secret. Register the client at the provider as a public/SPA client.
- Endpoints come from `<issuer>/.well-known/openid-configuration`; its `issuer` must equal the
  configured one exactly and endpoints must be https (http only for a localhost/private-network
  development issuer, and then on the issuer's own origin).
- Register `redirectUri` (`https://<host>/auth/callback`) as an allowed redirect URI, and the
  `/login` URL as an allowed post-logout redirect URI if the provider has an end-session endpoint.
- `scopes` is optional (default `openid email profile`). Entra ID (and some others) return a
  refresh token only with the `offline_access` scope; without it the session ends when the ID
  token expires.
- The legacy Amazon Cognito config (`domain` instead of `issuer`) keeps working.

## Test
```bash
pnpm --filter @bomagent/web typecheck test lint
just e2e        # Playwright scenarios from docs/platform/TESTING.md + axe (WCAG 2.2 AA)
# ADR-0019 screens against a mocked API (no stack): axe at 1440/375 px + screenshots
pnpm --filter @bomagent/web exec playwright test e2e/visual.spec.ts
# VISUAL_DIR=<dir> writes the screenshots elsewhere; PW_CHROMIUM_PATH=<chrome> uses a
# pre-installed browser of another Playwright build
```
