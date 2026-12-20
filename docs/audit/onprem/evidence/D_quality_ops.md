# Evidence D (engineering quality) and E (operations) - on-prem lens

Collected 2026-12-08 on branch `audit/onprem-2026-12-09`, read-only. Status vocabulary: MISSING / PRESENT-UNTESTED / VERIFIED.
No test suite was run; test facts come from static reading and greps.

## Summary

- Engineering quality is high for a pre-GA codebase: strict mypy, layered import-linter contracts, 124 Python test files (~1,065 `def test_`), behaviour-oriented tests (0 `assert_called*` vs 2,786 `assert`), a blocking tenant-isolation job, Schemathesis contract fuzzing, migration up/down round-trip, per-package coverage baseline with a no-drop gate.
- Weak spots for on-prem: (1) the CI contract job does not check that `services/api/openapi.json` is fresh versus code (only the TS client is diffed against the JSON file); (2) isolation suite covers DB tables, queue and KB, but not HTTP endpoints or object storage; (3) CI never builds/tests an on-prem topology (compose uses `moto` as an AWS emulator, no MinIO/Postgres-queue profile).
- Operations for a customer IT team is the big gap: no `/metrics` Prometheus endpoint (OTLP push only), no alert rules or dashboards outside CloudWatch CDK, no support bundle, runbooks are written for Fly/Supabase/AWS and owner-operator, no install/upgrade/cert-rotation/secret-rotation guide for a generic Docker/Kubernetes host, readiness checks only the database, backups are manual `pg_dump` instructions with an untested (never run) restore drill and unaccepted RPO/RTO.

---

## D1. Module boundaries (import-linter)

Config: `pyproject.toml:163-207` (`[tool.importlinter]`, `include_external_packages = true`, 15 root packages). Run through `just lint` (CI job `static`).

| Contract | What it enforces | Evidence |
|---|---|---|
| Layered architecture | allinone > (api, ingest, agent_worker, kb_indexer) > cli > agents > (kb, eval) > (cad, rules, llm) > (bom, common, migrations); services independent of each other | `pyproject.toml:172-185` |
| API layers | routers > services > repositories | `pyproject.toml:187-194` |
| Routers never import repositories | `forbidden`, `allow_indirect_imports = true` | `pyproject.toml:196-201` |
| Domain purity | bom/rules/cad/eval must not import sqlalchemy, fastapi, httpx, boto3, bomagent_common | `pyproject.toml:203-207` |

Observations:
- No `ignore_imports` escape hatches (`grep ignore_imports pyproject.toml` empty). Good.
- Gaps: no contract forbidding `bomagent_llm` / `bomagent_agents` from importing cloud SDKs (boto3) directly, so "no outbound/cloud calls from domain libs" is not enforced except in the 4 domain packages. No contract that `bomagent_ingest` (sandboxed parser worker) must not import the LLM client (compose enforces it by network only, `deploy/compose/compose.yaml:215-245`).
- `tools/arch.py` and `tools/platform_arch.py` exist (architecture doc generators, not checked further).

## D2. Tests

### Per package (static count, `grep -rE "^\s*(async )?def test_"` in `test_*.py`)

| Package / service | test files | test functions |
|---|---|---|
| packages/py/agents | 10 | 43 |
| packages/py/bom-core | 6 | 47 |
| packages/py/cad-parsers | 12 | 110 |
| packages/py/cli | 4 | 44 |
| packages/py/db-migrations | 5 | 19 |
| packages/py/eval | 3 | 35 |
| packages/py/kb | 4 | 30 |
| packages/py/llm | 5 | 58 |
| packages/py/platform-common | 16 | 107 |
| packages/py/rules | 1 | 14 |
| services/agent-worker | 2 | 21 |
| services/all-in-one | 2 | 36 |
| services/api | 26 | 198 |
| services/ingest-worker | 2 | 22 |
| services/kb-indexer | 4 | 21 |
| tests/ (root: isolation, services, smoke, tools) | 22 | 149 |
| Total Python | ~124 | ~954 (+ parametrize expansions; 98 `parametrize` uses) |
| Frontend vitest (apps/web/src, packages/ts) | 36 files | ~177 `it/test(` |
| Playwright (apps/web/e2e) | 7 specs (compare, organisation, run-flow, sso, kb, mobile, visual) | ~13 |
| CDK jest (infra/cdk/test) | 3 (single-account, security, synth) | n/a |

Markers (`pyproject.toml:135-142`, `--strict-markers`): `integration` (53 uses; 42 test files), `isolation` (7), `contract` (1), `smoke` (1), `e2e`, `slow`. Default addopts exclude `smoke` and `e2e`.

### Mocks vs behaviour (sample judgement)
- 0 uses of `assert_called*/assert_awaited*/call_count` in all tests; 2,786 plain `assert`s. Only 5 of 124 files use MagicMock/AsyncMock/patch.
- Sampled (read headers/greps): `tests/isolation/test_platform_isolation.py` (real Postgres, real roles), `packages/py/db-migrations/tests/test_downgrade_roundtrip.py` (real DB, schema fingerprint), `services/api/tests/test_contract.py` (Schemathesis on ASGI app + real DB), `packages/py/cad-parsers/tests/test_hostile_inputs.py` and `test_sandbox.py` (monkeypatch used for process limits), `tests/tools/test_restore_drill.py` (12 patches, subprocess stubs; plus `test_restore_drill_integration.py`), `packages/py/cli/tests/test_experiment.py` (28 monkeypatches, thesis harness), `services/api/tests/test_members.py`, `test_api_hardening.py`, `services/all-in-one/tests/test_allinone.py`. Verdict: predominantly behavioural against a real Postgres (Testcontainers); mocking is concentrated in tools/CLI. No red flag.
- LLM is a deterministic fake (`BOMAGENT_ALLOW_FAKE_LLM`, `bomagent_agents/fake_responder.py`): correct for CI (rule 7), but means agent quality on real models is only covered by `nightly-evals.yml`.

### Cross-tenant isolation suite (`tests/isolation/`, 5 files, `pytest -m isolation`)

| File | Covers |
|---|---|
| test_foundation_isolation.py | every tenant table has FORCED RLS (catalogue guard, `:33`), app role without BYPASSRLS (`:60`), no context = no rows, audit writes, tenant setting not leaking between transactions |
| test_platform_isolation.py | projects, revisions, runs, bom.versions (parametrized `:58`), foreign-parent references, BOM immutability, memberships, invitations, API-key lookup, SSO rows/domains, files/runs vs foreign revision |
| test_kb_isolation.py | KB retrieval, global corpus read-only, platform role cannot touch tenant rows, snapshots private |
| test_queue_isolation.py | Postgres queue tenant envelope and consumer context |
| test_onboarding_isolation.py | tenant-creation SECURITY DEFINER function hardening |

Status: VERIFIED at DB level. NOT covered (MISSING): HTTP-level cross-tenant tests through the API (IDOR on `/v1/...` with another org's id; only partial in `services/api/tests/test_api_hardening.py` - not marked `isolation`, so not in the blocking job), object store keys (files bucket prefix isolation), audit-anchor bucket, exports (`test_org_export.py` not marked isolation), LLM gateway per-tenant key/cache, trace storage, Redis/valkey/Langfuse. Also the `isolation` job runs only `-m isolation`; `python-tests` excludes it (`pr.yml:79`), fine as long as the job stays required.

### Migrations
- 17 files in `packages/py/db-migrations/src/bomagent_migrations/versions`.
- VERIFIED round trip: `packages/py/db-migrations/tests/test_downgrade_roundtrip.py` (every revision down and up, schema fingerprint identical, OPS-08), `test_revisions_roundtrip.py`, `test_design_revisions_migration.py`.
- Static lint `tools/migration_lint.py` (+ `tests/tools/test_migration_lint.py`): single head, non-trivial downgrade, lock-time hazards, expand/contract.
- Upgrade-with-data test (old release data migrated to new schema) not found: MISSING.

### Contract tests
- Schemathesis (`schemathesis>=3.39`, `pyproject.toml:62`), `services/api/tests/test_contract.py:77` `test_api_conforms_to_contract`: checks no 5xx, status code, content type, response schema against `/openapi.json` of the live app on a real DB. VERIFIED (1 test function, many generated cases). Runs as CI job `contract`.
- Runs only with auth mode `local`; OIDC/API-key auth paths not fuzzed.

### Frontend
- vitest 36 files / ~177 cases (screens, api client, idempotency, oidc, problems, quota), `a11y.test.ts`; Playwright critical set via `just e2e` in job `stack-smoke` (needs compose stack, fake LLM); `visual.spec.ts`, `mobile.spec.ts`.
- No test in the CI that the built SPA works offline/air-gapped (no external fonts/CDN requests); `grep` for that not performed - see handoff item.

### Coverage gates
- `tools/check_coverage.py:24` thresholds `packages/py` 85%, `services` 75%; per-package no-drop vs `tools/coverage-baseline.json` (all 15 packages 87-99%; lowest kb-indexer 87.65, api 91.29). Branch coverage on (`pyproject.toml:147-150`). VERIFIED (`tests/tools/test_check_coverage.py`). No frontend coverage gate seen.

## D3. CI (`.github/workflows/`)

| Workflow | Trigger | Runs | Notes |
|---|---|---|---|
| pr.yml | pull_request, push to main/feat/fix/chore/claude, dispatch | `changes` (docs-only detect), `static` (just lint: ruff, mypy, import-linter), `python-tests` (unit+integration, Testcontainers Postgres, coverage gate), `isolation` ("tenant isolation (blocking)"), `contract` (Schemathesis), `typescript` (biome, tsc, vitest, build, `check-generated`), `stack-smoke` (compose + smoke + Playwright), `allinone` (build image, bootstrap, migrate, serve, readyz), `llm-gateway` (EU-only render check, image build), `security` (gitleaks, trivy fs CRITICAL/HIGH exit 1), `cdk` (synth + cdk-nag) | Job-level `if` for docs-only (no workflow-level paths filters, so required checks always report). DB tests run on every PR (Testcontainers). Secrets: only `GITHUB_TOKEN`. Actions pinned by SHA. |
| main.yml | push main | image build/publish (81 lines; not read in detail) | |
| supply-chain.yml | schedule, dispatch, PR with paths | trivy image scan, SARIF upload (`continue-on-error` on upload) | |
| sast.yml | schedule, dispatch, PR with paths | SAST | |
| codeql.yml | PR, push, schedule | CodeQL | |
| dast-zap.yml | schedule, dispatch | `just up-core`, `just smoke`, ZAP baseline | not blocking |
| smoke.yml | dispatch only | smoke against deployed env, uses `SMOKE_TENANT_API_KEY` secret | not blocking |
| nightly-evals.yml | schedule, dispatch | evals against real gateway, uses `BOMAGENT_LLM_GATEWAY_URL/KEY` secrets | only job that touches real LLMs |
| deploy-env.yml | (44 lines) | AWS deploy | AWS only |
| decisions-pending.yml | schedule | reminder of pending decisions | |

On-prem relevance:
- No workflow produces a customer deliverable: no signed images, no SBOM attached to a release, no offline bundle (`docker save`), no Helm chart/compose-for-production artifact, no versioned release notes pipeline. Trivy scans filesystem and images, but SBOM/cosign: MISSING (grep for syft/cosign in workflows returned nothing).
- `pr.yml` `contract` job: `uv run pytest -m contract` only; no "regenerate OpenAPI and `git diff --exit-code`" step (see D4).
- `stack-smoke` and `allinone` test the AWS-emulator compose (moto) and the Supabase all-in-one, never a Postgres-queue + MinIO on-prem topology.

## D4. API quality

| Item | Finding | Evidence | Status |
|---|---|---|---|
| RFC 9457 | One handler set: `install_problem_handlers` registers ProblemError, StarletteHTTPException, RequestValidationError and catch-all Exception, media type `application/problem+json`, includes trace id | `packages/py/platform-common/src/bomagent_common/problems.py:15-17,60-130`; installed once by `create_service_app` (`service.py:40`) | VERIFIED (Schemathesis content-type conformance) |
| Idempotency keys | `services/api/src/bomagent_api/idempotency.py`, used in runs/projects/exports/members/api_keys routers; TTL 24 h purge `maintenance.py:44`, `expire_idempotency_keys` `:209` | tests `services/api/tests/test_maintenance.py`, `test_api_hardening.py` | VERIFIED |
| Maintenance loop | runs inside every API process via lifespan (`maintenance.py:311-346`); with N replicas it runs N times, no leader lock seen | `maintenance.py:319-338` | PRESENT-UNTESTED for multi-replica |
| Cursor pagination | `services/api/src/bomagent_api/pagination.py`, used by audit, api_keys | | PRESENT (tests not individually checked) |
| OpenAPI contract file | `services/api/openapi.json` generated by `just openapi` (`justfile:83`, `python -m bomagent_api.openapi`). TS client check-generated diffs `schema.gen.ts` vs the JSON (`packages/ts/api-client/package.json:11`). No CI step regenerating the JSON from code and diffing. Schemathesis fuzzes the live `/openapi.json` not the committed file, so drift between the file and the code can go unnoticed | grep of `.github/workflows` and `tests/` for "openapi" found only the contract test | MISSING (freshness gate) |
| Versioning | `/v1` prefix | `smoke`, README | VERIFIED |

## D5. Logging

- structlog JSON to stdout, `configure_logging` (`packages/py/platform-common/src/bomagent_common/logging.py:84-103`); `log_json` setting toggles console renderer.
- Redaction processor: drops content-like keys (`content`, `file_content`, `prompt`, `messages`, `completion`, `text`, `body`) and masks `password/secret/token/authorization/api_key/cookie/dsn/database_url` plus suffixes `_token _secret _password _key _dsn` (`logging.py:17-36`). Limits: key-name based only; values embedded in free-text messages or exception strings (e.g. a DB URL in a traceback via `format_exc_info`, `logging.py:98`) are not scrubbed. Test: `packages/py/platform-common/tests` (logging tests exist; not individually enumerated). Status VERIFIED for key-name redaction, MISSING for value/traceback scrubbing.
- Correlation: `trace_id`, `span_id`, `tenant_id` added to every log line (`logging.py:75-81`); problem responses carry the trace id (`problems.py:_trace_id`). VERIFIED by design; header propagation (`traceparent`, request-id echo) via OTel FastAPI instrumentation.
- Mixed formats: stdlib/uvicorn/sqlalchemy loggers are routed through `logging.basicConfig(format="%(message)s")` (`logging.py:101`) and uvicorn is started with `log_config=None` (`shutdown.py:132`), so uvicorn access/error lines are plain text interleaved with JSON lines. A customer's log parser (Filebeat/Promtail/Splunk) will see non-JSON lines. PRESENT-UNTESTED.
- Audit log separate (hash-chained `audit.events`, anchors), good for customer auditors.

## D6. Typing and debt (src only: `packages/py/*/src`, `services/*/src`, 185 files, 28,287 lines)

| Metric | Count | Note |
|---|---|---|
| `# type: ignore` | 19 | mostly untyped third-party libs: ezdxf (`cad-parsers/src/bomagent_cad/dxf.py:131-175`), odbpp (`odbpp.py:270,335,372`), `maintenance.py:311` |
| `cast(` | 5 | |
| `Any` | 335 | high; mypy strict still passes (explicit Any allowed) |
| `# noqa` | 35 | |
| TODO/FIXME/HACK | 0 in Python src | |
| Files > 500 lines (src) | 10 | `cli/experiment.py` 1375; `web SettingsScreen.tsx` 764; `RunScreen.tsx` 653; `cdk operations-stacks.ts` 607; `platform-common/messaging.py` 595; `cdk compute-stack.ts` 595; `kb/store.py` 587; `api/services/runs.py` 557; `agent-worker/handler.py` 530; `api/schemas.py` 503 |
| Duplication all-in-one vs separate services | none: all-in-one (595 lines in 3 files) imports and composes the services (`services/all-in-one/src/bomagent_allinone/app.py:32-58`) | good |
| Dead code hints | `packages/py/cli/.../experiment*.py`, `thesis_assets.py` are thesis tooling shipped inside the product package; `fake_server.py`, `fake_responder.py` shipped in `bomagent_agents` | on-prem image would carry test doubles; guarded by `BOMAGENT_ALLOW_FAKE_LLM` |
| Missing README | `deploy/compose`, `deploy/docker` (all packages/services have one) | CLAUDE.md demands module READMEs |
| Version | every service `__version__ = "0.1.0"` hard-coded (`services/api/src/bomagent_api/__init__.py:3`) | no release/versioning scheme tied to image tags |

---

## E1. Health endpoints and container HEALTHCHECK

- `health_router` in `packages/py/platform-common/src/bomagent_common/health.py`: `/healthz` returns static ok + version (liveness); `/readyz` runs the checks given by the service, 503 if any fails, and publishes `readyz_info` (all-in-one: llm and embeddings mode, `app.py:277`) - unauthenticated.
- Readiness checks per service:

| Service | /readyz checks | Evidence |
|---|---|---|
| api | `database` ping only (no queue, no object store, no LLM gateway, no migration-version check) | `services/api/src/bomagent_api/app.py:322-333` |
| ingest-worker, agent-worker, kb-indexer | `database` only | `.../ingest-worker/.../app.py:91`, `agent-worker app.py:133`, `kb-indexer app.py:118` |
| all-in-one | `workers.alive` (background consumers) only when run workers enabled; no database check listed | `services/all-in-one/src/bomagent_allinone/app.py:264` |

- Container HEALTHCHECK: both Dockerfiles probe `/healthz` (liveness) every 10 s, 6 retries (`deploy/docker/python-service.Dockerfile:42`, `allinone.Dockerfile:52`). No HEALTHCHECK in `llm-gateway.Dockerfile` (not verified). Compose does not use `/readyz` for dependency ordering of app services. A worker whose consumer loop died but whose HTTP server is alive stays "healthy" (unless readyz is used by the orchestrator).
- The all-in-one image runs Postgres-less app only; readiness gap: API replica with a broken S3/queue still reports ready. Status PRESENT; VERIFIED partly by `tests/services/test_service_health.py`.

## E2. Metrics, alerts, dashboards

| Item | Finding | Evidence |
|---|---|---|
| OTel metrics | Yes: runs, run duration, llm calls/tokens/cost per tenant, parse, malware scan, outbox, dead queue (11 instruments) | `packages/py/platform-common/src/bomagent_common/metrics.py:1-60` |
| Export | OTLP/HTTP push only (`otel_exporter_otlp_endpoint`), traces and metrics | `telemetry.py:64-100` |
| Prometheus `/metrics` | MISSING. `grep -ril "/metrics\|prometheus"` hits only compose (otel-lgtm), AS_BUILT, ADR-0010, ARCHITECTURE. A customer without an OTel collector gets nothing; with one they must configure the collector's Prometheus exporter themselves | `deploy/compose/compose.yaml:122` (grafana/otel-lgtm) |
| HTTP RED metrics | Only via FastAPI OTel instrumentation when OTLP configured (`telemetry.py:116`), `healthz` excluded | |
| Alert rules | Only CloudWatch alarms in CDK (`infra/cdk/lib/operations-stacks.ts:32`: 5xx, unhealthy API, DLQs, stuck queues). No Prometheus/Alertmanager rules, no Grafana dashboards JSON in repo (`find` for alert/dashboard/grafana/prometheus returned none) | MISSING for on-prem |
| Business-health signals | outbox dead / queue dead counters exist, but no alert definitions | |

## E3. Logs: format and destination

- JSON on stdout (D5); containers log to stdout, so any collector (Docker logging driver, Promtail, Filebeat, Fluent Bit) can ship them. Compose has the LGTM stack for local viewing only. No documentation for a customer on log shipping, field schema (`service`, `trace_id`, `tenant_id`, `level`, `timestamp`), retention, or on rotation (Docker `json-file` limits not set in compose). Plain-text uvicorn lines break strict JSON parsers (D5). Status: PRESENT-UNTESTED for shipping; docs MISSING.

## E4. Runbooks (`docs/platform/runbooks/`, 18 files, 1,272 lines)

Judged against a customer IT team (install, upgrade, backup, restore, cert rotation, secret rotation, diagnostics, scaling):

| Runbook | Audience / platform | Fit for customer IT |
|---|---|---|
| README.md | AWS multi-account first deployment, GitHub environments, ACM certs | AWS only |
| backup-restore-dr.md | Pilot (Supabase + Fly) and AWS (Aurora, S3); manual `pg_dump` to an "EU bucket"; drill | Partly reusable (drill, pg_dump); no on-prem storage/object-store backup, no scheduler, `fly`/Supabase wording (17 matches of fly/aws/supabase terms) |
| capacity.md / capacity-k6.md | Fly machine sizing; states "no number here is measured" | Not usable: no sizing guide (CPU/RAM/disk per N users, parser memory, DB size) |
| embedding-reindex.md | Generic DB procedure | Reusable |
| incident-response.md, on-call-escalation.md, security-incident-breach.md, tenant-offboarding.md | Vendor-as-operator/processor; GDPR processor roles | Written for the SaaS operator; on-prem the customer is controller and operator, vendor support model absent |
| key-rotation.md | `fly secrets`, `~/.mgr-ibm-pilot-secrets.env`, LiteLLM keys via `tools/pilot-llm-key.sh` | Fly-specific (33 matches); no rotation for DB roles, JWT/OIDC keys, API-key pepper, TLS certificates in a generic deployment |
| llm-gateway-pilot.md | Fly gateway app, Mistral/Azure OpenAI EU | Fly-only; no local-model-gateway production guide |
| local-models.md | Ollama on an Apple-silicon Mac for experiments | Relevant to air-gapped idea but explicitly "not production" |
| rollback.md | Fly release rollback, forward-only expand/contract; says never run `bomagent-migrate downgrade` in production | Concept reusable, commands Fly-only |
| single-account-dev.md | AWS single account | AWS only |
| social-login.md, supabase-access-token-hook.md, supabase-pilot.md | Supabase | Not applicable on-prem |
| supply-chain-pinning.md | Owner checklist for digests | Vendor-side |

Missing entirely (MISSING): install guide for a customer host (Docker/Podman/Kubernetes), hardware/sizing requirements, TLS termination and certificate rotation (the only cert work is the RDS CA bundle fetched at image build, `python-service.Dockerfile:17-31`), OIDC/LDAP/SAML IdP integration how-to for a corporate IdP (only Supabase/Cognito/social docs), upgrade procedure with version compatibility matrix and pre-upgrade backup, air-gapped image import, proxy/allowlist list of outbound hosts, log shipping, monitoring setup, license/entitlement handling, data retention/purge, uninstall.

Local stack caveat: `deploy/compose/compose.yaml:1-3` states "Nothing here is for production"; it contains default credentials (`local-admin`, `local-app`, `sk-local-only`), `moto` for S3/SQS (`:61-80`), `ollama`, Langfuse (clickhouse, valkey) and uses build contexts (needs the source tree). No production compose profile, Helm chart or install script exists; `tools/deploy.sh`, `tools/pilot-setup.sh` target the Fly pilot. `deploy/compose` and `deploy/docker` have no README.

## E5. Diagnostics

- `bomagent-ops` (`packages/py/cli/src/bomagent_cli/ops.py`): read-only, only `env` (BOMAGENT_* with secrets hidden; any name containing KEY/SECRET/PASSWORD/TOKEN/URL is hidden, `ops.py:47-56`) and `queries` (3 SQL snippets for stuck outbox/dead queue). No cloud, no DB connection. VERIFIED by `packages/py/cli/tests`.
- `tools/doctor.py`: checks the developer toolchain only.
- Support bundle: MISSING. Nothing collects versions of the 5 services + image digests, migration revision (alembic head vs DB), redacted config, `/readyz` of every service, queue depth, last N error log lines, Postgres version/extension versions/pgvector, disk usage, license state - all without customer data. `bomagent_common.audit` and `outbox` data would need explicit exclusion.
- `/readyz` of all-in-one leaks config facts unauthenticated (`readyz_info`, llm/embeddings mode) - acceptable but should be reviewed for the on-prem threat model.

## E6. Backup and restore

- Backup tooling: no scheduled job in repo; runbook instructs "operator machine or scheduled CI job" to run `pg_dump -Fc` (`backup-restore-dr.md:~40`), file bucket sync by hand, audit anchors in a separate write-once bucket (not restored; "anchors are immutable, so a legitimate seq loss (PITR restore ...) reads as tamper: needs a runbook and an epoch/retire mechanism before the first restore drill" - `docs/DECISIONS_LOG.md:99`). That mechanism is not implemented per this note: a restore on-prem would flag tamper. Status MISSING.
- `tools/restore_drill.py`: restores a dump to a new `restore_drill_*` database, row counts, `audit.verify_chain` per tenant with RLS-aware tenant context, `--dry-run`, safety refusal rules. VERIFIED by `tests/tools/test_restore_drill.py` and `test_restore_drill_integration.py`. Does not restore object storage or check file integrity/checksums vs DB rows.
- RPO/RTO: stated as targets, Pilot RPO <= 15 min with PITR (24 h without), RTO 8 h; AWS RPO <= 5 min, RTO 4 h (`backup-restore-dr.md:8-9`). Explicitly "targets proposed by the engineers ... owner must accept" (`DECISIONS_LOG.md:101`). No on-prem tier. No evidence a drill was ever run (the runbook says "run the first drill and record the measured RTO" as a TODO for the owner, `backup-restore-dr.md:~47`). Not measured.

---

## Findings

### ONP-D (quality)

| ID | Sev | Finding | Evidence | Recommendation |
|---|---|---|---|---|
| ONP-D-01 | Medium | OpenAPI file freshness is not gated. A customer integrating against `services/api/openapi.json` (and the TS client generated from it) can receive a stale contract; Schemathesis tests the live app, not the file | `pr.yml` contract job; `justfile:83`; `packages/ts/api-client/package.json:11` diffs only the generated TS | Add to `pr.yml` job `contract`: `just openapi && git diff --exit-code services/api/openapi.json`; change `services/api/tests/test_contract.py` to also assert `create_app().openapi() == json.load(openapi.json)` |
| ONP-D-02 | High | Isolation suite stops at the database. No `isolation`-marked HTTP/IDOR tests, no object-store prefix, export, or gateway key isolation, so the blocking CI job does not guard the layer an on-prem multi-department deployment (several design teams/orgs on one instance) depends on | `tests/isolation/*` (5 files, DB only); `services/api/tests/test_api_hardening.py` and `test_org_export.py` not marked isolation | Add `tests/isolation/test_api_isolation.py` iterating every route in `openapi.json` with a foreign org id; mark `test_org_export.py`/hardening tests `isolation`; add object-store key isolation test in `packages/py/platform-common/tests/test_storage.py` |
| ONP-D-03 | High | CI does not build or test any on-prem topology (Postgres queue backend + S3-compatible store such as MinIO + OIDC against a corporate IdP-like mock + no AWS emulator) | `pr.yml` jobs `stack-smoke` (moto), `allinone` (Supabase URLs); `config.py:16,51` `queue_backend` default `sqs` | New compose profile `deploy/compose/compose.onprem.yaml` (MinIO, queue_backend=postgres, no moto, no otel-lgtm) and a `pr.yml` job running `just smoke` on it |
| ONP-D-04 | Medium | Log format is mixed: uvicorn/stdlib lines are plain text next to JSON lines; redaction is key-name based and tracebacks are not scrubbed | `logging.py:98,101`; `shutdown.py:132` | In `bomagent_common/logging.py` use structlog `ProcessorFormatter` for the stdlib root logger and uvicorn loggers; add a value-pattern scrub (URLs with credentials, bearer tokens) to `redact`; test in `packages/py/platform-common/tests` |
| ONP-D-05 | Medium | Release engineering for customers absent: no SBOM, no image signing, versions hard-coded `0.1.0`, no changelog-to-image link | `services/*/src/*/__init__.py`, `.github/workflows/main.yml`, `supply-chain.yml` | Add SBOM (syft) + cosign sign + `docker save` bundle steps to `main.yml`; derive `__version__` from the git tag in `services/*/pyproject.toml` |
| ONP-D-06 | Low | Test doubles and thesis tooling ship in product packages (fake LLM server/responder, `experiment.py` 1375 lines, `thesis_assets.py`); `Any` count 335; 19 type-ignores; 10 files over 500 lines | D6 table | Split `packages/py/cli/src/bomagent_cli/experiment.py`; exclude `fake_*` from the on-prem image build in `deploy/docker/python-service.Dockerfile`; chip away `Any` in `bomagent_common/messaging.py`, `kb/store.py` |
| ONP-D-07 | Low | No README in `deploy/compose` and `deploy/docker` (CLAUDE.md requires module READMEs); no frontend coverage gate; no upgrade-with-data migration test | D2, D6 | Add `deploy/compose/README.md`, `deploy/docker/README.md`; add a data-bearing migration test in `packages/py/db-migrations/tests/` |

### ONP-E (operations)

| ID | Sev | Finding | Evidence | Recommendation |
|---|---|---|---|---|
| ONP-E-01 | High | No support bundle or diagnostics command; customer IT and vendor support would have to ask for ad-hoc screenshots/logs, risking customer design data leaving the site | `packages/py/cli/src/bomagent_cli/ops.py` (env + 3 SQL only) | Add `bomagent-ops bundle` (zip: versions/digests, alembic head vs DB, redacted env, `/readyz` of each service, queue depth, last 500 redacted log lines, pg extension versions, disk) with a test asserting no tenant rows or file bytes; extend `ops.py` `redact()` to cover URLs with credentials |
| ONP-E-02 | High | No Prometheus `/metrics` endpoint and no alert rules/dashboards for non-AWS; metrics exist only as OTLP push | `telemetry.py:64-100`; `operations-stacks.ts:32` (CloudWatch only) | Add `opentelemetry-exporter-prometheus` reader and `/metrics` (bound to an internal port) in `bomagent_common/telemetry.py`; ship `deploy/observability/{alerts.rules.yml,grafana-dashboards/*.json}` mirroring the CloudWatch alarms |
| ONP-E-03 | High | Runbooks are Fly/Supabase/AWS-specific and written for a vendor-operator; no customer-IT install, upgrade, TLS rotation, secret rotation, scaling/sizing, air-gap import docs | E4 table; `deploy/compose/compose.yaml:1-3` "Nothing here is for production"; capacity docs state no measured numbers | Create `docs/platform/runbooks/onprem/{install,upgrade,backup-restore,tls-and-secret-rotation,diagnostics,sizing,airgap}.md`; mark `supabase-*`, `social-login`, `single-account-dev`, `llm-gateway-pilot`, `key-rotation` as SaaS-only in `docs/platform/runbooks/README.md`; add a production compose/Helm chart under `deploy/onprem/` |
| ONP-E-04 | High | Backup/restore: no scheduled backup tooling, object storage not covered by the drill, no evidence a drill ever ran, RPO/RTO unaccepted, and restore trips the audit-anchor tamper check (epoch mechanism missing) | `backup-restore-dr.md:8-9`; `DECISIONS_LOG.md:99,101`; `tools/restore_drill.py` | Add `tools/backup.sh` (pg_dump + files bucket sync + checksum manifest), extend `tools/restore_drill.py` to verify file checksums, implement anchor epoch/retire in `bomagent_common/audit_anchor.py`, record first measured drill in `docs/STATUS.md`, add an on-prem RPO/RTO row |
| ONP-E-05 | Medium | `/readyz` reflects only the database (api, workers) or only worker liveness (all-in-one); S3/queue/LLM gateway/migration-version not checked; unauthenticated `readyz_info` | `services/api/src/bomagent_api/app.py:322-333`; `all-in-one/app.py:264,277` | Add object-store head-bucket, queue, gateway reachability (non-fatal flagged) and "schema at expected alembic head" checks in each `app.py`; add worker HEALTHCHECK on `/readyz` in `deploy/docker/python-service.Dockerfile`; restrict `readyz_info` |
| ONP-E-06 | Medium | Log shipping, retention and rotation undocumented; compose sets no logging driver limits | `compose.yaml`; D5 | Document JSON schema and shipping recipes in `docs/platform/runbooks/onprem/diagnostics.md`; add `logging: {driver: json-file, options: {max-size, max-file}}` to the production compose |
| ONP-E-07 | Medium | Maintenance loop (idempotency/rate-window expiry, run reaper, anchors) runs in every API replica without a visible leader lock; a dedicated scheduled job is not provided | `services/api/src/bomagent_api/maintenance.py:311-346` | Use a Postgres advisory lock in `maintenance.py` or split to a one-shot `bomagent_api.maintenance` CLI the customer runs from cron/Kubernetes CronJob; test in `services/api/tests/test_maintenance.py` |
| ONP-E-08 | Medium | Image build needs network (RDS CA bundle download, AWS-specific), build contexts require the full repo; no prebuilt image distribution scheme for air-gapped sites | `deploy/docker/python-service.Dockerfile:17-31` | Make the RDS stage optional (`--build-arg WITH_RDS_CA=0`) and default off; publish images to a registry/offline tarball via `main.yml` |
| ONP-E-09 | Low | Capacity figures are placeholders ("no number is measured") so IT cannot size hardware | `docs/platform/runbooks/capacity-k6.md:1-6`; `capacity.md:1-5` | Run `tests/load/bomagent.js` on reference hardware and publish measured sizing in `capacity.md` |
