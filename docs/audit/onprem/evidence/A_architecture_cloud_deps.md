# A. Architecture for on-prem: cloud dependencies, packaging, sizing, doc drift

Scope: read-only audit of branch `audit/onprem-2026-12-09` (HEAD 7bc1b12). Status labels: MISSING, PRESENT-UNTESTED, VERIFIED (code + named test).
Line numbers marked `~` were read by symbol, not by exact grep.

## Summary

- The data plane is closer to on-prem than the documentation suggests. The all-in-one image already runs the API, three workers and the SPA against only Postgres (`PostgresQueue`, `FOR UPDATE SKIP LOCKED`), so SQS is optional. Object storage goes through the S3 API, so MinIO or Ceph can replace S3. Mail is plain SMTP. OpenTelemetry export is off unless an endpoint is set. No analytics or phone-home library is present in the code, and fonts are self-hosted.
- Five things still block a first on-prem install, and none of them is a cloud SDK:
  1. Sign-in. The SPA can sign in only through Supabase GoTrue endpoints or Cognito hosted-UI endpoints. The all-in-one `/config.json` emits only `local` or `supabase`. There is no generic OIDC login (Keycloak, Entra ID, ADFS) and no SAML. The API verifier is generic JWKS, but the SPA is not.
  2. A customer-hosted LLM or embedding model has no supported path in a non-local environment. The catalogue refuses `local` models in `prod`/`dev`, the gateway renderer skips them, `eu_guard` only accepts Bedrock, Azure and Mistral endpoints (and a `vllm` entry needs an AWS or Azure region), and all-in-one demands `https://` for the gateway URL.
  3. Every outbound URL in a non-local environment must be `https://`. That includes the S3 endpoint and the OIDC JWKS URL. An internal MinIO or Keycloak on plain HTTP forces `BOMAGENT_ENVIRONMENT=local`, which turns on the mock IdP code paths and the fake-LLM defaults.
  4. There is no on-prem artifact. The repo has no Helm chart, no Kubernetes manifest and no production compose file. `deploy/compose/compose.yaml` states "Nothing here is for production" and uses moto, the Grafana LGTM image, Langfuse and `local-*` default passwords. Images are built for `linux/arm64` only, from tag-pinned (not digest-pinned) bases.
  5. Embeddings default to a fake hashing model. The KB column is fixed at `vector(1024)`, and the only enabled real embedding model is the Mistral cloud API. Without a configured model, semantic KB search in an air-gapped install is lexical only.
- Docs have drifted: `AS_BUILT.md` says no mail sender exists (SMTP exists), and ADR-0018 has no on-prem tier.

## A1. Dependency inventory

| Dependency | Where (path:line) | Optional? | Air-gap impact | On-prem replacement | Effort |
|---|---|---|---|---|---|
| AWS S3 (files, `boto3`) | `packages/py/platform-common/src/bomagent_common/storage.py:111` `S3ObjectStore`; `make_object_store` ~196; settings `config.py` `s3_endpoint_url`, `s3_force_path_style` | Configurable: `BOMAGENT_S3_ENDPOINT_URL` + `BOMAGENT_S3_FORCE_PATH_STYLE`. Any S3-compatible store works. The `InMemoryObjectStore` fallback exists only in local/test (`all-in-one/app.py` ~236) | Works with MinIO/Ceph/Garage. `https://` is enforced for the endpoint outside local (`api/app.py:140-149` `_HTTPS_ONLY`), so the store needs TLS. Presigned URLs are generated for the endpoint (`presign_put`/`presign_get`), so it must be browser-reachable | MinIO or Ceph RGW with an internal-CA certificate. Add a CA-bundle option (`AWS_CA_BUNDLE` is honoured by botocore, undocumented) | S |
| AWS S3 Object Lock (audit anchors) | `bomagent_common/audit_anchor.py:~176` `S3AnchorSink`; local dir sink ~110-170; settings `api/app.py:91-93` `audit_anchor_dir/_bucket/_endpoint_url` | Optional. A local-directory sink exists | If neither is set there is no external anchor. A local dir on the app host is not tamper-evident against a host admin | A MinIO bucket with object-lock/retention, or a second host via NFS or WORM | S |
| AWS SQS (`boto3`) | `bomagent_common/messaging.py:165` `SqsQueue`; `make_queue` ~410 | Optional. `BOMAGENT_QUEUE_BACKEND=postgres` is the only value all-in-one accepts (`all-in-one/app.py` `_supabase_defaults` validator, ~line 136) | None with `postgres` | Already there: `PostgresQueue` (`messaging.py:228`, migration `0013_pg_queue.py`) | none |
| Secrets Manager / KMS | No `boto3` calls in app code (grep of `boto3` finds only S3, SQS, Cognito). CDK injects secrets as env vars (`infra/cdk/lib/compute-stack.ts`) | n/a in app code | None at runtime. The app reads plain env vars (`BOMAGENT_DATABASE_PASSWORD`, `BOMAGENT_LLM_GATEWAY_KEY`, `AWS_SECRET_ACCESS_KEY`). No `*_FILE` secret support (MISSING) | Env from Docker/K8s secrets, Vault agent. Add `*_FILE` convention | S |
| Amazon Cognito (SSO federation admin) | `services/api/src/bomagent_api/sso.py:114` `CognitoIdentityProviders` (`boto3.client("cognito-idp")`); wiring `api/app.py:363-373` | Optional. Without Cognito config the app uses `UnavailableIdentityProviders` ("hosted without Cognito: nothing can be federated", `app.py:371`) | Per-org SSO setup (`routers/sso.py`, migration `0010_sso.py`) is dead on-prem: no federation, no SAML | A customer IdP handled directly (generic OIDC in the SPA and API), or Keycloak as broker with an admin client replacing `CognitoIdentityProviders` | L |
| Cognito hosted UI in the SPA | `apps/web/src/lib/oidc.ts:12-13,186` (`${domain}/oauth2/token`, `${domain}/logout?client_id=..`), `AuthConfig` mode `oidc` | The mode exists in the SPA, but no backend emits it: `all-in-one/app.py:383-405` `/config.json` returns only `local` or `supabase`; `grep '"oidc"'` in services finds no emitter | Generic OIDC (Keycloak `/protocol/openid-connect/token`, Entra `/oauth2/v2.0/token`) is unsupported: the SPA hardcodes Cognito's paths | Rewrite `oidc.ts` as discovery-based code flow plus PKCE (`.well-known/openid-configuration`), emit `mode: "oidc"` from `/config.json`, widen the CSP `connect-src` | M |
| Supabase Auth (GoTrue) | `apps/web/src/lib/supabase.ts` (plain fetch to `${url}/auth/v1/...`, no SDK); defaults in `all-in-one/app.py:62-63,86-99,139-160` (issuer, JWKS, userinfo `/auth/v1/user`, claims `user_metadata.*`) | Required by the all-in-one `/config.json` (404 `no sign-in configuration` unless `BOMAGENT_SUPABASE_URL`+`_ANON_KEY` set or `auth_mode=local`, `all-in-one/app.py:396-397`) | With no Supabase the SPA cannot sign in. `BOMAGENT_AUTH_MODE=local` raises in non-local envs (`api/app.py:310-312`) | Self-hosted Supabase GoTrue is technically possible but heavy. Better: item above | M |
| Supabase Storage S3 endpoint | `deploy/supabase/fly.toml:41` (`BOMAGENT_S3_ENDPOINT_URL`), `config.py` `s3_*`, `storage.py:112-123` `s3_compatible` checksum workaround | Config only | Same as the S3 row | MinIO | S |
| Supabase pooler naming | `config.py` `platform_database_user` ("login names differ behind Supabase's pooler: `<role>.<project-ref>`"); `fly.toml:44-45` | Config only | None | Plain role names (defaults `bomagent_app`, `bomagent_platform`) | none |
| Postgres + pgvector | `db-migrations/__init__.py:~105-116` (`CREATE EXTENSION vector`, error hint names Supabase and Aurora); `0002_knowledge_base.py:46,99` | Required. Compose uses `pgvector/pgvector:0.8.7-pg16-trixie` | The customer DBA must install pgvector; bootstrap needs an admin role with CREATEROLE + CREATEDB (`bootstrap.sql:9-15`). `0002` uses an `hnsw` index (pgvector >= 0.5) | Document supported PG versions and the extension build; a DBA-run `bootstrap.sql` path (the SQL is a standalone resource) | S |
| Fly.io | `all-in-one/app.py:77` `client_ip_header` defaults to `Fly-Client-IP` only if `FLY_APP_NAME` is set; `_is_private_network_url` (`*.internal`, ~line 120); `deploy/supabase/fly.toml`, `gateway.fly.toml`; `tools/pilot-*.sh`; `.github/workflows/deploy-env.yml` | Optional | If `BOMAGENT_CLIENT_IP_HEADER` is unset in non-local env: per-IP rate limits OFF and audit `source_ip` = proxy address (`api/app.py:418-426`, log `client_ip_header_unset`) | Document `X-Forwarded-For`/`X-Real-IP` plus `FORWARDED_ALLOW_IPS` for the customer's reverse proxy. Replace `deploy-env.yml` | S |
| Grafana Cloud | Only a docstring (`telemetry.py:4` "on the pilot Grafana Cloud EU") and `deploy/supabase/README.md:85` (OTLP endpoint optional) | Optional | None. `telemetry.py:96-100` exports only when `BOMAGENT_OTEL_EXPORTER_OTLP_ENDPOINT` is set | Customer OTel collector or internal Grafana/Loki/Tempo; or leave unset | none |
| Sentry / GlitchTip | `grep -rniE "sentry\|glitchtip"` over py/ts/tsx/toml/yaml/json (excluding docs, locks, node_modules): no hits | n/a | None | Not needed, but there is no error-reporting channel at all (see A6) | n/a |
| Langfuse | Compose only (`compose.yaml:131-196`, profile `langfuse`); no SDK in app code (`chat.py:252` is a comment about tags); `TELEMETRY_ENABLED: "false"` in the compose env | Optional, dev only | None | Drop from the on-prem bundle | none |
| LiteLLM proxy (`ghcr.io/berriai/litellm:v1.108.3`) | `deploy/docker/llm-gateway.Dockerfile`, `deploy/compose/litellm/config.yaml`, `compose.yaml:102-113` | Required for real models. All-in-one without gateway env falls back to the fake LLM only if `BOMAGENT_ALLOW_FAKE_LLM=true` (`all-in-one/app.py` `_llm`, ~line 187-206) | LiteLLM runs offline if `LITELLM_LOCAL_MODEL_COST_MAP=True` (set in the gateway Dockerfile, NOT in the compose service) | Keep LiteLLM in the bundle, with a customer-hosted model config path (below) | M |
| Bedrock | `packages/py/llm/.../catalog/models.yaml` (`claude-*-eu`, `open-weight-bedrock-eu`, `titan-embed-v2-eu`), all `enabled: false`; renderer `gateway_config.py:36-38` | Disabled | Needs AWS network and credentials | Not applicable on-prem | n/a |
| Azure OpenAI EU | `models.yaml` `openai-eu`, `gpt-6-*`, `gpt-5-4-eu` (`enabled: true, verified: true`); `gateway_config.py` `KEY_ENV` `AZURE_API_KEY`/`AZURE_API_BASE` | Enabled in the catalogue | Rendered into the gateway config by default, so an air-gapped gateway has unreachable entries. Egress allowlist: `*.openai.azure.com` | Customer's own Azure tenant (if allowed) or disable | S |
| Mistral La Plateforme EU | `models.yaml` `mistral-large-eu`, `ministral-8b`, `mistral-small`, `mistral-medium`, `mistral-embed-eu` (enabled); `eu_guard.py:~46-48` `api.eu.mistral.ai` | Enabled | Needs `api.eu.mistral.ai:443`. It is the only enabled embedding model (`mistral-embed-eu`, 1024 dim) | Egress allowlist entry, or a self-hosted embedder | S |
| OpenAI direct / Anthropic direct | Forbidden by `eu_guard.py:~60` `_FORBIDDEN_MARKERS` (`api.openai.com`, `api.anthropic.com`); `claude-agent-sdk` is optional and not installed in any image (`claude_sdk_a.py:1-15`; not in `agents/pyproject.toml`) | Not used | None | n/a | n/a |
| Self-hosted LLM (vLLM / Ollama) | Catalogue `ollama-*` (all `enabled:false`), `vllm-self-hosted`, `qwen3-vllm-self-hosted` (disabled); `compose.yaml:115-119` `ollama` profile | See ONP-A-02 | Blocked in prod by four separate guards (below) | A reviewed "customer-hosted" provider class | M |
| Amazon SES | `AS_BUILT.md` says planned. Code uses SMTP only: `bomagent_common/mailer.py` `SmtpMailer`, `mailer_from_settings`; `api/app.py:241-250` | Optional. No `BOMAGENT_SMTP_HOST` means `LogMailer` (invitations are link-only, no mail sent) | Works with an internal relay, with one constraint: STARTTLS or SMTPS is always on and uses the system trust store (`ssl.create_default_context()`). A relay with a private CA, or a no-TLS port-25 relay, cannot be used (MISSING `smtp_tls=none` / CA option) | Add `BOMAGENT_SMTP_TLS=starttls\|tls\|none` and a CA file | S |
| GuardDuty Malware Protection | CDK only (`infra/cdk/lib/operations-stacks.ts`); not wired into ingest (`AS_BUILT.md`) | n/a | The ingest scanner is `EicarScanner` by default (`scanner.py:~150-158` `scanner_from_env`); real scanning needs `BOMAGENT_MALWARE_SCAN_CLAMD_ADDR`. No clamd service in compose (MISSING) | ClamAV sidecar plus a signature mirror (freshclam needs internet or a mirror) | M |
| CloudFront / WAF / ALB | `infra/cdk/lib/edge-stack.ts:203-206` (CSP with `cognito-idp.*.amazonaws.com`) | n/a on-prem | The all-in-one SPA CSP is a separate function (`all-in-one/app.py:162` `spa_csp`): `default-src 'self'`, `connect-src 'self'` plus the Supabase URL | Customer reverse proxy (nginx, Traefik) | S |
| RDS CA bundle download | `deploy/docker/python-service.Dockerfile:~23-33` (`rds-ca` stage, fetched from `truststore.pki.rds.amazonaws.com` at BUILD time, sha256 pinned) | Build-time only. `allinone.Dockerfile` does NOT fetch it | The per-service image build needs internet; irrelevant for a customer database | Drop the stage for the on-prem build; mount the customer CA | S |
| GitHub Actions / ECR | `.github/workflows/main.yml:45-58` (`--platform linux/arm64`, ECR push) | Build side | Customer needs images from somewhere; `main.yml` produces arm64 only | Release pipeline building `linux/amd64` (+ arm64), pushing to a customer-importable registry or tarball | M |

### Hardcoded external URLs

Command: `grep -rnE "https?://" --include=*.py --include=*.ts --include=*.tsx --include=*.yaml --include=*.yml --include=*.toml --include=*.html --include=*.css --include=*.json --include=*.sh --include=*.sql .`, with tests, docs, lock files, node_modules, .venv, loopback and W3C/schema hits filtered out. 84 lines remained; classified:

| Class | Hits | Runtime impact |
|---|---|---|
| Namespace/identifier (not fetched) | `bom-core/schemas/bom.schema.json:444` and `bomagent_bom/schema.py:14` (`https://bomagent.eu/schemas/bom/1.0.0`); `problems.py:18` `PROBLEM_BASE https://bomagent.eu/problems/`; `auth.py:40` `LOCAL_ISSUER`; `tools/make_format_fixtures.py:50` IPC-2581 xmlns | none (the problem `type` URIs point to a vendor domain, low) |
| Provider endpoints (runtime, gateway) | `eu_guard.py:48` `https://api.eu.mistral.ai/v1`; `models.yaml` notes and `price_source_url` (Azure, Mistral, AWS docs: metadata only) | outbound only if the model is enabled |
| Build-time | `python-service.Dockerfile` RDS bundle; `allinone.Dockerfile` (uv image, pnpm, node base) | build only |
| Pilot hosts | `deploy/supabase/fly.toml:34,41` real Supabase project ref and a publishable key committed (public by design); `tools/pilot-llm-key.sh:121`; `tools/pilot-llm-setup.sh:28` | none on-prem; exclude from the bundle |
| UI | `SettingsScreen.tsx:434,446` `pattern="https://.*"` (SSO metadata and issuer fields) | an internal IdP must be https |
| Prototype only | `docs/design/prototype/v0-flow.html:7-8` loads Google Fonts (not shipped) | none |
| Dev tooling | `tools/doctor.py` install hints | none |
| Local compose | `compose.yaml` `http://moto:5000`, `otel-lgtm:4318` etc. | internal |

Web app resources (`apps/web`): `index.html` has no external `<link>` or `<script>`. Fonts are npm-bundled (`@fontsource-variable/archivo`, `@fontsource/martian-mono` in `apps/web/package.json`, plus `apps/web/src/fonts`). No CDN, analytics, tracker or external image reference was found (`grep -rnE "fonts.googleapis|cdn\.|unpkg|jsdelivr|gravatar|plausible|posthog|sentry|analytics" apps/web/src apps/web/index.html packages/ts` returned nothing). There is no Supabase JS SDK (plain `fetch` in `supabase.ts`). The Google/Microsoft/Apple login buttons go through Supabase (`all-in-one/app.py:67` `SOCIAL_PROVIDERS`) and are irrelevant on-prem.

### The four guards that block a customer-hosted model in a non-local environment

1. `services/api/src/bomagent_api/app.py:362` `app.state.allow_local_models = local`, and `catalog/__init__.py:77` raises `if spec.residency == "local" and not allow_local`. In all-in-one it is true only when the fake provider is active (`all-in-one/app.py:287`).
2. `packages/py/llm/src/bomagent_llm/gateway_config.py:49` returns `None` for local, self-hosted or unknown providers, and `render()` filters `m.residency != "local"` (~line 65). The rendered gateway config can never contain a vLLM or Ollama entry.
3. `eu_guard.py:97` requires a `vllm` entry's `region` to be an AWS or Azure EU region. `_base_problems` (~lines 104-120) accepts only Mistral, Azure and Bedrock hosts, and `check_gateway_config` rejects providers outside `ALLOWED_PROVIDERS - {"fake","ollama"}`.
4. `all-in-one/app.py:147-149`: outside local/test, `llm_gateway_url` must be `https://` unless the host ends in `.internal` (a Fly 6PN rule, `_is_private_network_url`). `http://litellm:4000` is rejected. The AWS path avoids this because the API `Settings` does not validate `llm_gateway_url` (`api/app.py:140-144`).

`BOMAGENT_CATALOG_OVERRIDE` (`catalog/__init__.py:99-123`) enables `local` entries only, and its documented use is localhost on a developer laptop (`docs/platform/runbooks/local-models.md`).

## A2. Runtime internet fetches (air-gap-critical)

| Item | Finding | State |
|---|---|---|
| LiteLLM cost map | The gateway image sets `LITELLM_LOCAL_MODEL_COST_MAP=True` (`deploy/docker/llm-gateway.Dockerfile`, `ENV` line ~31). The compose `litellm` service uses the upstream image directly and does not set it (`compose.yaml:102-113`), so it would try to fetch the map from GitHub at start (LiteLLM behaviour; falls back to the bundled copy, with a delay). `LITELLM_TELEMETRY: "False"` and `telemetry: false` are set in compose and in `gateway_config.py:71`. | VERIFIED for the Dockerfile; MISSING in compose |
| tiktoken | Not used directly (`grep -rni tiktoken` is empty). Inside the LiteLLM image, token counting may download encodings on first use; this is outside repo control and I could not inspect the image (no network). | UNVERIFIED; needs an air-gapped smoke test |
| Docling / OCR / HuggingFace models | `use_docling` defaults to `False` (`all-in-one/app.py:103`, kb-indexer `app.py:48`). `docling` is not in `packages/py/kb/pyproject.toml` and not in `uv.lock`, so no image contains it. If enabled through a `bomagent-kb[docling]` extra, Docling downloads layout/OCR model weights from HuggingFace on first use (upstream behaviour, not reproduced here). | PRESENT-UNTESTED (`# pragma: no cover - heavy`, `docling_extract.py:12`) |
| sentence-transformers, torch, onnx, nltk, spacy | None imported (grep over `pyproject.toml` and `*.py` finds only docling). No local embedding code: embeddings go through the gateway or `HashingEmbeddings` (`embeddings.py:34`). | n/a |
| pip/npx at runtime | None in services or entrypoints. Images install at build time (`uv sync --frozen`, `pnpm install --frozen-lockfile`). | VERIFIED by reading the Dockerfiles |
| OIDC discovery / JWKS | The API fetches the JWKS lazily with `PyJWKClient(jwks_url, cache_keys=True)` (`auth.py:124`); `userinfo` is an `httpx` GET (`auth.py:285-292`). Both need the IdP reachable from the API. No `.well-known/openid-configuration` discovery is performed (URLs are configured one by one). | by design |
| DNS TXT for org domain verification | `DnsTxtResolver` (`dnspython`, system resolver, `sso.py:233`), active only with Cognito config. | n/a without Cognito |
| Telemetry defaults | OTLP export: OFF unless `BOMAGENT_OTEL_EXPORTER_OTLP_ENDPOINT` is set (`telemetry.py:64,96`). LiteLLM telemetry: off. Langfuse: dev profile only, `TELEMETRY_ENABLED=false`. No Sentry or analytics. Nothing is ON by default. | VERIFIED by grep |

## A3. Packaging assessment

### What exists

| Asset | Assessment |
|---|---|
| `services/all-in-one` + `deploy/docker/allinone.Dockerfile` | Best base. One image, three roles via `BOMAGENT_ROLE` = `all`\|`web`\|`worker` (`all-in-one/app.py:~105`; README table). It serves the built SPA (`BOMAGENT_STATIC_DIR=/app/web`). Entrypoints: `python -m bomagent_allinone serve\|migrate\|bootstrap\|seed-kb` (`__main__.py:19-45`). Non-root uid 10001, `WORKDIR /tmp`, `HEALTHCHECK` on `/healthz`. |
| Config | 12-factor env (`BOMAGENT_*`, `pydantic-settings`, `config.py:17-30`). No config file; no `*_FILE` secrets; no config-check command (MISSING). |
| Migrations | `python -m bomagent_allinone migrate` = `bomagent-migrate upgrade` using `BOMAGENT_MIGRATOR_DATABASE_URL`. `bootstrap` creates roles and the DB as an admin (`BOMAGENT_ADMIN_DATABASE_URL` + three role passwords), then tries `CREATE EXTENSION vector` (`db-migrations/__init__.py:~105`). It runs as a one-shot (Fly `release_command`, `fly.toml:~8`; compose `migrate` service). 17 revisions, `0001`-`0017`. |
| Upgrade/rollback | Expand/contract policy documented and linted (`packages/py/db-migrations/README.md:74-96`, `contract-mixed` rule). Every revision has a real `downgrade()`: VERIFIED by `db-migrations/tests/test_downgrade_roundtrip.py::test_every_revision_downgrades_in_turn_and_head_is_rebuilt` and `test_design_revisions_migration.py::test_downgrade_keeps_the_latest_revision_of_each_project`. The rollback runbook (`runbooks/rollback.md`) is Fly-specific (`fly releases rollback`) and says never to run `downgrade` on prod unless lossless; restore from backup instead. No on-prem upgrade runbook (MISSING). No downtime policy for on-prem: the pilot uses `strategy="immediate"` on one machine (`fly.toml`), i.e. a short outage per deploy. |
| Health | `/healthz` (liveness) and `/readyz` (DB + consumer tasks, 503 on failure; `health.py:20-41`). The web role has no worker check, so a missing worker group is invisible (README). Suitable for probes. |
| Static SPA | `all-in-one/app.py:405-420` serves files, immutable cache for `assets/`, CSP `default-src 'self'`. TLS is not terminated by the app: plain HTTP uvicorn (`shutdown.py:125-133`), `proxy_headers=True` trusted via `FORWARDED_ALLOW_IPS`. An on-prem install needs a reverse proxy, and none is shipped. |
| Hardening | Non-root, `/tmp` workdir. Writes outside `/tmp` in app code: none found (`tempfile` in `kb-indexer/export.py:189` and `docling_extract.py:15`; the audit-anchor file sink writes to its configured dir). A read-only root FS is exercised in compose only for `ingest-worker` (`compose.yaml:~218-235`: `read_only: true`, `tmpfs /tmp:512m`, `cap_drop ALL`, `no-new-privileges`, `mem_limit 2g`, `cpus 1.0`, internal `sandbox` network). It is not exercised for all-in-one, API, agent or KB workers: PRESENT-UNTESTED. The parse sandbox tries `unshare(CLONE_NEWNET)` (`_sandbox_child.py:35-46`) and logs a warning when the kernel or seccomp denies it (`sandbox.py:~60-68`); Docker's default seccomp profile typically denies it. RLIMIT_AS, CPU and wall-clock limits (A4) still apply. |
| Base images | `python:3.12-slim-bookworm`, `node:22-bookworm-slim`, `ghcr.io/berriai/litellm:v1.108.3`, uv `0.11`, all by tag; no `@sha256` anywhere (`grep -rn "@sha256" deploy .github` is empty). The Dockerfiles say "Pin ... when a pipeline builds this image"; `runbooks/supply-chain-pinning.md` is an open human checklist. SBOM and provenance are produced for arm64 images only (`main.yml:55-57`). |
| Kubernetes / Helm | MISSING: `find . -name Chart.yaml` and `kustomization.yaml` (outside `node_modules`) return nothing. `ARCHITECTURE.md` §12 says "no Kubernetes at this stage". |
| Production compose | MISSING. `deploy/compose/compose.yaml` is explicitly dev-only (header lines 1-3). |

### compose.yaml services

| Service | Class | Notes |
|---|---|---|
| `postgres` (`pgvector:0.8.7-pg16-trixie`) | needed (with changes) | Published on `127.0.0.1:5432` only. Default passwords `local-*`. Healthcheck present. No resource limits. |
| `migrate` | needed | one-shot, gated by `service_completed_successfully` |
| `moto`, `aws-init` | DEV ONLY | S3/SQS emulator; replace with MinIO |
| `fake-llm` | DEV ONLY | cassette server (`tests/cassettes`) |
| `litellm` | needed | the config is the fake config; no `LITELLM_LOCAL_MODEL_COST_MAP` |
| `ollama` (profile) | optional, dev | |
| `otel-lgtm` | DEV ONLY (but a hard dependency) | every Python service has `depends_on: otel-lgtm` (`compose.yaml:~11`), so the stack cannot start without it |
| `langfuse-web`, `langfuse-worker`, `clickhouse`, `valkey` (profile `langfuse`) | DEV ONLY | `just up` enables the profile (`justfile:22-23`) |
| `api`, `ingest-worker`, `agent-worker`, `kb-indexer` | app | four separate images from `python-service.Dockerfile` (not all-in-one). `QUEUE_BACKEND` is not set, so SQS via moto. There is NO `web` service: compose has no SPA. |
| Healthchecks / limits | Compose healthchecks: only `postgres`, `fake-llm`, `clickhouse`; the app services rely on the image `HEALTHCHECK`. Resource limits: only `ingest-worker`. | |

### Process roles for an on-prem layout

`BOMAGENT_ROLE=web` (API + SPA + maintenance: outbox relay, stuck-run reaper, daily audit anchors; must always be on) and `BOMAGENT_ROLE=worker` (ingest/agent/KB consumers, no maintenance loop) from one image. A worker still serves `/v1` on its port (README), so it must be firewalled. Each process opens its own DB pools: `db_pool_size` 5 (app role) + 2 (platform role) (`all-in-one/app.py:~108`, `create_app` ~lines 214-219).

## A4. Sizing facts (numbers found in code)

| Topic | Value | Source |
|---|---|---|
| Queue backend | Postgres table `app.queue_messages`. Claim = CTE `SELECT ... ORDER BY visible_at, enqueued_at LIMIT n FOR UPDATE SKIP LOCKED` + `UPDATE`; a dead-letter `UPDATE ... SKIP LOCKED` runs in the same transaction on every poll. NO `LISTEN/NOTIFY`: the long-poll re-queries every `queue_poll_interval_s` = 1.0 s. Each idle consumer therefore issues about 1 write transaction/s; 3 queues = about 3 tx/s per process at idle | `messaging.py:228-336`, `config.py` |
| Visibility / redrive | ingest 600 s, runs 3600 s, kb 900 s; max receive 5; runs heartbeat 300 s extending by 900 s; stale-run resume 1200 s; dead-letter purge after 14 days | `messaging.py:~400-412`, `all-in-one/app.py:~109` |
| Consumer concurrency | One message at a time per queue per process (`max_messages=1`, `all-in-one/app.py:~308`): 1 ingest + 1 run + 1 KB job per process. Scale out with more `worker` processes (SKIP LOCKED makes that safe) | `all-in-one/app.py:~305-320` |
| Per-run agent fan-out | LangGraph `max_concurrency` = `RunConfig.concurrency`, default 8 (max 64) | `agents/contracts.py:26`, `variant_a.py:256`, `variant_b.py:297` |
| Per-tenant LLM concurrency | MISSING in the app ("no per-tenant cap", `runbooks/capacity.md`); `ARCHITECTURE.md` §9 promises one. Plan caps: `max_concurrent_runs` pilot 2 / team 5 / business 10 / enterprise 25; `llm_budget_eur_per_month` 50 / 500 / 2500 / 25000; storage 2 / 20 / 100 / 1000 GiB | `plans.py:27-40` |
| Upload limits | single file 64 MiB (`MAX_UPLOAD`, `routers/projects.py:35`; `MAX_FILE_BYTES`, `cad-parsers/base.py:13`); project <= 50 files and 256 MiB (`sandbox.py:73-74`); KB document 64 MiB (`kb/extract.py:23`) | |
| Parse sandbox (per file) | RLIMIT_AS 1024 MiB, CPU 60 s, wall-clock 90 s, reply cap 64 MiB; env `BOMAGENT_PARSE_MEMORY_MB`, `_CPU_SECONDS`, `_TIMEOUT_SECONDS`; the KB extractor has `BOMAGENT_KB_EXTRACT_*` equivalents | `sandbox.py:44-47,119-132` |
| Malware scan | `SCAN_CONCURRENCY = 4`, clamd timeout 30 s | `ingest-worker/handler.py:71`, `scanner.py:34` |
| LLM call timeouts | per call = base + max_tokens/15 s (cap 900 s); connect 10 s; app retries 2; gateway `num_retries: 0`, `request_timeout` 900 | `chat.py:170-200`, `gateway_config.py:70-80` |
| Run limits | `run_timeout_s` 3600; SSE interval 1 s, timeout 900 s; trace column cap 262 144 B | `api/app.py:174-176`, `trace_cap.py:19` |
| Reference footprint | Pilot VM: shared-cpu-2x, 2 GB RAM for API + 3 workers + one sandboxed parse (1 GiB AS); request concurrency soft 50 / hard 100. All capacity numbers are explicitly unmeasured ("no figure here is measured", `runbooks/capacity.md`; the k6 scenarios in `capacity-k6.md` are not run) | `fly.toml`, `capacity.md` |
| Embeddings | Settings default `embedding_model = "fake-embedding"` (`api/app.py:169`); `HashingEmbeddings` (1024-dim feature hashing) is allowed only in local/test or with `allow_fake_llm` (`api/app.py:227-236`). Real path: gateway `/v1/embeddings`, batch 64, timeout 60 s, dims fixed 1024 = `kb.chunks.embedding vector(1024)` + HNSW cosine index (`0002_knowledge_base.py:91,99`). Enabled catalogue entry: `mistral-embed-eu` (cloud). `titan-embed-v2-eu` and `cohere-embed-multilingual-eu` are disabled (Bedrock). No local embedding entry. Changing the model needs the `embedding-reindex.md` runbook | `embeddings.py`, `models.yaml` ~520-540 |
| Local LLM catalogue | `ollama-qwen3-8b` (5.2 GB download, about 8 GB RAM), `qwen3-14b` (9.3 GB, 12 GB), `llama3.1-8b` (4.9 GB, 8 GB), `mistral-small-24b` (14 GB, 18 GB, 32K ctx), `ministral-3-8b` (6 GB, 9 GB), `gpt-oss-20b` (14 GB, 16 GB, 128K ctx), all `enabled:false`, `verified:false`. `vllm-self-hosted`: "model-serving on EC2 GPU, behind a feature flag (ADR-0003)", disabled. No GPU sizing, no vLLM compose profile, and no evidence that these models meet the structured-output and tool-call needs of the agents (`ARCHITECTURE.md` §9) | `models.yaml:47-126,~455-495` |
| GPU box | No documented requirement. From the catalogue notes alone: a 24B-class model needs about 18 GB RAM, a 20B-class about 16 GB; a run fans out to `concurrency` = 8 parallel calls (up to 900 s each) by default. This is an inference from the notes, not a measurement | |

## A5. Doc drift

Spot checks of `docs/platform/AS_BUILT.md` rows against the code:

| # | AS_BUILT row | Check | Result |
|---|---|---|---|
| 1 | "Transactional e-mail (Amazon SES): planned; none; invitations are links, no mail sender in code" | `bomagent_common/mailer.py` has `SmtpMailer`, `LogMailer`, `invitation_mail` (PL+EN); wired in `api/app.py:241-250`; settings `smtp_*` (`app.py:124-130`) | CONTRADICTED. SMTP is implemented, SES is not. The row and `ARCHITECTURE.md` §2 (diagram "Amazon SES") are wrong in different ways. Not an on-prem blocker: SMTP is what on-prem needs. |
| 2 | "LLM gateway ... `check_environment` exists but no service calls it at start" | `grep -rn check_environment` finds only the definition and a comment claiming "the value is checked at gateway start (check_environment)" (`eu_guard.py:106`) | CONFIRMED. The comment is misleading: `AZURE_API_BASE` is never validated at runtime, so the render-time EU guard has a gap. |
| 3 | "Langfuse ... no Langfuse SDK or exporter in the application code" | grep for langfuse in py/ts: only the `chat.py:252` comment, `aws-init/init.py:13` bucket name, `tools/platform_arch.py` | CONFIRMED |
| 4 | "All-in-one image with process roles: implemented, used by the Fly + Supabase pilot" | `services/all-in-one`, `allinone.Dockerfile`; roles `all/web/worker` | CONFIRMED. The row omits that all-in-one accepts only the postgres queue, so it already works without SQS. |
| 5 | "Queues (SQS + DLQ): implemented / configured" | `messaging.py` has `SqsQueue`, `InMemoryQueue` and `PostgresQueue` (migration 0013) | PARTIAL. The Postgres queue is a full third backend and the one the pilot uses; it has no row of its own. |
| 6 | "Identity: Cognito, SAML/OIDC per organisation: implemented / configured" | `sso.py`, `routers/sso.py`, `0010_sso.py`: federation exists only through `CognitoIdentityProviders`. The SPA mode `oidc` has no emitter (`all-in-one/app.py:383-405`) | CONFIRMED for the code, but the claim does not hold for non-Cognito deployments. The row should say "Cognito only". |
| 7 | "Malware scan: EICAR default, optional ClamAV: implemented" | `scanner.py` `EicarScanner`/`ClamdScanner`/`scanner_from_env` | CONFIRMED. There is no clamd in any compose or image, so "EICAR default" means no real malware detection by default. |

Other contradictions between `ARCHITECTURE.md`, `AS_BUILT.md` and the deploy paths:

- Three deploy paths with different capabilities: AWS CDK (`infra/cdk/lib/*.ts`; SQS, Cognito, S3 Object Lock, separate services, never deployed), Fly + Supabase (`deploy/supabase`; all-in-one, Postgres queue, Supabase Auth; the only one actually running) and dev compose (moto, separate images, no SPA). No document says which path the on-prem design should follow. `ADR-0018-deployment-tiers.md` lists Standard (Fly + Supabase) and Enterprise (AWS) only, ADR-0002 is "AWS EU only", and nothing mentions customer-hosted.
- `ARCHITECTURE.md` §6: "the application depends solely on the OIDC standard - the provider can be replaced (e.g. with Keycloak) without changes in the modules". The API half is true (`TokenVerifier` with configurable JWKS and claim names). The SPA half is false (Cognito and Supabase endpoints are hardcoded in `oidc.ts` and `supabase.ts`).
- `ARCHITECTURE.md` §9 item 2 promises "a per-tenant concurrency limit" and §5/§8 "budgets and limits per tenant in the gateway". `AS_BUILT.md` says per-tenant gateway budgets do not exist, and `capacity.md` says there is no per-tenant concurrency cap.
- `ARCHITECTURE.md` §3: "ingest-worker ... sandbox, no network". Compose models this with an internal network. The all-in-one process parses in the same container with only the in-process sandbox (`deploy/supabase/README.md:182` admits the sharing on Fly).
- `ARCHITECTURE.md` §12 "no Kubernetes" versus an on-prem audience that will ask for Helm.
- The compose header says secrets live "in AWS Secrets Manager only", but the app has no Secrets Manager client (ECS injects env vars).
- `AS_BUILT.md` is dated 2026-11 and does not mention `0017_design_revisions` (ADR-0021). Not an on-prem issue.

## A6. Findings

### ONP-A-01 (High): No generic OIDC or SAML sign-in; the SPA signs in only via Supabase or Cognito
- Evidence: `apps/web/src/lib/oidc.ts:12-13,186,205` (Cognito `/oauth2/token`, `/logout`), `apps/web/src/lib/supabase.ts` (GoTrue `/auth/v1/*`); `services/all-in-one/src/bomagent_allinone/app.py:383-405` (`/config.json` emits only `local`/`supabase`, else 404); `api/app.py:310-312` (local IdP refused outside local/test); `api/app.py:363-373` (federation only through Cognito, else `UnavailableIdentityProviders`). `ARCHITECTURE.md` §6 claims provider portability.
- Impact: a customer on Entra ID, ADFS, Keycloak or Okta cannot sign in at all unless they run Supabase GoTrue or Cognito (not on-prem). The SSO admin UI and API (`routers/sso.py`) are dead outside AWS.
- Recommendation: add a discovery-based OIDC code + PKCE flow in `apps/web/src/lib/oidc.ts` (endpoints from `.well-known/openid-configuration`; the `AuthConfig` `oidc` variant should carry `issuer` and `clientId`, not a Cognito `domain`); emit `mode: "oidc"` from `config_json` in `services/all-in-one/src/bomagent_allinone/app.py` (new settings `oidc_client_id`, `oidc_redirect_uri`) and extend `spa_csp()` for the IdP origin; add a `ConfiguredIdentityProviders` (single customer IdP, no per-org federation) in `services/api/src/bomagent_api/sso.py`; document role/group claim mapping. Add an e2e test against a Keycloak container. Effort L.

### ONP-A-02 (High): No supported path for a customer-hosted LLM or embedding model
- Evidence: the four guards in A1 (`api/app.py:362`, `catalog/__init__.py:77`, `gateway_config.py:49,65`, `eu_guard.py:97,104-120`, `all-in-one/app.py:147-149`). Embedding: `api/app.py:169,227-236`, `models.yaml` (no local embedder), `vector(1024)` in `0002_knowledge_base.py:91`.
- Impact: in an air-gapped site the only AI route is a model server inside the customer network. In `prod`/`staging`/`dev` such a model cannot be selected, rendered into the gateway or reached over `http://`. Without an embedder, KB retrieval is full-text only, because hashing embeddings are refused outside local/test.
- Recommendation: add a provider class `customer_hosted` (residency `on-prem`) to `packages/py/llm/src/bomagent_llm/catalog/__init__.py` and `eu_guard.py` (accept an operator-set `api_base`, check it is not a public cloud host instead of checking an EU region); render it in `gateway_config.py`; add `BOMAGENT_ALLOW_LOCAL_MODELS` (new) feeding `allow_local_models` in `api/app.py` and `all-in-one/app.py`; relax the blanket `https://` rule for `llm_gateway_url` in `all-in-one/app.py` `_supabase_defaults`; add a self-hosted embedding entry with `dimensions: 1024` plus the reindex steps of `docs/platform/runbooks/embedding-reindex.md`; add a vLLM compose profile and a tested model shortlist (structured output, tool calls). Effort M-L.

### ONP-A-03 (High): `https://` is mandatory for every endpoint in a non-local environment, with no way to trust an internal CA
- Evidence: `api/app.py:70-74,140-149` (`oidc_jwks_url`, `oidc_userinfo_url`, `s3_endpoint_url`), `all-in-one/app.py:147-149`; the only CA setting is `db_ssl_root_cert` (`config.py`); `SmtpMailer` uses `ssl.create_default_context()`.
- Impact: internal services behind a private PKI require the CA in the container trust store. httpx uses certifi (`SSL_CERT_FILE`), botocore `AWS_CA_BUNDLE`, smtplib the OpenSSL default. None of this is documented or tested. Plain-HTTP internal services push admins to `BOMAGENT_ENVIRONMENT=local`, which enables the mock IdP and fake-LLM defaults.
- Recommendation: add a single `BOMAGENT_CA_BUNDLE` that `services/all-in-one/src/bomagent_allinone/__main__.py` exports as `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE` and `AWS_CA_BUNDLE`; allow RFC 1918 or an explicit allowlist in `require_https()` (`api/app.py:70`); add `smtp_tls` mode and CA to `bomagent_common/mailer.py` and `api/app.py:124-130`. Test with a private-CA MinIO and Keycloak. Effort S-M.

### ONP-A-04 (High): No on-prem distribution artifact; compose is dev-only, images are arm64-only with unpinned bases
- Evidence: `deploy/compose/compose.yaml:1-3` ("Nothing here is for production"), `local-*` default passwords (lines 16-18, 33-36), `otel-lgtm` dependency of every service (~line 11); no `Chart.yaml` or kustomization; `.github/workflows/main.yml:55` `--platform linux/arm64`; `grep "@sha256" deploy .github` is empty; no `web` service in compose; `rollback.md`, `backup-restore-dr.md` and `capacity.md` are Fly/Supabase specific.
- Impact: IT must assemble the install from several Dockerfiles and a dev stack. x86 hosts (most customers) have no published image. No offline image bundle, no signed digests, no upgrade or backup procedure for a self-run Postgres and MinIO.
- Recommendation: create `deploy/onprem/` (compose and Helm) with `postgres` (external or bundled), `minio` (or external S3), `litellm` (with `LITELLM_LOCAL_MODEL_COST_MAP=True`), `web` and `worker` roles of `deploy/docker/allinone.Dockerfile`, a `migrate` one-shot, optional `clamd`, a reverse proxy, secrets via `*_FILE`; pin bases by digest in `deploy/docker/*.Dockerfile`; add an amd64 + arm64 release job under `.github/workflows/` that emits an OCI tarball and SBOM; write `docs/platform/runbooks/onprem-upgrade.md`. Effort L.

### ONP-A-05 (Medium): Default malware scanning is the EICAR stub; no ClamAV in any distribution
- Evidence: `services/ingest-worker/src/bomagent_ingest/scanner.py` `scanner_from_env` returns `EicarScanner` when `BOMAGENT_MALWARE_SCAN_CLAMD_ADDR` is unset; no clamd service in `compose.yaml`; `AS_BUILT.md` GuardDuty row.
- Impact: manufacturers will ask what scans uploaded design files; an air-gapped freshclam needs a mirror.
- Recommendation: add a `clamd` service and a signature-mirror procedure to the on-prem compose; require `BOMAGENT_MALWARE_SCAN_CLAMD_ADDR` when `BOMAGENT_ENVIRONMENT=prod` (settings validator in `services/all-in-one/src/bomagent_allinone/app.py`). Effort M.

### ONP-A-06 (Medium): The queue polls Postgres every second per queue, with a write transaction; no LISTEN/NOTIFY
- Evidence: `messaging.py:~282-336` (`_receive_once` always runs the dead-letter `UPDATE ... SKIP LOCKED` and the claim CTE, then `asyncio.sleep(poll)`), `config.py` `queue_poll_interval_s = 1.0`, three consumers per process (`all-in-one/app.py:~305`).
- Impact: N worker processes put about 3N write transactions per second on the database at idle (WAL and vacuum churn on `app.queue_messages`). Acceptable for 1-3 processes, but unmeasured and undocumented. Latency floor is 1 s.
- Recommendation: add `LISTEN/NOTIFY` wake-ups in `PostgresQueue.send`/`receive` (`bomagent_common/messaging.py`) and move the dead-letter pass out of the hot path; document the load in `docs/platform/runbooks/capacity.md`; run the `capacity-k6.md` scenarios on x86 and record numbers. Effort M.

### ONP-A-07 (Medium): The client-IP header and proxy trust are Fly-shaped
- Evidence: `all-in-one/app.py:77` (default `Fly-Client-IP` only if `FLY_APP_NAME`), `api/app.py:418-426` (per-IP limits off and audit `source_ip` = proxy when unset), `FORWARDED_ALLOW_IPS="*"` in `fly.toml`, `shutdown.py:133` `proxy_headers=True`.
- Impact: behind a customer reverse proxy the default install has no per-IP rate limit on unauthenticated endpoints (`/v1/sso/discover`) and the audit log records the proxy address, which weakens audit evidence.
- Recommendation: refuse to start in `prod` without `BOMAGENT_CLIENT_IP_HEADER` or an explicit opt-out (`_install_guards` in `services/api/src/bomagent_api/app.py`); document `X-Forwarded-For` with `FORWARDED_ALLOW_IPS=<proxy CIDR>` in the on-prem runbook. Effort S.

### ONP-A-08 (Medium): Compose LiteLLM lacks the offline cost-map flag; the tiktoken fetch is unchecked
- Evidence: `deploy/docker/llm-gateway.Dockerfile` (`LITELLM_LOCAL_MODEL_COST_MAP=True`), `deploy/compose/compose.yaml:102-113` (not set); tiktoken behaviour inside the upstream image not testable here.
- Impact: the compose gateway tries to reach GitHub at start; in an air-gapped host this delays start and logs failures. Unknown tiktoken download inside the image.
- Recommendation: add the variable (and a baked-in `TIKTOKEN_CACHE_DIR`) to the `litellm` service in `deploy/compose/compose.yaml` and the on-prem bundle; add an air-gapped smoke test (network disabled) next to `just smoke` in `justfile`. Effort S.

### ONP-A-09 (Medium): Config has no secret-file, validation or install-check story
- Evidence: `config.py:17-30` (env only; `database_password`, `llm_gateway_key`, `smtp_password` read from env); misconfiguration surfaces at `create_app` (`all-in-one/app.py:~213`); `__main__.py` COMMANDS = serve, migrate, bootstrap, seed-kb, no check command.
- Impact: secrets visible in the process environment and `docker inspect`; errors appear at runtime, not at install.
- Recommendation: support `BOMAGENT_*_FILE` through `pydantic-settings` `secrets_dir` in `packages/py/platform-common/src/bomagent_common/config.py`; add a `check` command to `services/all-in-one/src/bomagent_allinone/__main__.py` that validates DB roles/RLS, S3 write, gateway reachability and SMTP and prints a table. Effort S-M.

### ONP-A-10 (Medium): Upgrade, rollback, backup and capacity runbooks are Fly/Supabase-specific
- Evidence: `docs/platform/runbooks/rollback.md` (Fly commands), `capacity.md` (Fly VM sizing, "no figure here is measured"); `packages/py/db-migrations/README.md:74-96` expand/contract policy (good); downgrade roundtrip VERIFIED (A3).
- Impact: no tested N to N+1 path with the customer's own backup tool, no supported version-skip policy, and no statement whether a maintenance window is needed (`strategy=immediate`).
- Recommendation: add `docs/platform/runbooks/onprem-upgrade.md` (snapshot or pg_dump, `migrate`, `web` then `worker` restart, rollback by restore) and state the version-skip policy in `packages/py/db-migrations/README.md`. Effort S.

### ONP-A-11 (Medium): Audit anchors need an operator-chosen write-once store
- Evidence: `bomagent_common/audit_anchor.py` (`S3AnchorSink`, local dir sink), `api/app.py:91-93`.
- Impact: with no sink configured no external anchor exists, and a local directory on the app host can be rewritten by a host admin, which weakens the immutable-audit claim (area D to judge).
- Recommendation: make an anchor sink mandatory in `prod` at startup in `services/api/src/bomagent_api/app.py`, document a MinIO object-lock bucket as default, and add a verification CLI in `packages/py/cli`. Effort S.

### ONP-A-12 (Low): Doc drift
- Evidence: A5 rows 1, 5, 6; the ADR-0018 gap; `eu_guard.py:106` comment.
- Recommendation: update `docs/platform/AS_BUILT.md` (mail row: SMTP implemented; add a PostgresQueue row; "Cognito only" note); add `docs/adr/0022-onprem-deployment-tier.md` and a `docs/DECISIONS_LOG.md` row; fix the comment in `packages/py/llm/src/bomagent_llm/eu_guard.py` and call `check_environment` at gateway start (`deploy/docker/llm-gateway.Dockerfile`). Effort S.

### ONP-A-13 (Low): Hygiene items
- `deploy/supabase/fly.toml:34-45` commits a real Supabase project ref and publishable key (public by design); keep it out of an on-prem bundle.
- `deploy/docker/python-service.Dockerfile` downloads the RDS CA at build time (~lines 23-33): needs internet and is pointless on-prem.
- Problem-type URIs point to `https://bomagent.eu/problems/` (`bomagent_common/problems.py:18`): the domain must stay resolvable, or the URI should be relative.
- Offline rebuilds at a customer site would need a mirror or vendored cache for `uv.lock` and `pnpm-lock.yaml`; relevant only if the customer builds images.
- No error-reporting channel exists (no Sentry/GlitchTip): on-prem support depends on logs and OTLP, which should be documented as a support-bundle procedure.
