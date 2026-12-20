# On-prem tasks

Every finding ONP-01 ... ONP-30 of `02_AUDIT_EN.md` maps to at least one task. Cost: S (< 2 h), M (half a day),
L (1-3 days), XL (> 3 days). "Tonight" = in the night-run plan `docs/plans/2026-12-09-onprem-night-run.md`
(column "Plan task"). Status of tonight's tasks is tracked in `PROGRESS.md`. Acceptance criteria are testable:
each names a test, a command or a reviewable artefact.

## Tonight

| ID | Plan task | Title | Area | Findings | Sev | Cost | Depends on | Needs owner? | Acceptance criteria |
|---|---|---|---|---|---|---|---|---|---|
| T-21 | 1 | Thesis pin test of the frozen experiment inputs | Thesis | ONP-25 | Medium | S | - | no | `packages/py/cli/tests/test_experiment_frozen.py` green; changing one fixture byte makes it red (shown in the report) |
| T-01 | 2 | Secrets from `*_FILE`; refuse well-known default secrets outside local/test | Secrets | ONP-06, ONP-02 | High | M | - | no | `test_secret_files.py` green: file read, both-set refused, message without the secret, known default refused in dev/prod, allowed in local/test; all service suites green |
| T-02 | 3 | Image is `prod` by default; startup `security_posture` line | Config | ONP-02 | Critical | S | - | no | Dockerfile sets `BOMAGENT_ENVIRONMENT=prod`; `test_posture.py` green incl. "no secret in the posture"; `/readyz` shows it; CI all-in-one job still sets `dev` explicitly |
| T-04a | 4 | `local-only` egress policy checks in `eu_guard` | LLM | ONP-03 | Critical | M | T-21 | no | `test_egress_policy.py` green (private/public classification, enabled cloud model flagged); existing eu checks unchanged; pin test green |
| T-09 | 5 | Filesystem object store (`BOMAGENT_OBJECT_STORE_DIR`) | Storage | ONP-04 | High | M | T-01 | no | `test_fs_storage.py` green incl. traversal, symlink escape, tenant prefix, 0600, atomic write; factory keeps S3 by default; mypy over all packages clean |
| T-03 | 6 | All-in-one `/config.json` `oidc` mode, CSP extra origins, security headers | Identity | ONP-01, ONP-05 | Critical | M | T-02 | no | `test_oidc_config.py` green; supabase/local config unchanged; headers present on SPA and API responses |
| T-31a | 7 | SPA: any OIDC provider via discovery + PKCE (Cognito still works) | Identity | ONP-01 | Critical | M | T-03 | no | `oidc.test.ts` green (discovery, S256 + state + nonce, state mismatch, end_session fallback, legacy Cognito URLs); typecheck + biome clean |
| T-04b | 8 | Wire `BOMAGENT_EGRESS_POLICY=local-only` into api/all-in-one | LLM | ONP-03 | Critical | M | T-04a, T-03 | no | `test_egress_policy_api.py`, `test_egress_policy_allinone.py` green; default `eu` unchanged; pin test green |
| T-05 | 9 | Audit IP mode `full`/`truncated`/`off` | GDPR | ONP-09 | High | S | T-09 | no | `test_audit_ip_mode.py` green incl. chain verification with truncated IPs |
| T-10 | 10 | `deploy/onprem/` compose bundle with hardened defaults | Packaging | ONP-04, ONP-08 | High | L | T-01, T-04b, T-09 | no | `tests/deploy/test_onprem_compose.py` green (no default secrets, `*_FILE` only, hardening per service, only proxy publishes ports, explicit tags); `docker compose config` NOT run (no disk) - stated |
| T-11 | 11 | `bomagent-ops bundle` and `airgap-check` | Ops | ONP-11, ONP-18 | High | M | T-04a | no | `test_ops_bundle.py` green incl. redaction and "no tenant data" (DB-backed) and strict exit code |
| T-06 | 12 | API switches: org creation, API key max days, upload MB | Tenancy/Auth | ONP-22, ONP-23 | Medium | M | T-04b | no | `test_onprem_switches.py` green; defaults keep today's behaviour; isolation suite green |
| T-18 | 13 | HTTP-level cross-tenant suite over all tenant-scoped routes | Testing | ONP-16 | High | M | - | no | `uv run pytest -m isolation` green with the new file; route list built from `app.routes` |
| T-13 | 14 | Advisory leader lock for the maintenance loop | Ops | ONP-19 | Medium | S | - | no | two-replica test green (second skips while first holds the lock) |
| T-15 | 15 | `BOMAGENT_CA_BUNDLE` for internal PKI | PKI | ONP-13 | High | S | T-03 | no | `test_ca_bundle.py` green (sets trust vars, keeps explicit ones, missing file fails) |
| T-17 | 16 | OpenAPI freshness test | Contract | ONP-21 | Medium | S | - | no | `test_openapi_fresh.py` green; red when the file is stale |
| T-19 | 17 | Hermetic tool tests; gitleaks allowlist for 2 false positives | Tests | ONP-29, ONP-30 | Low | S | - | no | `uv run pytest tests/tools` green on this Mac; `gitleaks git --redact` reports no leaks |
| T-25 | 18 | Export `columns=`; "About" sheet with AI-assistance note in XLSX | Product | ONP-15 (FEAT-01, FEAT-14) | High | M | T-17 | no | default export byte-identical; selection/order; unknown column 422; XLSX "About" sheet |
| T-26 | 19 | `GET /v1/runs/{id}/evidence` evidence export | Product, compliance | ONP-15 (FEAT-13) | High | M | T-25 | no | provenance for every line, input manifest, snapshot, other tenant 404, audit event |
| T-27 | 20 | J/K keyboard navigation in BOM review | UX | ONP-26 (FEAT-02) | Medium | S | - | no | vitest green for j/k/Enter/Escape and "ignored while typing" |
| T-28 | 21 | German UI draft with locale key parity test | i18n | ONP-27 | Medium | M | T-31a, T-27 | partly (native review) | parity test green; `de` selectable; README states "machine draft" |
| T-22 | 22 | `SECURITY.md` vulnerability handling for on-prem (CRA) | CRA | ONP-10 | High | S | - | partly (contact, support period) | file reviewed against CRA Annex I part II items; owner placeholders marked `(needs owner)` |
| T-23 | 23 | On-prem runbooks for customer IT | Ops | ONP-11, ONP-12 | High | M | T-01, T-09, T-04b, T-10, T-11, T-15 | no | 8 runbooks each with a "Verified by" line naming a test/command or "not yet verified" |
| T-24 | 24 | ADR index, runbook scope, deploy READMEs, STATUS | Docs | ONP-30 | Low | S | all | no | links resolve; drift in `docs/platform/` logged in `DECISIONS_LOG.md`, not edited |

## Next sessions (not tonight)

| ID | Title | Area | Findings | Sev | Cost | Depends on | Needs owner? | Acceptance criteria |
|---|---|---|---|---|---|---|---|---|
| T-32 | BFF session: HttpOnly cookie, refresh token server-side; drop `style-src 'unsafe-inline'` | Session | ONP-05 | High | L | T-03, T-31a | no | no token in Web Storage (Playwright check); CSP without `unsafe-inline`; CSRF test |
| T-07 | Parser in its own container with seccomp profile and no network; netns test fails instead of skipping in CI | Parser | ONP-07 | High | L | T-10 | no | CI job proves no egress from the parser; seccomp profile in `deploy/onprem` |
| T-08 | clamd by default in the on-prem bundle; offline signature import (`freshclam` mirror / `cvd` files) | Malware | ONP-08 | High | M | T-10 | no | ingest refuses to start in prod with the EICAR stub; runbook for offline signatures |
| T-12 | Org deletion, user erasure (pseudonymise audit), retention jobs; complete org export (files, KB, members) | GDPR | ONP-09 | High | XL | T-05 | partly (retention defaults) | DB-backed tests: deletion leaves no rows of the tenant; export contains files and members |
| T-14 | Audit export to SIEM (JSON lines / syslog / OTLP logs) with offsets | Audit | ONP-14 | High | M | - | no | `bomagent-ops audit-export --since` test; syslog format test |
| T-16 | Backup/restore tool: DB + objects + anchors with an anchor epoch; restore drill in CI | Backup | ONP-12 | High | L | T-09 | partly (RPO/RTO) | drill green in CI; restored install passes the anchor check |
| T-20 | (merged into T-19) gitleaks allowlist | Docs | ONP-30 | Low | S | - | no | see T-19 |
| T-29 | (merged into T-25) AI disclosure in exports | Compliance | ONP-15 | Medium | S | - | no | see T-25 |
| T-30 | Helm chart (single replica first) + kube-linter in CI | Packaging | ONP-04 | Medium | L | T-10 | no | `helm template` + kube-linter green in CI |
| T-33 | Prometheus `/metrics` (queue depth, run durations, LLM latency) + example alert rules | Ops | ONP-11 | High | M | - | no | metrics test; rules lint with `promtool` |
| T-34 | Multi-arch (amd64) images, digest pinning, SBOM (CycloneDX) per image, signing (cosign), offline bundle | Supply chain | ONP-04, ONP-10 | High | L | T-10 | **yes** (signing keys, registry) | release workflow produces signed amd64+arm64 images, SBOM, bundle with checksums |
| T-35 | LICENSE + third-party notices; licence gate covers images | Licensing | ONP-10 | High | M | - | **yes** (licence choice) | `LICENSE` present; notices generated in CI; gate fails on AGPL images |
| T-36 | Client-IP header generalised (`X-Forwarded-For` with trusted proxy CIDRs) | Edge | ONP-17 | Medium | S | - | no | tests: spoofed header from untrusted peer ignored |
| T-37 | Deep `/readyz` (object store, queue, LLM endpoint, clamd) and `bomagent-ops check` install validator | Ops | ONP-18 | Medium | M | T-11 | no | check command fails on a broken setting in tests |
| T-38 | Queue: LISTEN/NOTIFY wake-up; capacity test with N designers | Performance | ONP-20 | Medium | M | - | no | latency and load numbers recorded in a perf report |
| T-39 | Wire `clean_free_text` into agent inputs; injection success metric | Injection | ONP-24 | Medium | M | T-21 | **yes** (changes experiment inputs: new experiment version) | pin test updated in a dedicated commit with owner approval; injection eval set |
| T-40 | Parse report visible in UI; review queue for low-confidence lines; hide thesis variants from designers | UX | ONP-26 | Medium | M | - | no | Playwright flows; UX checklist |
| T-41 | French UI; native review of German | i18n | ONP-27 | Medium | M | T-28 | **yes** (translators) | parity test; reviewer sign-off |
| T-42 | Structured JSON logs everywhere, traceback scrubbing, rotation guidance | Logging | ONP-28 | Medium | M | - | no | log format test; no secret in tracebacks test |
| T-43 | On-prem topology CI job (compose bundle up, smoke, isolation over HTTP) | Testing | ONP-16 | High | M | T-10, T-18 | no | GitHub Actions job green |
| T-44 | Native Altium / OrCAD / Allegro import (or ODB++ / IPC-2581) | Product | ONP-15 | High | XL | - | partly (format priority, licences) | parser tests on sample designs |
| T-45 | Company part numbers, alternates, lifecycle, approval workflow | Product | ONP-15 | High | XL | - | **yes** (product scope) | e2e: designer proposes, quality approves |
| T-46 | Break-glass local admin for IdP outages | Auth | ONP-23 | Medium | M | T-31a | partly (policy) | test: break-glass login audited and time-limited |
| T-47 | Local model sizing on real GPUs (throughput, quality vs cloud on the eval set) | LLM | ONP-03 | High | L | T-04b | **yes** (GPU hardware) | measured table in `docs/platform/runbooks/onprem/sizing.md` |
| T-48 | Legal review: AI Act role, MDR/ISO 13485 tool validation pack, DPA template | Compliance | ONP-09, ONP-10 | High | L | - | **yes** (lawyer) | signed-off documents |
| T-49 | Accept ADR-0022..0025 (or amend) and update `docs/platform/` accordingly | Spec | all | - | S | - | **yes** | ADR status Accepted; `docs(spec)` commits |
