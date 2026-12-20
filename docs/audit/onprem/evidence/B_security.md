# B. Security evidence for an on-prem install (ASVS 4.0 L2 + STRIDE)

Date: 2026-12-09 (night run). Branch `audit/onprem-2026-12-09`, read-only evidence collection. Status words: MISSING (not in code), PRESENT-UNTESTED (code, no test), VERIFIED (code + named test). Previous audit IDs (SEC-xx) are from `docs/audit/FABLE_AUDIT_EN.md`; I cite them but do not re-verify them one by one. I did not run any test suite: "VERIFIED" means a test exists that exercises the behaviour (read, not executed). Line numbers of `services/api/src/bomagent_api/app.py` are exact unless marked "~".

## Summary

The application-level security core is strong and unusually test-backed: forced RLS on every tenant table with a catalogue guard test, an append-only hash-chained audit log with external anchors, asymmetric-only JWT verification, roles read from the DB per request, defusedxml, bounded zip handling, a resource-limited parse child, ClamAV INSTREAM that fails closed, secrets kept out of repr/logs, a licence gate that bans AGPL/SSPL. The gaps are almost all in the "installable at a customer's site" layer:

1. No customer-IdP path outside Supabase/Cognito. The all-in-one image (the only one serving the SPA) emits only `local` or `supabase` auth config. The SPA `oidc` mode is Cognito-shaped (`/oauth2/authorize`, `/oauth2/token`, `/logout?client_id`) and cannot talk to Keycloak/Entra/AD FS. SAML/OIDC federation exists only through AWS Cognito. No LDAP, no local accounts, no break-glass admin.
2. No production on-prem deployment artifact. `deploy/compose/compose.yaml` is local-only (mock IdP, moto, fake LLM, well-known default passwords, no TLS terminator). The default `BOMAGENT_ENVIRONMENT=local` silently enables in-memory storage/queues, docs, fake LLM and skips HTTPS checks.
3. Secrets only via env vars (no `*_FILE`, Vault, Docker secrets).
4. Supply chain: SBOM + provenance exist on pushed images, but no signing, scanners mostly report-only, base images pinned by tag. No `LICENSE`, no third-party notice. Bundled observability (`grafana/otel-lgtm`) is AGPL.
5. No SIEM/syslog export of audit events; `SECURITY.md` has none of the CRA elements (support period, 24 h notification, SBOM, contact other than GitHub).
6. The EU guard cannot express a customer-hosted model (vLLM/Ollama at a private address), which air-gapped customers need.

Counts: 21 findings (2 Critical, 8 High, 8 Medium, 3 Low).

---

## B1. OWASP ASVS 4.0 Level 2 (chapter view, on-prem lens)

| ASVS chapter | Status | Evidence |
|---|---|---|
| V1 Architecture, threat model | PRESENT-UNTESTED (cloud STRIDE only) | `docs/platform/SECURITY.md:11-24` STRIDE is SaaS/AWS (WAF, KMS, GuardDuty, S3 Object Lock). No on-prem threat model or ADR; B2 below is the first. |
| V2 Authentication | PARTIAL (ONP-B-01..03) | JWT only, no passwords in the product (`auth.py:1-10`). Mock IdP refused outside local/test (`app.py:311-312`). MFA = claim read only (`auth.py:65-83`), enforcement `mfa_enforced=False` by default (`app.py:120`). VERIFIED: `test_mfa.py::test_mfa_from_claims`, `test_mfa_api.py::test_enforced_refuses_without_mfa_and_allows_with_it`. No LDAP/AD; SAML only via Cognito (`sso.py:1`). |
| V3 Session management | PARTIAL (ONP-B-21) | Stateless bearer = the IdP ID token (`oidc.ts:151-153`, `id_token` becomes the API bearer). SPA keeps the session JSON (refresh token in Supabase mode) in `sessionStorage` (`session.tsx:66,75`), chosen org in `localStorage` (`session.tsx:69`). No cookies: no cookie flags, no CSRF surface. No refresh in `oidc` mode (`session.tsx:84-98` refreshes only `supabase`). Revocation: no token denylist; membership and key status are re-checked per request and during SSE (`auth.py:378-395`); SSO re-auth age 8 h (`app.py:~159`, SEC-05). Open: SEC-02. |
| V4 Access control | VERIFIED | `authz.py:25-46` policy table, `POLICIES[action]` raises KeyError on unknown action (deny-by-default), roles from DB only (`auth.py:7-9,426-433`). Tests `tests/isolation/*` (foundation, platform, onboarding, kb, queue). MFA step-up on admin actions `authz.py:51-54,96-104`. Non-members get an identical 403 (`auth.py:434-438`, no enumeration). |
| V5 Validation, encoding | VERIFIED (parsers) / PARTIAL (injection) | Pydantic schemas; `defusedxml` for IPC-2581/EDIF (`ipc2581.py:25-26`, `cad-parsers/pyproject.toml:10`); zip limits `odbpp.py:145-190`; `test_hostile_inputs.py::test_fuzzed_files_only_raise_parse_errors`; NUL-byte URL guard `app.py:~432`. Injection defence: ONP-B-12. |
| V6 Stored cryptography | MISSING at app level | No app-level encryption of files or DB columns; at rest delegated ("SSE-KMS bucket default, enforced in CDK", `storage.py:111`). On-prem this is the customer's disk/DB encryption; nothing in the product asks for or checks it. OIDC client secret goes to Cognito, not stored (`sso.py:6`). API keys stored as unsalted SHA-256 (`auth.py:344-345`; acceptable for high-entropy random keys). |
| V7 Error handling, logging | VERIFIED (redaction) | RFC 9457 problems; `logging.py:43-57` redacts content and credential keys; `db.py:36` `hide_parameters=True`. VERIFIED: `platform-common/tests/test_logging.py`, `test_settings_hardening.py::test_secret_settings_are_not_in_the_repr`. Audit log: ONP-B-14. |
| V8 Data protection | PARTIAL | `Cache-Control: no-store` on API (`app.py:223`). Tenant export and delete exist (`services/api/tests/test_org_export.py`). Tenant-prefixed object keys, cleanup refuses foreign keys (`services/projects.py:106`). No retention configuration verified. |
| V9 Communication | PARTIAL / MISSING for on-prem | HTTPS-only validator for IdP/S3 URLs outside local/test (`app.py:140-149`) means an internal `http://` IdP is refused, and `https://` with a private CA is unsupported (`PyJWKClient(jwks_url, cache_keys=True)` `auth.py:124`, no `ssl_context`). DB TLS only when the URL is composed from parts (`config.py:111-124`); an explicit `BOMAGENT_DATABASE_URL` is used as written (compose: no `sslmode`). api -> LiteLLM is plain HTTP by design. No TLS terminator shipped. HSTS always sent (`app.py:221`). |
| V10 Malicious code | PARTIAL (ONP-B-15/16) | SBOM + provenance yes (`main.yml:45-57`); signing no; scanners report-only except filesystem Trivy and gitleaks. |
| V11 Business logic | VERIFIED | Idempotency keys, rate limit per actor (`auth.py:464-468`), run budgets (`test_guards.py::test_budget_refuses_the_call_beyond_the_limit`), plan quotas. On-prem needs a "site plan" (assumption Q1 in `01_QUESTIONS_AND_ASSUMPTIONS.md`). |
| V12 Files and resources | PARTIAL | Content-Length mandatory and capped before spooling (`app.py:439-450`), streamed measure (`test_upload_stream.py`), 64 MiB per file (`cad-parsers/base.py:13`), 50 files / 256 MiB per project (`sandbox.py:73-74`), ClamAV optional (ONP-B-09). DWG refused, no converter (`registry.py:49-51`). |
| V13 API and web service | VERIFIED | OpenAPI contract test (`test_contract.py`), CORS opt-in with explicit origins and headers (`app.py:~405-411`), docs off outside local/test/dev (`test_docs_exposure.py`), SSE re-authorisation. |
| V14 Configuration | PARTIAL (ONP-B-04/05/17) | Non-root uid 10001 in all three images, HEALTHCHECK, secrets hidden from repr. Missing: read-only FS/cap-drop/seccomp for the main images (only compose `ingest-worker`, `compose.yaml:238-242`), digest pinning, `*_FILE` secrets, fail-fast on default `environment=local`. |

---

## B2. STRIDE for an on-prem install (customer site)

Assets: design files (trade secrets), BOM data, audit log, IdP trust, LLM provider keys, DB credentials. Trust boundaries: browser/LAN, reverse proxy, app host, DB host, object store, LLM gateway/egress, customer IdP, vendor update channel.

| # | Threat | Current control (evidence) | Gap |
|---|---|---|---|
| S1 | Forged login token | Asymmetric-only, issuer + audience + `exp/sub/iss` required (`auth.py:96-102,152-159`); `test_supabase_auth.py::test_hs256_with_a_shared_secret_is_rejected` | No clock-skew `leeway` (NTP drift gives 401); JWKS HTTPS with system CA only; `kid` cached forever (`cache_keys=True`) so a key withdrawn at the IdP stays trusted until restart (ONP-B-02) |
| S2 | Attacker spoofs IdP / JWKS URL | `require_https` for `oidc_jwks_url`, `oidc_userinfo_url`, `s3_endpoint_url` outside local/test (`app.py:140-149`) | Same rule blocks legitimate internal HTTP IdPs; no supported way to trust an internal CA |
| S3 | Env left at default | `auth_mode=local` refused unless env local/test (`app.py:311`); default `auth_mode="oidc"` (`app.py:83`) | Default env is `local` (`config.py:26`): OIDC issuer/JWKS not required (`app.py:313-318`), in-memory store/queues, docs on, fake LLM allowed, no HTTPS checks (ONP-B-04) |
| S4 | Compose defaults reused in production | none | Defaults `local-admin/app/platform/migrator`, `sk-local-only`, zero Langfuse key, `BOMAGENT_AUTH_MODE: local` (`compose.yaml:36-39,100,213`) (ONP-B-05) |
| T1 | Cross-tenant tampering | Forced RLS (`rls.py:12-25`); roles `NOBYPASSRLS` (`bootstrap.sql:9-19`); `test_foundation_isolation.py::test_every_tenant_table_has_forced_rls` | Platform role keeps cross-tenant SELECT/UPDATE on tenants and queue consume (`0015:99-101`, `0013:63-66`), held by the API process (SEC-15; mitigated, not removed) (ONP-B-13) |
| T2 | Audit log tampering by a DBA | Append-only triggers incl. TRUNCATE, app role SELECT/INSERT only, hash chain (`0001_foundation.py:99-137,186`); anchors to write-once dir or Object-Lock bucket (`audit_anchor.py:1-12`); `test_audit_chain.py::test_append_only_trigger_blocks_even_the_owner`, `::test_rehashed_rewrite_is_caught_by_exported_anchor` | Anchors off unless `audit_anchor_dir/bucket` set (`app.py:101-103,200-211`); no default, no on-prem WORM guidance (ONP-B-14) |
| T3 | Tampered installer or update | `uv sync --frozen`, `pnpm --frozen-lockfile` in Dockerfiles; SBOM + provenance (`main.yml:45-57`) | No signature, base images by tag, no offline update bundle with checksums (ONP-B-15) |
| R1 | User denies an action | Audit events with `actor_id` and `source_ip` support (SEC-04) | `source_ip` is the socket peer unless `BOMAGENT_CLIENT_IP_HEADER` is set; behind an on-prem proxy it logs the proxy (warning at `app.py:~421-428`) |
| I1 | Design files leak via parser compromise | Parse child: `python -I`, minimal env, rlimits AS/CPU/FSIZE=0/NOFILE=32, `no_new_privs`, netns best effort, non-dumpable parent (`sandbox.py:1-26`, `_sandbox_child.py:60-82`); `test_sandbox.py::test_the_parent_is_not_dumpable_so_the_child_cannot_read_its_proc_entries`, `::test_child_cannot_gain_privileges_and_has_small_file_limits` | No seccomp; netns needs CAP_SYS_ADMIN (`sandbox.py:62-69` only warns); all-in-one runs parser, API and DB creds in one container; no memory rlimit on macOS (ONP-B-08) |
| I2 | Data sent to an unintended LLM endpoint | `eu_guard.py` rejects non-EU Bedrock/Azure regions and forbidden hosts when the gateway config is rendered at build time (`llm-gateway.Dockerfile:2-5`) | A customer-hosted vLLM/Ollama cannot be expressed (`eu_guard.py:97-98`, `_base_problems` `:104-116`) (ONP-B-18) |
| I3 | Secrets exposed | `Field(repr=False)`, log redaction, child env scrubbed (`test_sandbox.py::test_child_env_drops_secrets`) | env-only injection (visible in `docker inspect`), no `*_FILE`/Vault (ONP-B-06) |
| I4 | Phone-home / telemetry | `LITELLM_TELEMETRY False`, Langfuse `TELEMETRY_ENABLED "false"` (`compose.yaml:~98,~143`); OTLP endpoint optional | No air-gapped switch that fails startup on non-allowlisted egress; egress policy exists only as AWS design text (`ARCHITECTURE.md:204`) (ONP-B-17) |
| D1 | Upload DoS | Content-Length required and capped, per-project caps, parse limits 90 s / 60 s CPU / 1 GiB (`sandbox.py:117-121`), component cap, per-IP limits only if `client_ip_header` set (`app.py:194-197`) | Proxies that chunk bodies get 411 from the API; needs documented proxy config |
| D2 | IdP outage | Known `kid`s cached; roles in DB | Unknown `kid` or restart during outage: every request 401 (`auth.py:160-163` maps JWKS fetch failures to `invalid-token`); JWKS fetch blocks a thread per request (`auth.py:269-271`); break-glass owner exemption exists only for SSO enforcement (`sso.py:13`) (ONP-B-02) |
| E1 | Any IdP user creates an org and becomes owner | verified e-mail required, `MAX_OWNED_ORGANIZATIONS` (`routers/identity.py:47-60`) | No "closed install" switch (ONP-B-07) |
| E2 | Prompt injection widens agent power | No network/shell tools, Claude SDK built-ins denied (`claude_sdk_a.py:33,158-159`); MPN evidence guard (`test_guards.py::test_compose_cannot_introduce_invented_mpns`) | Regex is English-centric, no adversarial eval (SEC-12, ONP-B-12) |

---

## B3. Licence findings (commercial on-prem redistribution)

Sources: `uv.lock` (about 180 distributions, names listed with `grep '^name ='`), `pyproject.toml` files, `apps/web/package.json`, `deploy/compose/compose.yaml`, `deploy/docker/*.Dockerfile`, `packages/py/llm/src/bomagent_llm/catalog/models.yaml`, `tools/license_gate.py`, `docs/DECISIONS_LOG.md:13,21`. I could not open licence texts (no network); classifications come from package identity and project notes and are marked "verify" where they depend on upstream terms.

| Item | Where | Licence (as known) | Redistribution verdict |
|---|---|---|---|
| PDF library | `cad-parsers/pyproject.toml:11`, `kb/pyproject.toml:12`: `pypdf` | BSD-3 | OK. PyMuPDF (AGPL) rejected (`DECISIONS_LOG.md:21`), which also says `FORMATS.md` still lists it: fix the doc so nobody re-adds it. |
| Docling (optional `use_docling`) | `kb/docling_extract.py:12` | MIT code; pulls torch and downloads layout/OCR weights from a hub at first use | Verify weights' licences. Docstring says "installed in the kb-indexer image" but `grep -ri docling deploy services/kb-indexer/pyproject.toml` finds nothing: PRESENT-UNTESTED. An air-gapped install would need weights pre-bundled. |
| `psycopg[binary]` | `platform-common/pyproject.toml:13` | LGPL-3.0 (psycopg), bundled libpq (PostgreSQL licence) | Allowed (unmodified, dynamically used) but needs the LGPL notice and a replaceability statement. The gate treats LGPL/GPL as "known", so a GPL dependency would pass silently (`license_gate.py` `_KNOWN`). |
| `ezdxf` | `cad-parsers/pyproject.toml:13` | MIT | OK |
| `pyjwt`, `cryptography`, `fastapi`, `sqlalchemy`, `pydantic`, `defusedxml`, `numpy`, `networkx`, `sympy`, `antlr4-python3-runtime` | `uv.lock` | PSF / MIT / Apache-2.0 / BSD | OK |
| `boto3`, `aws-xray-sdk` | `uv.lock` | Apache-2.0 | OK; they pull AWS client code into an on-prem image |
| LiteLLM gateway image | `llm-gateway.Dockerfile:8`, `compose.yaml:~106` | MIT core; upstream repo has an `enterprise/` directory under a separate commercial licence | Verify that the pinned image `v1.108.3` is used only for MIT features (virtual keys/budgets). |
| `grafana/otel-lgtm` | `compose.yaml:~124` | Grafana, Loki, Tempo are AGPL-3.0 | Fine for dev. Do not ship in the on-prem bundle without an AGPL source offer; prefer OTLP export to the customer's collector. The licence gate scans lockfiles only, not images. |
| Langfuse (profile `langfuse`) | `compose.yaml:~139` | MIT with commercial `ee/` directory | Verify; ClickHouse Apache-2.0, Valkey BSD. |
| `moto` | `compose.yaml:~60` | Apache-2.0 | A test emulator, not an object store. MinIO rejected as AGPL (`DECISIONS_LOG.md:13`). No chosen on-prem S3 (ONP-B-11). |
| `ollama`, `pgvector` images | `compose.yaml` | MIT, PostgreSQL licence | OK |
| Claude Agent SDK (variant A) | `agents/claude_sdk_a.py`; only a mypy override in `pyproject.toml:117`, not in `uv.lock` | Anthropic commercial terms, needs Claude runtime and API access | Conflicts with the EU-only/air-gapped posture (`eu_guard.py:49` lists `api.anthropic.com` as forbidden). Exclude from the on-prem image. |
| Model weights referenced | `models.yaml:47-125` (all `enabled: false`) | Qwen3 Apache-2.0, Mistral Small and Ministral Apache-2.0, gpt-oss Apache-2.0, **Llama 3.1 community licence (not OSI; attribution, usage policy, large-company clause)** | Weights are not shipped (user runs `ollama pull`). Do not bundle Llama; show its licence if offered. |
| Web deps and fonts | `apps/web/package.json`, `apps/web/src/fonts` | MIT/ISC; Archivo and Martian Mono are SIL OFL-1.1 | OK; keep the OFL text with the font files. |
| Project's own licence | repo root | no `LICENSE`, no `license` field in `package.json`/`pyproject.toml` (ls and grep) | Must exist before any customer gets binaries; add generated `THIRD_PARTY_NOTICES`. |
| Licence gate | `tools/license_gate.py`, `supply-chain.yml:1-4,47-49` | Forbids AGPL/SSPL only; unknown licences only warn; not a required check | Extend (GPL non-LGPL, CC-BY-NC, BUSL, Commons Clause) and scan image layers. |

---

## B4. Findings

Severity: Critical (blocks an on-prem install or exploitable data loss), High (before the first customer), Medium (before GA), Low (hygiene).

### ONP-B-01 · A customer IdP cannot be connected outside Supabase/Cognito · Critical
Evidence:
- `services/all-in-one/src/bomagent_allinone/app.py:383-409` (`/config.json`) returns only `{"auth":{"mode":"local"}}` or `{"mode":"supabase",...}`; never `oidc`. All-in-one is the only image that serves the SPA.
- `apps/web/src/lib/oidc.ts:80-89,151,208-211` builds Cognito URLs: `${domain}/oauth2/authorize`, `/oauth2/token`, `/logout?client_id=&logout_uri=`. Keycloak, Entra ID and AD FS use other paths. No `/.well-known/openid-configuration` discovery.
- `allinone/app.py:162-170` `spa_csp` allows `connect-src 'self'` plus `supabase_url` only, so the token POST to any other IdP origin is blocked by the SPA's own CSP.
- The API side is generic (`oidc_issuer`, `oidc_jwks_url`, claim paths, `app.py:84-110`), but all-in-one defaults are Supabase-shaped (`allinone/app.py:80-83`: audience `authenticated`, email-verified claim `user_metadata.email_verified`).
- SAML 2.0 and per-org OIDC federation exist only as Cognito calls (`sso.py:1-6`); without Cognito `UnavailableIdentityProviders` is installed (`app.py:~326-330`). LDAP/AD: no code (`grep -il ldap` over `services packages`: only SSO files mention SAML, none LDAP).
Status: SPA oidc mode PRESENT-UNTESTED (Cognito only); generic OIDC MISSING; SAML SP MISSING; LDAP MISSING.
Recommendation: discovery-based OIDC in `apps/web/src/lib/oidc.ts` (endpoints from `.well-known`, configurable authority); emit it from `services/all-in-one/src/bomagent_allinone/app.py::_install_frontend` (new settings `oidc_authority`, `oidc_client_id`, `oidc_scopes`, `oidc_redirect_uri`); add the authority to `spa_csp`; make claim defaults IdP-neutral in `Settings`. Ship a tested Keycloak realm export plus documented Entra ID and AD FS setups (AD-only customers use AD FS or Keycloak as broker).

### ONP-B-02 · IdP outage, clock skew and key handling · High
Evidence: `auth.py:124` `PyJWKClient(jwks_url, cache_keys=True)` (JWK-set lifespan 300 s, per-`kid` result cached without expiry); `auth.py:160-163` any `PyJWTError` including a JWKS fetch failure becomes 401 `invalid-token`; `jwt.decode` has no `leeway` (`auth.py:152-159`); `auth.py:269-271` the fetch blocks a pool thread per request, so an unreachable IdP can exhaust `asyncio.to_thread`'s pool. No JWKS-outage or rotation test (tests in `services/api/tests/test_supabase_auth.py` cover algorithms, not fetch failure).
Status: PRESENT-UNTESTED.
Recommendation: in `auth.py` add configurable `oidc_clock_skew_s` (default 60), a short fetch timeout, stale-while-error JWK set with a maximum age, and `BOMAGENT_OIDC_CA_FILE` (`ssl_context`); add `services/api/tests/test_oidc_outage.py`. Add a documented offline admin recovery (`bomagent admin grant-owner` in `packages/py/cli`).

### ONP-B-03 · No IdP group-to-role mapping, ID token used as API bearer · Medium
Evidence: roles only from DB memberships (`auth.py:7-9`); first sign-in default role "never owner/admin" (`sso.py:13`); no claim-to-role setting in `Settings` (`app.py:80-135`); no SCIM or back-channel logout; the ID token is the bearer (`oidc.ts:151`); `cache_keys=True` keeps a rotated-out key trusted.
Status: MISSING.
Recommendation: `Settings.oidc_group_claim` plus a mapping table applied in `auth.org_context`; accept access tokens (validate `at_hash`/`aud`); extend `sso_max_auth_age_s` beyond SSO-enforced domains so deprovisioning delay is bounded. Files: `services/api/src/bomagent_api/{auth.py,sso.py,schemas.py}`.

### ONP-B-04 · Insecure default `BOMAGENT_ENVIRONMENT=local` · Critical
Evidence: `config.py:26` default `"local"`. In `local`: OIDC issuer/JWKS not required (`app.py:313-318`); `InMemoryObjectStore` and `InMemoryQueue` when no endpoint is configured (`app.py:341-345`; `allinone/app.py:~329-333`), so uploaded design files vanish on restart; docs and sample projects on (`app.py:182-190`); `allow_local_models` (`app.py:362`); fake LLM and hashing embeddings allowed (`allinone/app.py:127-130,185-190`); HTTPS checks skipped (`app.py:148-149`); per-IP limits off (`app.py:194-197`). An operator who forgets one variable gets a working but non-durable, demo-model installation. Mitigations: UI demo banner (`oidc.ts:20-24`), `/readyz` reports `llm: fake`.
Status: fail-closed fake LLM outside local/test VERIFIED (`test_embeddings_policy.py`); the risky default itself untested.
Recommendation: make `environment` required (no default) in `packages/py/platform-common/src/bomagent_common/config.py`; add an `onprem` environment with its own profile; refuse in-memory store/queue unless `test`; expose a startup "security posture" log and `/readyz` field (fake LLM, in-memory storage, DB TLS, anchors, MFA, scanner type).

### ONP-B-05 · No production on-prem deployment artifact; compose defaults are well known · High
Evidence: `compose.yaml:1-3` ("Nothing here is for production"); `${...:-local-*}` defaults for Postgres admin/migrator/app/platform (`:36-39`), `LITELLM_MASTER_KEY:-sk-local-only`, Langfuse `ENCRYPTION_KEY` all zeros, `BOMAGENT_AUTH_MODE: local` (`:213`); no reverse proxy or TLS; moto instead of an object store; DB URL without `sslmode`; only `ingest-worker` has `read_only`, `cap_drop`, `mem_limit` (`:238-242`); no all-in-one profile. Ports are bound to 127.0.0.1 only (good). `deploy/` holds only compose (dev), `supabase`, `docker`, `gateway`; AWS in `infra/cdk`.
Status: MISSING.
Recommendation: create `deploy/onprem/` (compose now, Helm later): Postgres with TLS, S3-compatible store, reverse proxy with TLS and security headers, `.env.example` without defaults plus a generator for random secrets, refusal to start on a known default (shared helper in `platform-common`, called from each `services/*/app.py`), hardening flags on every service, internal network for workers.

### ONP-B-06 · Secrets only through environment variables · High
Evidence: `config.py:1-5,23` (`env_file=None`, secrets injected as env); `grep -rn "_FILE\b\|/run/secrets\|secrets_dir\|vault"` over `packages/py/platform-common services deploy docs/platform` finds nothing relevant. `BOMAGENT_DATABASE_URL`, `PLATFORM_DATABASE_URL`, `LLM_GATEWAY_KEY`, `SMTP_PASSWORD`, `OIDC_USERINFO_APIKEY` are plain env; S3 keys via the AWS chain (`config.py:62-66`); rotation runbook is Fly-specific (`key-rotation.md:1`). Good: `repr=False` (VERIFIED `test_secret_settings_are_not_in_the_repr`), redaction, quoted DB password composition (`config.py:121-124`).
Status: PARTIAL.
Recommendation: set `secrets_dir="/run/secrets"` and `*_FILE` support in `ServiceSettings.model_config` (`config.py:23`) so Docker/Kubernetes secrets and Vault Agent files work; add an on-prem `key-rotation` runbook (DB roles, gateway key, anchor sink).

### ONP-B-07 · Self-service organisation creation on a closed install · Medium
Evidence: `routers/identity.py:47-70`: any verified user creates organisations (cap `MAX_OWNED_ORGANIZATIONS`) and becomes owner; `plans.py` quotas; no `Settings` switch for closed registration.
Status: MISSING.
Recommendation: `Settings.allow_org_creation` (default false for onprem) enforced in `routers/identity.py::create_organization`; CLI `bomagent admin create-org --owner <email>` using the SQL function from migration 0015 as the first-admin path (`packages/py/cli`).

### ONP-B-08 · Parse sandbox: no seccomp, netns best effort, container and macOS fallbacks · High
Evidence:
- `_sandbox_child.py:35-45` `unshare(CLONE_NEWNET)` needs CAP_SYS_ADMIN; no user-namespace fallback by design; outcome only logged (`sandbox.py:62-69`). Docker's default seccomp profile blocks `unshare` without that capability, so in a standard container the child keeps the container's network.
- `_limit` swallows `ValueError/OSError` (`_sandbox_child.py:56-62`): macOS cannot enforce `RLIMIT_AS`, so only the wall clock applies; `harden_parent` is a no-op off Linux (`sandbox.py:107`).
- No seccomp-bpf anywhere (`grep -ril seccomp` hits docs only).
- All-in-one keeps API, workers and parser in one container with DB URLs in env. Mitigated by `child_env` (`test_sandbox.py::test_child_env_drops_secrets`) and a non-dumpable parent (`::test_the_parent_is_not_dumpable_so_the_child_cannot_read_its_proc_entries`), but a hijacked same-uid child can still reach the DB over the network.
- VERIFIED: limits, timeout, `no_new_privs`, FSIZE=0 (`test_sandbox.py`); network-loss test depends on the kernel (`::test_child_loses_the_network_when_the_kernel_allows_a_new_namespace`).
Status: PARTIAL.
Recommendation: on-prem bundle runs the ingest worker as a separate container on an `internal: true` network (pattern at `compose.yaml:~225-250`); add a seccomp filter in `_sandbox_child.apply_hardening` (deny `socket/connect/ptrace/mount/unshare` after imports) or a container seccomp profile under `deploy/onprem/`; fail `/readyz` in `prod/onprem` when `hardening.network_isolated` is false and no external network jail is declared.

### ONP-B-09 · Malware scanning defaults to EICAR-only; ClamAV not packaged · High
Evidence: `scanner.py:196-203` `scanner_from_env` returns `EicarScanner` unless `BOMAGENT_MALWARE_SCAN_CLAMD_ADDR` is set. `ClamdScanner` fails closed (VERIFIED: `test_scanner.py::test_clamd_errors_fail_closed`, `::test_clamd_unreachable_and_timeout_fail_closed`, `::test_clamd_size_limit_is_a_permanent_rejection`, against a fake clamd). Whole file is in memory, streamed in 64 KiB chunks (`scanner.py:40,126-131`). No clamd container or air-gapped signature update path; clamd's default `StreamMaxLength` (25 MB, from clamd defaults, verify) is below `MAX_FILE_BYTES` 64 MiB (`base.py:13`), so large files are rejected by a default clamd.
Status: code VERIFIED, deployment MISSING.
Recommendation: include a `clamav` container in `deploy/onprem/` with `StreamMaxLength 64M` and an offline signature mirror procedure; make "scanner = EICAR" a readiness warning outside local/test (`services/ingest-worker/src/bomagent_ingest/app.py`); allow an ICAP/customer-AV scanner class beside `ClamdScanner`.

### ONP-B-10 · Upload and parser hardening · Low (informational, mostly good)
Evidence: pypdf wrapped (`pdf_bom.py:82-85`) with nested-operator fixture (`packages/py/testing/.../pdf.py:81`); zip entry/byte budget (`odbpp.py:145-190`; `test_zip_member_lying_about_its_size_is_stopped_on_real_bytes`, `test_zip_members_with_unbounded_decompressors_are_refused`); defusedxml refuses DTD/entities (`ipc2581.py:3`); ezdxf recovery loader (`dxf.py:131`); DWG refused (`registry.py:49-51`). `upload_size_guard` trusts Content-Length (`app.py:439-450`) but the streaming measure counts real bytes (`test_upload_stream.py::test_measure_refuses_files_over_the_limit_without_reading_everything`). Docling, if enabled, is a much larger attack surface but runs in the same sandbox (`services/kb-indexer/.../sandbox.py`).
Status: VERIFIED.
Recommendation: none blocking. DWG is a customer-demand gap, but every converter (ODA, LibreDWG-GPL) brings licence/security cost (B3).

### ONP-B-11 · On-prem object store and at-rest encryption undecided · High
Evidence: moto in compose (`compose.yaml:~60`); MinIO rejected (`DECISIONS_LOG.md:13`); `storage.py:111` SSE-KMS "enforced in CDK"; `s3_endpoint_url`/`s3_force_path_style` exist (`config.py:67-69`) but no tested on-prem store; Postgres queue backend exists and is tested (`test_pg_queue.py`), SQS not required; backup runbook is AWS/Supabase-shaped (`backup-restore-dr.md`). No documented requirement for disk/DB encryption.
Status: decision MISSING.
Recommendation: ADR choosing a supported on-prem S3 (licence-checked: SeaweedFS or Ceph RGW, or "customer-provided S3-compatible") with an integration test in `packages/py/platform-common/tests/test_storage.py`; install checklist for LUKS/TDE; optional SSE-S3/SSE-C flag in `storage.py`.

### ONP-B-12 · Prompt-injection defence is regex + escaping + output guards, not evaluated · Medium
Evidence: `kb/safety.py:16-27` regex (English plus one Polish phrase), `sanitize` strips control and bidi characters (`:15`), flagged chunks ranked last and marked suspicious (`:3-8`); `agents/prompts.py:49-53` `data_block` escapes `<`/`>` (`test_guards.py::test_data_block_cannot_be_closed_from_inside` VERIFIED); prompts declare data untrusted (`prompts/extract_group.v1.md`); output validated by schema and MPN evidence guard (`test_guards.py::test_compose_cannot_introduce_invented_mpns`, `::test_repair_cannot_introduce_invented_mpns`, `::test_a_lying_model_shows_in_the_attempted_rate_not_in_the_final_bom` VERIFIED); `clean_free_text` (`safety.py:48-55`); no network/shell tools (`claude_sdk_a.py:33,158-159`). Gaps: DE/FR phrasing, encoding/homoglyph evasion, no adversarial eval set (SEC-12). Datasheets of German/French suppliers are exactly the target documents.
Status: PARTIAL.
Recommendation: adversarial corpus in `evals/` (DE/FR/PL/EN) gated in CI; tests that file-derived turns cannot trigger tool calls. Files: `packages/py/kb/src/bomagent_kb/safety.py`, `evals/`.

### ONP-B-13 · RLS and roles strong; platform-role blast radius remains · Medium
Evidence: `bootstrap.sql:9-19` `NOSUPERUSER NOBYPASSRLS`; `rls.py:15-25` ENABLE + FORCE; guard `tests/isolation/test_foundation_isolation.py::test_every_tenant_table_has_forced_rls`; downgrade round-trip compares RLS state (`test_downgrade_roundtrip.py:40-41`); platform isolation tests (`tests/isolation/test_platform_isolation.py`). `bomagent_platform` policies `USING (true)` on tenants and queue (`0015:99-101`, `0013:63-66`) and global KB writes (`0002:38`) are held by the all-in-one/API process (`allinone/app.py` requires both DB URLs). An API RCE reads queue payloads across tenants and updates tenant rows (SEC-15).
Status: isolation VERIFIED, blast radius PARTIAL.
Recommendation: split into a worker-only queue-consumer role and an onboarding path through the SQL function only (new revision under `packages/py/db-migrations/src/bomagent_migrations/versions/`), so the API process holds neither; document in `docs/platform/SECURITY.md`.

### ONP-B-14 · Audit log tamper-evident, but no SIEM export and anchors off by default · High
Evidence: append-only triggers incl. TRUNCATE and app-role SELECT/INSERT only (`0001_foundation.py:123-137,186`); per-tenant advisory-lock chain, `verify_chain`, `chain_head` (`:99-119,140-178`); daily write-once anchors, `FileAnchorSink` works on-prem (`audit_anchor.py:1-12`). VERIFIED by `test_audit_chain.py::{test_chain_links_consecutive_events, test_app_role_has_no_update_delete_privileges, test_append_only_trigger_blocks_even_the_owner, test_concurrent_writers_keep_a_valid_chain, test_tampering_without_rehash_is_detected, test_rehashed_rewrite_is_caught_by_exported_anchor}` and `test_audit_anchor.py`. Reading: `GET /v1/audit-events`, `/verify` (`routers/audit.py:19,38`), per tenant. `grep -ri "syslog\|CEF\|siem\|splunk"` over code finds no export. App logs are JSON on stdout (`config.py:28`), audit events live only in Postgres.
Status: chain VERIFIED; SIEM export MISSING; anchors off unless configured (`app.py:101-103`).
Recommendation: audit sink interface in `packages/py/platform-common/src/bomagent_common/audit.py` (JSON-lines logger, RFC 5424 syslog over TCP/TLS, CEF formatter); CLI `bomagent audit export --since`; default `audit_anchor_dir` to a documented path in `deploy/onprem/` and add a periodic `verify` job.

### ONP-B-15 · Supply chain: SBOM and provenance yes; signing no; scanners report-only; tag pinning · High
Evidence: `main.yml:45-57` BuildKit `--sbom=true --provenance=mode=max` (AWS pipeline only). `grep -ri cosign|syft|cyclonedx .github` finds only that; cosign is planned (`supply-chain-pinning.md:14`) although `docs/platform/SECURITY.md:23` lists "image signing (cosign)" as a control. Blocking: gitleaks and filesystem Trivy `exit-code: "1"` CRITICAL/HIGH (`pr.yml:~226-236`). Report-only: Trivy image scan `exit-code: "0"` (`supply-chain.yml:87`), Bandit `|| true` (`sast.yml:33-38`), ZAP `-I` (`dast-zap.yml:38`); licence gate "not part of the required checks" (`supply-chain.yml:1`). CodeQL workflow present (`codeql.yml`); whether it blocks depends on branch protection (not in the repo). GitHub Actions pinned to SHA in every workflow read. Lockfiles frozen in Dockerfiles; Dependabot covers uv, npm, github-actions, docker, docker-compose (`.github/dependabot.yml`). Base images by mutable tag: `python:3.12-slim-bookworm`, `node:22-bookworm-slim`, `litellm:v1.108.3`, `uv:0.11` (`allinone.Dockerfile:12-13`) and all compose images (`supply-chain-pinning.md:3`).
Status: PARTIAL.
Recommendation: make image Trivy blocking for fixable CRITICAL; Syft CycloneDX SBOM as a release artefact; cosign-sign images and SBOM with the public key and `cosign verify` command in `deploy/onprem/README`; digest-pin `deploy/docker/*.Dockerfile` and compose; build an offline update bundle (image tar, SBOM, signatures, checksums); make the licence gate required.

### ONP-B-16 · No `LICENSE`, no third-party notices, gate does not see images · High
Evidence: B3 (no project licence; LGPL psycopg notice; AGPL `grafana/otel-lgtm` in compose; Llama licence entry; GPL passes the gate).
Status: MISSING.
Recommendation: add `LICENSE` (EULA or chosen licence), generate `THIRD_PARTY_NOTICES.md` in CI from the licence gate output plus Syft, extend `tools/license_gate.py`, replace `otel-lgtm` in the on-prem bundle.

### ONP-B-17 · Container hardening and egress policy not specified for the main images · Medium
Evidence: all three Dockerfiles run uid 10001 (`allinone.Dockerfile:49`, `python-service.Dockerfile:40`, `llm-gateway.Dockerfile:32`) with HEALTHCHECK; no read-only root FS, `cap_drop`, seccomp, `pids_limit` or memory limits in any shipped manifest except compose `ingest-worker` (`compose.yaml:238-242`); egress allowlist exists only as AWS design (`ARCHITECTURE.md:204`) and as the gateway-side EU guard (`eu_guard.py:35-66`). Docs/debug only in local/test/dev (`app.py:182-185`, `test_docs_exposure.py` VERIFIED).
Status: PARTIAL.
Recommendation: `deploy/onprem/` manifests with `read_only`, `cap_drop: [ALL]`, `no-new-privileges`, `pids_limit`, `mem_limit`, internal network for workers, a sample egress proxy allowlisting only IdP, LLM endpoints and the optional update server, and `BOMAGENT_EGRESS_MODE=airgapped` that fails startup if a gateway URL is public.

### ONP-B-18 · EU guard and gateway cannot express a customer-hosted model · High
Evidence: `eu_guard.py:97-98` self-hosted `vllm` is valid only with an AWS/Azure EU `region`; `_base_problems` (`:104-116`) accepts only Mistral EU, Azure and Bedrock hosts; `check_gateway_config` excludes `fake`/`ollama` from allowed providers (`:120-125`); Ollama entries are all `enabled: false`, "developer machines only" (`models.yaml:47-66`); the gateway config is rendered at image build time (`llm-gateway.Dockerfile:2-5`). Air-gapped customers need a local vLLM/Ollama on a private address; connected customers pick their own EU provider.
Status: MISSING.
Recommendation: add `residency: customer-site` to the catalogue schema and a rule in `eu_guard.check_gateway_config` for RFC 1918/ULA hosts plus an operator allowlist; render the gateway config at container start from a mounted catalogue override with the same checks. Files: `packages/py/llm/src/bomagent_llm/{catalog/__init__.py,eu_guard.py,gateway_config.py}`, `deploy/docker/llm-gateway.Dockerfile`.

### ONP-B-19 · API keys: good design, optional expiry, no network binding · Low
Evidence: SHA-256 only (`auth.py:344-345`); RLS lookup shows only the matching active key (`tests/isolation/...::test_api_key_lookup_exposes_only_the_matching_active_key` VERIFIED, `test_api_keys.py`); roles never owner/admin (`api_keys.py:1-2`, `schemas.py:384`); `expires_in_days` 1..730 or null (`schemas.py:385`); rotation endpoint (`api_keys.py:37-41`); SSE re-check (`auth.py:378-390`); rate limit per actor; `last_used_at`. Gaps: null expiry allowed, no CIDR allowlist, scopes are roles only, management needs MFA only if `mfa_enforced`.
Status: VERIFIED.
Recommendation: `Settings.api_key_max_days` and optional per-key CIDR allowlist (new migration; `auth.py::api_key_context`).

### ONP-B-20 · SECURITY.md and vulnerability handling do not meet CRA expectations · High
Evidence: `SECURITY.md:11-13` reporting only via GitHub private advisories (a customer's IT cannot use that on a private repo); no mailbox, PGP key or `security.txt`; acknowledgement 5 working days, assessment 15 (`:15-19`); "main is the only supported version" (`:30-32`); no support period, no patch SLA, no installed-version update policy, no SBOM/VEX/CSAF statement, no 24 h early warning / 72 h notification procedure to the CSIRT/ENISA for actively exploited vulnerabilities (CRA Art. 14; my reading of the regulation, confirm with counsel). `docs/audit/onprem/01_QUESTIONS_AND_ASSUMPTIONS.md:85` mentions CRA only as basis. Incident runbooks are SaaS-shaped (`security-incident-breach.md`, `incident-response.md`).
Status: MISSING.
Recommendation: rewrite `SECURITY.md` (security mailbox + PGP, `/.well-known/security.txt` served from `allinone/app.py::_install_frontend`, support period, supported-version table, patch SLAs by severity, CRA reporting steps, SBOM on request, advisory format) and add an on-prem incident runbook under `docs/platform/runbooks/`; expose build info and SBOM reference at an authenticated `/v1/version`.

### ONP-B-21 · SPA session and security headers for a self-hosted SPA · Medium
Evidence: SPA CSP set only by the all-in-one `spa` route (`allinone/app.py:162-170,411-427`); `style-src 'unsafe-inline'` (SEC-02 open); no `Permissions-Policy`, COOP or CORP in `SECURITY_HEADERS` (`app.py:217-224`); HSTS always sent, so a TLS proxy must not strip it; refresh token (Supabase mode) in `sessionStorage` (`session.tsx:66,75`); `oidc` mode has no refresh, so designers are signed out at ID-token expiry. CORS same-origin by default (`app.py:405-411`). No cookies: cookie flags and CSRF not applicable while bearer-only.
Status: PARTIAL.
Recommendation: drop `unsafe-inline` styles (hash/nonce), add `Permissions-Policy`/COOP/CORP to `SECURITY_HEADERS` (`app.py:217-224`), implement refresh-token rotation or silent renew in `oidc.ts`/`session.tsx`, preferably a BFF with HttpOnly cookies (SEC-02), and add header tests in `services/all-in-one/tests/test_allinone.py`.

---

## Appendix: checked and fine (no finding)

- Only asymmetric JWS accepted; `HS*`/`none` refused in settings validation and verifier (`auth.py:96-102`; `test_supabase_auth.py::test_symmetric_or_unknown_algorithms_are_refused_in_settings`).
- Deny-by-default authorisation, per-request membership lookup (immediate member removal).
- SQL via bound `text()` parameters in `auth.py`; `hide_parameters=True`.
- CORS never wildcard; no cookie auth.
- Not examined (time): ReDoS review of the injection regex, contents of `org_export.py`, ZAP baseline results, whether CodeQL/licence gate are required checks in branch protection, Helm/K8s (none exist).
