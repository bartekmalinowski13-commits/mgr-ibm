# all-in-one (`bomagent_allinone`)

**Responsibility:** the single process of the lightweight **Supabase pilot** deployment
(`deploy/supabase/`). AWS stays the primary deployment with separate services; this
package only composes them.

| Part | How |
|---|---|
| API | `bomagent_api.create_app` unchanged, incl. the maintenance loop (outbox relay, stuck-run reaper, daily audit anchors) |
| Roles | `BOMAGENT_ROLE`: `all` (default: everything in one process), `web` (API + SPA + maintenance, no consumers; readiness has no "workers" check), `worker` (consumers + dead-letter purge only: no SPA or sign-in config, no maintenance loop). Web and worker report as `bomagent-allinone-web` / `-worker`. A worker process still serves the `/v1` API on its port - give its Fly group no public service and size `BOMAGENT_DB_POOL_SIZE` per group (each process opens its own pools: Supavisor session limits). Web must stay always on: the outbox relay, reaper and anchor export live there. A missing worker group is **not** visible in the web `/readyz` - check the worker group's own `/readyz` |
| Parser | `BOMAGENT_PARSER_MODE`: `inprocess` (default: the worker starts the sandboxed parse child itself) or `spool` (needs `BOMAGENT_PARSER_SPOOL_DIR`: the worker writes jobs to that directory and waits for the separate `BOMAGENT_ROLE=parser` process, which runs the same sandboxed parse and needs no database URL, key or network; it refuses to start if one is set). `python -m bomagent_allinone healthcheck` is its container health check. See ADR-0026 |
| Queues | `PostgresQueue` (`app.queue_messages`, migration 0013) for `ingest`, `runs`, `kb`: the API inserts with the app role, the in-process consumers read with the platform role; handlers run in the message's tenant context with the app role (RLS) |
| Workers | ingest (`IngestWorker`), agent (`RunWorker`), KB indexer (`KbIndexer`) - the same handlers as the AWS services; design files are parsed in the resource-limited sandbox (`bomagent_cad.sandbox`); one message at a time per queue; a dead-letter purge after 14 days |
| SPA | files from `BOMAGENT_STATIC_DIR` (`apps/web/dist`), SPA fallback to `index.html` for non-`/v1` GET paths (a missing file with an extension -> 404), hashed `assets/` cached immutably, `index.html` `no-cache`, CSP `default-src 'self'` with `connect-src` limited to the own origin, the Supabase project, the OIDC issuer origin (`auth_mode=oidc`; `BOMAGENT_OIDC_ISSUER` must be a clean `https://` origin, or `http://` for a private host, else startup fails; an IdP whose token, JWKS or userinfo endpoints live on other hosts needs those origins in `BOMAGENT_CSP_CONNECT_SRC`) and the extra origins of `BOMAGENT_CSP_CONNECT_SRC` (space separated; each `https://host[:port]`, or `http://` with a private host; anything else, e.g. `;`, `'unsafe-eval'`, wildcards or paths, fails startup). Every SPA and API response also carries `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, a restrictive `Permissions-Policy`, `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Resource-Policy: same-origin` |
| `/config.json` | `{"auth":{"mode":"supabase","url":...,"anonKey":...}}` from `BOMAGENT_SUPABASE_URL` / `BOMAGENT_SUPABASE_ANON_KEY` (the anon key is public by design); `{"auth":{"mode":"local"}}` with `BOMAGENT_AUTH_MODE=local` (local/test only); `{"auth":{"mode":"oidc","issuer":...,"clientId":...,"redirectUri":...,"scopes":...}}` with `BOMAGENT_AUTH_MODE=oidc` and no Supabase URL: issuer = `BOMAGENT_OIDC_ISSUER` (the one the API validates tokens of), `BOMAGENT_OIDC_CLIENT_ID` (required), `BOMAGENT_OIDC_REDIRECT_URI` (required outside local/test; in local/test it defaults to `<request origin>/auth/callback`, derived from the Host header), `BOMAGENT_OIDC_SCOPES` (default `openid profile email`); 404 when neither. With `BOMAGENT_SUPABASE_URL` set Supabase wins and a startup warning names the ignored OIDC settings. Every shape also carries `mode`, `llm`, `embeddings` and `research_mode` (`BOMAGENT_RESEARCH_MODE`, default `true` = the SPA offers the A/B variant choice and variant badges; `false` = it hides them and starts variant B; the API, `bomagent experiment` and stored runs do not change; the on-prem bundle sets `false`) |
| Health | `/healthz` (liveness), `/readyz` (database + all consumer tasks alive) |
| Security posture | at startup one `security_posture` log event (WARNING when anything is weak, else INFO); deliberately NOT in the unauthenticated `/readyz` (logged only). Fields: `environment`, `auth_mode`, `object_store` (`s3`/`fs`/`memory`), `queue`, `llm` (`gateway`/`fake`/`none`), `embeddings` (`gateway`/`hashing`/`none`), `malware_scanner` (`clamd`/`eicar-only`/`none`), `audit_anchors` (`none`/`file`/`s3`), `client_ip_header`, `mfa_enforced` (booleans). Values only, never secrets. WARNING = memory store/queue, fake or missing LLM, EICAR-only or no scanner, no anchors, no client IP header, or a `local`/`test`/`dev` environment (`bomagent_allinone.posture`) |
| Image default | the Docker image sets `BOMAGENT_ENVIRONMENT=prod` (secure by default, ADR-0022); demo and dev runs set `local`/`dev` explicitly |
| LLM | the EU LLM gateway when `BOMAGENT_LLM_GATEWAY_URL`/`_KEY` are set (existing gateway settings, no new provider code); otherwise the deterministic fake provider (logged as `llm_fake_provider`) |

## Public interface

- `bomagent_allinone.app.Settings` - `bomagent_api.app.Settings` plus `supabase_url`,
  `supabase_anon_key`, `static_dir`, `start_workers`, `db_pool_size`,
  `dead_letter_retention_s`, `use_docling`. Defaults are Supabase's: queue backend
  `postgres` (the only one accepted), OIDC audience `authenticated`, issuer and JWKS
  derived from `supabase_url` (`/auth/v1`, `/auth/v1/.well-known/jwks.json`), algorithms
  `ES256`/`RS256`, `user_metadata.email_verified`, names from `user_metadata.full_name` /
  `user_metadata.name`.
- `bomagent_allinone.app.create_app(settings, *, engine, platform_engine, store, chat, kb,
  retriever_factory)` - injectable for tests.
- `python -m bomagent_allinone [serve|migrate|bootstrap|seed-kb]` - serve (default); `migrate` =
  `bomagent-migrate upgrade`; `bootstrap` = `bomagent-migrate bootstrap`; `seed-kb` = the
  sample datasheets (`bomagent_api.samples.catalog.sample_datasheets`) into the **global** KB
  corpus with the platform role (`bomagent_allinone.seed_kb`): idempotent, sandboxed
  extraction, gateway embeddings (the fake embeddings are refused outside local/test).

Environment variables and secrets: `deploy/supabase/README.md`.

## Egress policy (ADR-0024, proposed)

`BOMAGENT_EGRESS_POLICY=local-only` (default `eu`) and `BOMAGENT_EGRESS_ALLOWED_HOSTS` come from the
API settings (see `services/api/README.md`). Outside local/test the gateway URL (and
`BOMAGENT_SUPABASE_URL`) normally must be `https://`; under `local-only` an `http://` URL is
accepted when the host is private or allow-listed. Start-up fails when anything would leave the
plant (enabled hosted model, public endpoint, no S3-compatible endpoint).

## Internal CA bundle

`BOMAGENT_CA_BUNDLE=/path/ca.pem` makes every outbound TLS client trust a private CA (model server,
S3-compatible store, IdP, SMTP relay). At start-up, before any client is created, it sets
`SSL_CERT_FILE` (stdlib `ssl`, httpx), `REQUESTS_CA_BUNDLE` and `AWS_CA_BUNDLE` (botocore) unless the
operator already set them; the log names the variables and the path. A missing file stops the start
with an error naming `BOMAGENT_CA_BUNDLE`. The split services get the same through
`bomagent_common.shutdown.serve`. By default (`BOMAGENT_CA_BUNDLE_MODE=append`) the internal CA is added to the public roots, so
hosted endpoints keep working; `replace` trusts the internal CA only (air-gapped plants). Postgres keeps its own `BOMAGENT_DB_SSL_ROOT_CERT`.

## Testing

```bash
export BOMAGENT_TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5433/postgres
uv run pytest services/all-in-one     # in-process: upload a KiCad project, run variant B
```

The package registers its install checks (`settings`, `auth-config`, `egress-policy`) for `bomagent-ops check` through the entry-point group `bomagent.ops_checks` (`bomagent_allinone.ops_checks`).

## Backend-for-frontend session (`BOMAGENT_AUTH_SESSION=bff`, ADR-0027, proposed)

Off by default (`spa` = the SPA runs the OIDC flow and keeps the ID token in `sessionStorage`). With
`bff` the server runs the authorization-code flow (PKCE, `state`, `nonce`) and the browser holds only
the cookie `__Host-bomagent_session` (`Secure`, `HttpOnly`, `SameSite=Strict`, `Path=/`, no `Domain`);
no access, ID or refresh token reaches JavaScript or Web Storage. Needs `BOMAGENT_AUTH_MODE=oidc`,
`BOMAGENT_OIDC_ISSUER`, `BOMAGENT_OIDC_CLIENT_ID`, `BOMAGENT_OIDC_REDIRECT_URI` (outside local/test)
and `BOMAGENT_SESSION_KEY` (>= 32 random characters; `BOMAGENT_SESSION_KEY_FILE` works). Optional:
`BOMAGENT_OIDC_CLIENT_SECRET` (confidential client), `BOMAGENT_SESSION_IDLE_S` (1800),
`BOMAGENT_SESSION_ABSOLUTE_S` (28800). `BOMAGENT_OIDC_USERINFO_URL` and Supabase are not supported in this mode.

| Route | What |
|---|---|
| `GET /auth/login[?return_to=/path]` | 303 to the provider; PKCE verifier, state and nonce travel in a sealed, 10-minute cookie |
| `GET /auth/callback` | checks state and nonce, exchanges the code, creates the session (new id every login; the browser's old session is revoked), audits `auth.login` in each organisation of the user; failures redirect to `/login?error=signin_failed` |
| `GET /auth/session` | `{sub,email,name,csrfToken}` or 401 |
| `POST /auth/logout` | revokes the session, clears the cookie, audits `auth.logout`; returns `{endSessionUrl}` |

The refresh token is stored AES-GCM encrypted in `app.auth_sessions` (migration 0018) and used on the
server when the ID token expires; a failed refresh ends the session. `/v1` requests without an
`Authorization` header are authenticated by the cookie; POST/PUT/PATCH/DELETE also need `X-CSRF-Token`
(HMAC of the session id) and a matching `Origin` (403 `csrf-failed` otherwise). A bearer token (API
keys, CLI) always wins and is exempt. `/config.json` returns `{"auth":{"mode":"bff",...}}`. In this
mode `index.html` is served per response with a CSP nonce (`style-src 'self' 'nonce-...'`, no
`'unsafe-inline'`); the default mode keeps `'unsafe-inline'` for styles because the Radix dialog and
menu inject a `<style>` at run time.
