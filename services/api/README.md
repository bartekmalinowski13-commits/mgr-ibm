# api (`bomagent_api`)

Public REST API `/v1` (FastAPI) - contract: [`openapi.json`](openapi.json) (OpenAPI 3.1,
regenerate with `just openapi`; a test fails when it drifts).

## Endpoints
| Area | Endpoints |
|---|---|
| identity | `GET /v1/me`, `POST /v1/organizations` (onboarding with verified e-mail: caller becomes owner) |
| members | `GET /v1/members`, `PATCH/DELETE /v1/members/{sub}` (only owners touch the owner role; the last owner stays), `GET/POST /v1/invitations`, `DELETE /v1/invitations/{id}`, `POST /v1/invitations/accept` (secret token + verified matching e-mail) |
| API keys | `GET/POST /v1/api-keys`, `POST /v1/api-keys/{id}/rotate`, `DELETE /v1/api-keys/{id}` (admins; scope engineer/reviewer/viewer; secret shown once, SHA-256 stored) |
| projects | `GET/POST /v1/projects`, `GET /v1/projects/{id}`, `GET/POST /v1/projects/{id}/files` (multipart upload -> S3 tenant prefix -> `file.uploaded` for the sandboxed ingest-worker) |
| projects (lifecycle) | `PATCH /v1/projects/{id}` rename (not samples), `DELETE /v1/projects/{id}` (409 `file-in-use` while a run is queued/running), `DELETE /v1/projects/{id}/files/{file_id}` (draft versions only, 409 `revision-frozen` otherwise; a stored object is removed only when no version refers to it, under the tenant prefix only; audit `project.updated`/`project.deleted`/`file.deleted`) |
| design versions (ADR-0021) | `GET/POST /v1/projects/{id}/revisions` (new draft = copy of the latest version sharing its stored objects; 409 `draft-exists`, `sample-read-only`), `GET/PATCH /v1/projects/{id}/revisions/{rid}` (label/note; 409 `label-taken`), `GET/POST /v1/projects/{id}/revisions/{rid}/files`, `DELETE .../files/{fid}` (409 `revision-frozen`). The first run on a version freezes it (`revision.frozen`); `/v1/projects/{id}/files` lists the latest version and uploads into the draft, starting one when all versions are frozen. Audit `revision.created`/`revision.frozen`/`revision.renamed` |
| runs | `POST /v1/runs` (variant A/B, model from the catalogue) -> `run.requested` for agent-worker; `GET /v1/runs`, `GET /v1/runs/{id}`, `GET /v1/runs/{id}/events` (SSE; ends with `{"status": "shutdown"}` on SIGTERM so the process can stop, the client reconnects); `POST /v1/runs/{id}/cancel` (queued/running -> `failed`, error `cancelled by user`, audit `run.cancelled`); `POST /v1/runs/{id}/rerun` (same variant/runtime/model/requirements on the same design version). `POST /v1/runs` takes an optional `revision_id` (default: the latest ready version; 409 `revision-not-ready`); a run records `revision_id` and `input_files` (name, sha256, size) and BOM exports carry a `Design revision` column; `GET /v1/runs/{id}/bom.csv` and `bom.xlsx` take an optional `columns=<ids>` (comma-separated, order kept; ids: line, qty, refdes, value, footprint, package, manufacturer, mpn, description, dnp, decided_by, design_revision, kb_snapshot, demo; unknown id -> 422 `invalid-export-columns` listing the valid ids), and the XLSX has an "About" sheet (AI-assistance notice, run id, KB snapshot id, design revision id or `-`) |
| BOM | `GET /v1/runs/{id}/bom`, `GET /v1/runs/{id}/bom.csv`, `GET /v1/runs/{id}/bom.xlsx`, `GET /v1/runs/{id}/bom/versions` (history), `GET /v1/runs/{id}/bom/versions/{n}`, `GET /v1/runs/{id}/bom/diff?from_version=&to_version=`, `GET /v1/runs/{id}/evidence` (design-history evidence, permission `bom.export`: run id/variant/runtime/model ids/prompt versions/rule pack version/KB snapshot/design revision/input manifest name+sha256+size, BOM version id/number/content sha256, per-line provenance exactly as stored; JSON only, no file bytes; audit `run.evidence_exported`), `PATCH /v1/runs/{id}/bom/items/{line}` (new immutable version, user provenance, MPN correction stored as tenant knowledge) |
| SSO | `GET/PUT/DELETE /v1/sso` (owners/admins: SAML 2.0 or OIDC identity provider federated in Cognito; OIDC client secret goes to Cognito only), `POST /v1/sso/domains`, `POST /v1/sso/domains/{domain}/verify` (DNS TXT `_bomagent-verify.<domain>`), `DELETE /v1/sso/domains/{domain}`, `POST /v1/sso/discover` with `{"domain"}` only (public, sign-in screen; fixed minimum response time, per-IP limit; free-mail domains never match). First sign-in through the provider with a verified-domain e-mail creates the membership (default role); `enforce` requires SSO for those domains (owners exempt) and a sign-in at the provider within `BOMAGENT_SSO_MAX_AUTH_AGE_S` (default 8 h, `auth_time` claim, 0 = off; else 401 `reauth-required`). Provider names are random (`org-<24 hex>`, stored with the connection); public mailbox domains cannot be claimed (422 `domain-not-allowed`). See `bomagent_api.sso` |
| audit | `GET /v1/audit-events` (filters, opaque cursor), `GET /v1/audit-events/verify` |

## Conventions
- **Auth:** OIDC bearer JWT (issuer, audience, expiry, JWKS; required settings outside
  local/test). Locally/in tests a mock IdP (`auth_mode=local`, `POST /v1/dev/token`) -
  refused in any other environment. Claims are configurable for other IdPs (Supabase
  Auth in the Supabase pilot): `BOMAGENT_OIDC_EMAIL_CLAIM` (default `email`),
  `BOMAGENT_OIDC_EMAIL_VERIFIED_CLAIM` (default `email_verified`; dotted paths such as
  `user_metadata.email_verified`), `BOMAGENT_OIDC_NAME_CLAIMS` (JSON list of dotted
  paths, first non-empty wins; default `["name"]`), `BOMAGENT_OIDC_ALGORITHMS` (JSON
  list, default `["RS256"]`; only asymmetric algorithms are accepted - HS256 with a
  shared secret is refused at startup and at verification). Integrations use `Authorization: Bearer bomk_...`
  (organisation API key, bound to its organisation; not accepted by user-only endpoints
  such as `/v1/me`). Key and invitation lookups stay inside RLS (hash-matching policies).
- **Organisation:** header `X-Org-Id`; membership and roles are read from the database
  (`tenancy.memberships`), never trusted from the token. Non-member -> 403; objects of
  other organisations are invisible (RLS) -> 404.
- **RBAC:** `authz.POLICIES` (Cedar-style table: action -> roles owner/admin/engineer/reviewer/viewer).
- **Egress policy (ADR-0024, proposed):** `BOMAGENT_EGRESS_POLICY=eu` (default, unchanged) or
  `local-only` for air-gapped installs. Under `local-only`: local models are selectable outside
  local/test; `http://` is accepted for `oidc_jwks_url`, `oidc_userinfo_url` and `s3_endpoint_url`
  when the host is private (IP in a private range, single-label name, `.internal`/`.local`/`.lan`/
  `.home.arpa`, or listed in `BOMAGENT_EGRESS_ALLOWED_HOSTS`, comma separated; `.suffix` entries
  match a domain); and `create_app` fails at start-up (`RuntimeError`, naming settings and hosts,
  never values) when an enabled catalogue model is not `local`, when `llm_gateway_url`,
  `otel_exporter_otlp_endpoint`, `s3_endpoint_url`, `aws_endpoint_url`,
  `audit_anchor_endpoint_url`, `oidc_jwks_url`, `oidc_userinfo_url`, `smtp_host` (and the
  all-in-one `supabase_url`) is public, or when no S3-compatible endpoint is set outside
  local/test (the store would be AWS S3; `BOMAGENT_OBJECT_STORE_DIR` counts as an own store). Switch the hosted catalogue entries off with
  `disable_hosted: true` in the `BOMAGENT_CATALOG_OVERRIDE` file.
- **On-prem switches (T-06):** `BOMAGENT_ALLOW_ORGANIZATION_CREATION=false` closes self-service
  `POST /v1/organizations` (403 `organization-creation-disabled`; the installer / platform role
  still creates organisations; default `true`). `BOMAGENT_API_KEY_MAX_DAYS` (unset by default = no cap, expiry optional as before; the on-prem
  compose bundle sets it to 365) caps the lifetime of new API keys: a request without
  `expires_in_days` gets an expiry of the cap, a longer one is refused (422
  `api-key-expiry-too-long`), a shorter one is kept; existing keys are untouched and a rotation
  keeps the old expiry. The request schema itself allows at most 730 days. `BOMAGENT_MAX_UPLOAD_MB` (default 64) is the largest project file (413 `file-too-large`;
  the `Content-Length` guard uses the same value). The CAD parsers refuse files above their own
  `MAX_FILE_BYTES` (64 MiB, not configurable), so the effective limit is capped at 64 MiB and a
  larger value logs `upload_limit_capped` at start-up; raising it needs a parser change.
- **Step-up MFA (SEC-06, off by default):** `BOMAGENT_MFA_ENFORCED=true` makes `authz.MFA_ACTIONS`
  (member manage/invite, API key management, SSO management, organisation update) need a
  token that proves a second factor - top-level `aal` of `aal2`/`aal3` (Supabase after a TOTP
  challenge) or an RFC 8176 `amr` string in `BOMAGENT_OIDC_MFA_AMR_VALUES` (default `["mfa"]`;
  Cognito needs a pre-token-generation trigger to emit it). Otherwise 403 `mfa-required`
  and an `auth.mfa_required` audit event. `user_metadata` claims are never read; API keys
  are not subject to it. Enable it only after the admins have enrolled a factor.
- **Errors:** RFC 9457 `application/problem+json`; **idempotency:** `Idempotency-Key` on
  creating POSTs; **pagination:** opaque cursors; security headers on every response.
- Every mutation writes an audit event in the same transaction.
- **Uploads:** `Content-Length` required and checked before the body is read (64 MB);
  stored as `application/octet-stream`; a replaced file's old object is deleted.
  Uploads of an organisation are serialised by the tenant row lock, so two uploads of one
  name are deterministic (the later replaces the earlier, no orphaned object). Replacing
  a file while a run of the project is queued/running -> 409 `file-in-use`. The plan limits
  the total size of design files plus the organisation's current knowledge-base documents
  (`Plan.storage_bytes`, replaced files count once; over the limit -> 429 `quota-exceeded`,
  like the other plan limits). `POST /v1/kb/documents` stores the object before taking the
  tenant lock, then checks for a duplicate and the quota under it: a duplicate (same content)
  returns the existing document with 200, queues nothing and removes the new object.
- **Errors:** every error is `application/problem+json`; an unexpected exception is a 500
  `internal` problem (no stack trace, logged with the request id) that still carries the
  security headers. All list cursors are opaque (the audit log encodes `seq`); a malformed
  cursor -> 400 `invalid-cursor`. `GET /v1/members` is cursor-paginated like the others.
- **Concurrency:** idempotency keys are per user and serialised; BOM edits lock the run.
  The stored request hash covers method, path and body: the same key and body on another
  endpoint -> 422 `idempotency-mismatch`.
  Organisation creation re-counts the owned-organisation quota under a per-user advisory
  lock (`pg_advisory_xact_lock`), so concurrent requests cannot exceed it.
- **Event streams:** open run-progress streams (`GET /v1/runs/{id}/events`) are capped per
  API process (`sse_limits.StreamLimiter`: 5 per user, 25 per organisation) -> 429
  `rate-limited` with `Retry-After`; a slot is freed when the stream ends, the client
  disconnects or the unread body is collected. With N API instances the effective cap is
  N x 5 per user and N x 25 per organisation (no shared counter).
- **Invitation e-mail:** organisation names reject control characters and line breaks (422);
  the subject is reduced to one line, and any mailer error after the invitation commit is
  audited as `outcome: failed` (never a 500).
- **SSO without Cognito:** outside local/test, a deployment without Cognito settings (the
  Supabase pilot) uses `UnavailableIdentityProviders`: saving a connection is stored as
  `status: failed` with the reason, never reported as active.
- **Client address (SEC-03/04, T-36):** `BOMAGENT_CLIENT_IP_HEADER` names the edge header that
  carries the caller's address (`Fly-Client-IP`, `CloudFront-Viewer-Address`, `X-Real-IP`); unset =
  socket peer. `BOMAGENT_TRUSTED_PROXIES` (comma-separated CIDRs or bare addresses, default unset)
  restricts that header to requests whose socket peer is inside a listed range; any other peer is
  identified by its own address, so a spoofed header is ignored. With it set,
  `BOMAGENT_CLIENT_IP_HEADER=X-Forwarded-For` is allowed and resolved right to left (the client
  is the right-most entry that is not a trusted proxy; an empty element is skipped, a malformed entry
  stops the walk and the hop that appended it, or the peer, is used; a single-address header that
  appears twice is ambiguous and the peer is used). Without it
  `X-Forwarded-For` chains are never parsed. Per-IP rate limits and the audit `source_ip` use the
  same resolved address. The peer is the real socket peer: when the setting is set the service
  entrypoint runs uvicorn with `proxy_headers=False` (ignoring `FORWARDED_ALLOW_IPS`). An invalid
  CIDR, host bits (`10.0.0.1/8`) or `0.0.0.0/0` / `::/0` fail at start-up naming the setting; a
  list without `BOMAGENT_CLIENT_IP_HEADER` logs `trusted_proxies_without_client_ip_header`.
  IPv4-mapped IPv6 addresses count as IPv4.
- Secret settings (`smtp_password`, `oidc_userinfo_apikey`, `llm_gateway_key`, DB URLs) use
  `Field(repr=False)`.
- **Sample seeding** runs under the new organisation's tenant scope (`seed_samples` enters
  it), so the tenant-enforcing object store accepts the sample files.
- **Queues:** `BOMAGENT_QUEUE_BACKEND=sqs` (default; `BOMAGENT_{INGEST,RUNS,KB}_QUEUE_URL`,
  in-memory when unset in local/test) or `postgres` (`PostgresQueue` on
  `app.queue_messages`; the API only inserts, with the app role in the tenant's context).
  The outbox relay delivers to whichever backend is configured.
- **Maintenance loop:** each sweep runs only while holding a PostgreSQL session-level advisory lock
  (`MAINTENANCE_LOCK_KEY`), so with several web replicas one sweeps at a time and the others skip
  that sweep (DEBUG log `maintenance_sweep_skipped_not_leader`); outbox relay (a row is retried up to 10 times, then marked dead
  with `last_error` and logged as `outbox_message_dead`), deletion of sent outbox rows
  older than 7 days, stuck-run reaper (a `running` run idle - no start, takeover or checkpoint - for `run_timeout_s`), and the reaper of work whose queue message
  dead-lettered: project files still `uploaded` and KB documents still `pending`/`indexing`
  after visibility x max receives + 1 h become `failed` (`ingest.timeout` with a UI message
  / an error text), audited as `project.files_failed` / `kb.document.failed`.

## Sample projects

Every new organisation gets five `[Sample] ...` projects (KiCad 6/8/9, an EDIF netlist, a PDF
BOM table; CC0 data in `bomagent_api/samples/data`, also `evals/samples/`). Seeding runs under
the organisation's tenant context after `POST /v1/organizations` (best effort: it never fails
the creation): project row (`projects.sample_key`, migration 0014), files under the tenant
prefix, one outbox message per file so the sandboxed ingest-worker parses them like uploads,
audit events `project.created` and `org.samples_seeded`.

- **Idempotent:** a partial unique index `(tenant_id, sample_key)` lets a sample exist once per
  organisation; repeated or concurrent calls only add what is missing.
- **Re-add:** `POST /v1/samples` (owner) adds missing samples to an existing organisation; the
  web app shows "Add sample projects" on Home and Projects while the organisation has none.
- **Delete:** `DELETE /v1/projects/{id}` (owner/admin) works for any project (409
  `file-in-use` while a run is active); files, runs, BOM
  versions, pending outbox rows and stored objects go with it (object cleanup is best effort,
  the answer is always 204); the audit event records the counts. Sample projects are
  read-only: uploads are refused (409 `sample-read-only`). The ingest-worker skips a message
  whose project is gone.
- **Seeding details:** one ingest message per project, metered as uploads, shielded from
  client disconnects; `POST /v1/samples` is limited to 5 calls per minute per user.
- **Quota:** sample projects are **not** counted against the plan's project limit (and seeding is
  never refused); their files (about 100 KB) do count towards the storage limit.
- **Switch:** `BOMAGENT_SEED_SAMPLES` (`true`/`false`; unset = on in local/test/dev, off in
  staging/prod). Off also disables `POST /v1/samples` (404). The test suite pins it to `false`
  (root `conftest.py`) except in `tests/test_samples.py`.

## Structure (ARCH-04)

```
routers/        HTTP only: auth + RBAC (`require`), request parsing and size limits, response
                shaping, status codes. No SQL text, no business rules.
services/       use cases: the transaction (`tenant_transaction`), business rules (quota,
                state checks, 404/409), audit event and outbox message of one use case, plus
                post-commit delivery. Take explicit collaborators (engine, object store,
                queues, KB, catalogue, mailer) - never a `Request`.
repositories/   the SQL: SQLAlchemy Core statements over the `Table` definitions in
                `repositories/tables.py` (query metadata only; migrations own the schema),
                `text()` where a Table would be contrived (advisory locks, jsonb functions,
                `app.outbox`). Take an open tenant-scoped connection, hold no rules.
```

- Done for **projects, runs (BOM versions, evaluation, export), members/invitations and the
  knowledge-base document list** (`services/{projects,runs,members,kb}.py`,
  `repositories/{projects,runs,members,kb}.py`, shared `services/outbox.py`).
  Not yet moved (they still carry their SQL): `routers/{api_keys,audit,identity,sso,samples,
  exports}.py`; their remaining f-string statements are justified next to each `noqa: S608`
  (fixed column lists and constant predicates, values always bound).
- The dependency direction is enforced by import-linter (`just lint`): layers contract
  `routers > services > repositories` plus a rule that routers never import repositories.
  Routers do not import from each other; shared code lives in services.
- Limits that tests tune at run time (`MAX_PROJECT_FILES`, `MAX_PROJECT_BYTES`,
  `SSE_RECHECK_S`) are read in the router and passed to the service.
- Row-level security is untouched: every repository call runs on a connection opened by
  `tenant_transaction`, so tenant isolation does not depend on a repository remembering a filter.

## Testing
```bash
uv run pytest services/api                 # flow, roles, tenant boundaries, OpenAPI drift
uv run pytest services/api/tests/test_samples.py   # sample pack + seeding (PostgreSQL for the seeding tests)
uv run pytest -m contract services/api     # Schemathesis fuzzing against the contract
uv run lint-imports                        # routers > services > repositories
```
New SQL goes into a repository, a new rule or audit/outbox step into a service; the router
stays a thin adapter and is covered by the HTTP-level tests above.

## Organisation export (SEC-14)

`POST /v1/organizations/{id}/export` (owner/admin, signed-in users only, 5 per 24 h, idempotency key
supported) starts an async job; `GET .../export/{job_id}` shows its state and `.../download` returns a
5-minute signed link. Every step is audited (`org.export.requested/completed/failed/downloaded`).
Other organisation ids answer 404. Tests: `services/api/tests/test_org_export.py` (needs PostgreSQL).

## Prometheus `/metrics` (T-33)

Off by default (`404`). `BOMAGENT_METRICS_ENABLED=true` serves the Prometheus text format outside tenant authentication; `BOMAGENT_METRICS_TOKEN` (or `BOMAGENT_METRICS_TOKEN_FILE`) requires `Authorization: Bearer <token>` (constant-time compare, `401` otherwise). Responses are `Cache-Control: no-store`, set no cookie, carry no tenant label and are not part of the OpenAPI document. In `prod` the all-in-one posture line counts "enabled without token" as weak. Example alert rules: `deploy/onprem/prometheus/alerts.yaml`.

Split deployments (`BOMAGENT_ROLE=web` and `worker`): run and LLM metrics are recorded in the
worker process, the queue depth in the web process that holds the maintenance lock. Both roles
serve `/metrics`; every web and worker instance must be a scrape target of job `bomagent`, or the
run-failure and LLM-latency alerts see only part of the picture. The all-in-one process (`all`)
needs one target.
