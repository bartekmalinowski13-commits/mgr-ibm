# On-prem audit: BOM Agent as an on-premise product for European manufacturers

**Type:** independent audit (solution architecture, security, compliance, operations, product, thesis validity)
**Revision:** `origin/main` at `7bc1b12` (2026-12-08); branch `audit/onprem-2026-12-09`
**Auditor:** Claude (Opus 5.5) as solution architect and security auditor; evidence collection delegated to six
read-only subagents (Sonnet), every Critical/High claim spot-checked by the auditor in the code (section 10).
**Lens:** "Will the IT department of a mid-size manufacturer in Germany, Poland or France install this, pass their
security review, and will designers use it every day?" Assumptions: `01_QUESTIONS_AND_ASSUMPTIONS.md` (Q1-Q20).
**Evidence files:** `evidence/A_architecture_cloud_deps.md`, `evidence/B_security.md`,
`evidence/C1_prev_audit_sec_arch_data.md`, `evidence/C2_prev_audit_ops_qa_ux_doc_th.md`, `evidence/D_quality_ops.md`,
`evidence/E_product_ux_compliance.md`. This report cites their finding IDs (ONP-A-xx ... ONP-F-xx) and adds the
consolidated IDs ONP-01 ... ONP-30 used by the task list.

Severity: **Critical** = blocks an on-prem install or its security review outright, or an exploitable
cross-tenant/data-loss issue; **High** = must be fixed before the first on-prem customer; **Medium** = before GA;
**Low** = hygiene. Evidence states: MISSING / PRESENT-UNTESTED / VERIFIED (code + named test).

---

## 0. Executive summary

The **data plane is already close to on-prem**: the all-in-one image runs the API, the three workers and the SPA on
PostgreSQL alone (queue backend with `SKIP LOCKED`), files go through an S3-compatible interface, mail is plain SMTP,
OTLP export is off by default, there is no phone-home, analytics or Sentry, fonts are self-hosted, and the security
core (forced RLS with a catalogue guard, hash-chained audit with anchors, asymmetric-only JWT, defusedxml, resource-
limited parse child, fail-closed ClamAV client, licence gate) is strong and tested. Engineering quality is high:
the baseline is green on Linux-equivalent checks, 1,290 Python tests pass against PostgreSQL, the 50-test isolation
suite is green, coverage is 93 %.

What blocks the first on-prem customer is the **install layer**, not cloud SDKs: (1) a customer's identity provider
cannot be connected, (2) the defaults are a demo, not a product, (3) an air-gapped site cannot use its own model,
(4) there is nothing to install: no production compose/Helm, no signed x86 images, no licence file, no runbooks for
the customer's IT. Product-wise the tool is a strong *BOM generator and checker* with per-field provenance, but not
yet a *BOM management* tool purchasing and quality can release (no company part numbers, lifecycle, approval,
evidence in exports, Altium/OrCAD native import).

**On-prem readiness today: 3/10. Achievable in 6-8 weeks of focused work to 7/10** (section 9).

### Top-15 findings

| # | ID | Severity | Area | Finding | Evidence |
|---|---|---|---|---|---|
| 1 | ONP-01 | Critical | Identity | A customer IdP (Entra ID, AD FS, Keycloak) cannot be connected: the SPA knows only Supabase GoTrue and Cognito's `/oauth2/*` URLs; `/config.json` emits only `local` or `supabase`; CSP `connect-src` allows only the Supabase origin; federation only through Cognito | `apps/web/src/lib/oidc.ts:88,186,210`; `services/all-in-one/src/bomagent_allinone/app.py:160-170,383-405`; `services/api/src/bomagent_api/app.py:363-373` |
| 2 | ONP-02 | Critical | Secure defaults | `BOMAGENT_ENVIRONMENT` defaults to `local`: in-memory object store and queue (files vanish on restart), fake LLM and hashing embeddings allowed, OIDC not required, HTTPS checks and per-IP limits off; compose ships well-known passwords (`local-app`, `sk-local-only`, zero Langfuse key) and nothing refuses to start with them | `packages/py/platform-common/src/bomagent_common/config.py:26`; `services/api/src/bomagent_api/app.py:182-197,313-318,341-345`; `deploy/compose/compose.yaml:17,22,32-35` |
| 3 | ONP-03 | Critical (air-gapped) | LLM | No supported path for a customer-hosted LLM or embedder outside `local`: four guards (`allow_local_models`, gateway renderer skips local models, `eu_guard` accepts only cloud EU hosts, `https://` required for the gateway); `check_environment` is never called (ARCH-08 open) | `services/api/src/bomagent_api/app.py:362`; `packages/py/llm/src/bomagent_llm/gateway_config.py:49,65`; `eu_guard.py:97,104-120,147`; `services/all-in-one/.../app.py:147-149` |
| 4 | ONP-04 | High | Packaging, supply chain | Nothing to install: compose is dev-only ("Nothing here is for production"), no Helm chart, images built `linux/arm64` only, base images pinned by tag, no signing, no offline bundle | `deploy/compose/compose.yaml:1-3`; `.github/workflows/main.yml:55`; `deploy/docker/*.Dockerfile` |
| 5 | ONP-05 | High | Session security | Access **and refresh** tokens in `sessionStorage`; CSP `style-src 'unsafe-inline'`; no Permissions-Policy/COOP/CORP; SEC-02 still open | `apps/web/src/lib/session.tsx:26,66,75`; `services/all-in-one/.../app.py:164` |
| 6 | ONP-06 | High | Secrets | Secrets only through environment variables (visible in `docker inspect`, process env); no `*_FILE`/Docker secrets; on-prem rotation undocumented | `config.py:17-30`; ONP-A-09, ONP-B-06 |
| 7 | ONP-07 | High | Parser isolation | Network isolation of the parse child (`unshare(CLONE_NEWNET)`) silently does not apply in a stock unprivileged container; its test skips instead of failing; no seccomp; in the all-in-one image the parser shares the container with API and DB credentials | `packages/py/cad-parsers/src/bomagent_cad/_sandbox_child.py:35-46`; `packages/py/cad-parsers/tests/test_sandbox.py:182-185` |
| 8 | ONP-08 | High | Malware | Default scanner is the EICAR stub ("not a real scanner"); no clamd in any distribution; no offline signature path | `services/ingest-worker/src/bomagent_ingest/scanner.py:6-9`; `grep -rn clam deploy` empty |
| 9 | ONP-09 | High | GDPR | No organisation deletion, user erasure or retention enforcement, although `SECURITY.md` promises them; audit keeps `source_ip` forever; org export omits design files, KB bodies and members | `docs/platform/SECURITY.md:12`; `services/kb-indexer/src/bomagent_kb_indexer/export.py:11-12`; ONP-C-01..04 |
| 10 | ONP-10 | High | CRA, licensing | No `LICENSE`, no third-party notices; `SECURITY.md` has no CRA elements (contact outside GitHub, support period, fix SLA, 24 h reporting, SBOM); licence gate ignores images (AGPL `grafana/otel-lgtm` in compose) | ONP-B-16, ONP-B-20, DOC-03 |
| 11 | ONP-11 | High | Operations | No runbooks for customer IT (install, upgrade, TLS/secret rotation, air-gap import, sizing); no support bundle; no Prometheus `/metrics`; alert rules only in CloudWatch CDK | ONP-E-01..03; `packages/py/cli/src/bomagent_cli/ops.py` |
| 12 | ONP-12 | High | Backup | Backup is manual `pg_dump`; the restore drill ignores object storage, never ran, and a restore trips the audit-anchor tamper check; RPO/RTO unaccepted | ONP-E-04; `tools/restore_drill.py`; `docs/platform/runbooks/backup-restore-dr.md:8-9` |
| 13 | ONP-13 | High | Internal PKI | Every non-local endpoint must be `https://` and there is no CA-bundle setting except for Postgres: internal services behind a private CA fail, pushing admins to `environment=local` | `services/api/src/bomagent_api/app.py:70-74,140-149`; ONP-A-03 |
| 14 | ONP-14 | High | Audit | No export of audit events to the customer's SIEM (syslog/JSON lines/OTLP logs); anchors off unless configured | ONP-B-14; `services/api/src/bomagent_api/app.py:200-213` |
| 15 | ONP-15 | High | Product | Native Altium/OrCAD/Allegro/DWG rejected; no company part numbers, alternates, lifecycle, approval; exports carry no model/prompt/rule versions | `packages/py/cad-parsers/src/bomagent_cad/registry.py:25-47`; `packages/py/bom-core/src/bomagent_bom/export.py:15-27` |

The full list (ONP-16 ... ONP-30) is in section 3; every finding is a row in `03_TASKS.md`.

### Scores (0-10)

| Area | Score | Previous audit (SaaS lens, 2026-11-16) | Why |
|---|---|---|---|
| A. Architecture for on-prem | 5 | Architecture 7 | data plane host-agnostic (PostgreSQL queue, S3 API, SMTP, OTLP off); identity, model serving and packaging are SaaS-shaped |
| B. Security | 6 | Security 7 | core controls excellent and tested; the install layer (defaults, secrets, session, parser jail, supply chain) is weak, and on-prem moves the weight there |
| C. Data and compliance | 4 | Compliance & privacy 5 | provenance and org export exist; no deletion/retention, export incomplete, CRA/AI Act documentation missing |
| D. Engineering quality | 8 | Maintainability 8, testing 8 | strict typing, layered contracts, behaviour tests, isolation suite, migration round trip; isolation stops at the DB, no on-prem topology in CI |
| E. Operations (customer IT) | 3 | Observability 4, reliability 6 | health endpoints, OTLP, restore script exist; no runbooks, bundle, metrics endpoint or backup tooling for a customer |
| F. Product and UX for designers | 6 | Usability 6, functionality 7 | end-to-end flow, provenance per field, version history and diff; missing the commercial BOM layer, native EDA, DE/FR |
| G. Thesis | 7 | Thesis 8, research validity 5 | experiment runs from the CLI independent of deployment; no pin test of the frozen configuration; dataset still small |
| **On-prem readiness overall** | **3** | Production readiness (SaaS) 5 | every blocker is solvable in weeks; none is architectural |

---

## 1. Verification of the previous audit (`docs/audit/FABLE_AUDIT_EN.md`)

All 63 IDs were re-checked in the current code; full tables with evidence per ID are in `evidence/C1_...md` and
`evidence/C2_...md`. Counts:

| Section | Fixed + evidence | Partial | Open | Not relevant on-prem | Worse |
|---|---|---|---|---|---|
| SEC (17, SEC-21 = SEC-15) | 4 (SEC-03, 11, 15, 16) | 11 | 1 (SEC-02) | 1 (SEC-08, but an on-prem equivalent is needed) | 0 |
| ARCH (10) | 3 (ARCH-06, 07, 09) | 4 | 3 (ARCH-03, 08, 10) | 0 | 0 |
| DATA (2) | 1 (DATA-02, docs) | 1 | 0 | 0 | 0 |
| OPS (9) | 0 | 8 | 1 (OPS-01) | 0 | 0 |
| QA (4 + QA-01 info) | 2 (QA-02, 05: code only, nothing recorded/run) | 2 | 0 | 0 | 0 |
| UX (8) | 5 (UX-01, 04, 05, 06, 08) | 3 | 0 | 0 | 0 |
| DOC (4) | 0 | 3 | 1 (DOC-03) | 0 | 0 |
| TH (9) | 2 (TH-08, 09) | 5 | 2 (TH-03, 07) | 0 | 0 |
| **Total (63)** | **17** | **37** | **8** | **1** | **0** |

What it means for on-prem:
- **No regression.** Nothing got worse.
- "Merged" in `docs/audit/PROGRESS.md` usually means the code part only; 21 discrepancies are listed in the evidence
  files. The most consequential: SEC-01 network isolation is best-effort and skipped in containers; SEC-09 ships the
  EICAR stub; SEC-12 `clean_free_text` is never called by production code; ARCH-02 process groups and the parser
  split exist only as a `BOMAGENT_ROLE` switch; PR #28/#37 content (dashboards, alerts, gateway guard) is not in `main`.
- **The fixes that landed are SaaS-shaped and default to off** (client-IP trust, anchors, MFA step-up), so a vanilla
  on-prem install gets the weakest posture of each. ONP-02 addresses this with one install profile.
- Items that change meaning on-prem: SEC-03 (per-IP limits) depends on the customer's reverse proxy header; SEC-06
  (MFA) moves to the customer IdP; SEC-14 (GDPR) becomes "erasure, retention, DSAR export of employees"; ARCH-03
  (O(tenants)) disappears with one tenant; ARCH-05 (resume) matters more with slow local models; DATA-02 (fixed
  `vector(1024)`) constrains the choice of local embedding model.

---

## 2. Area audit

For each area: what exists, what was verified and how, what is missing, what to improve and add.

### A. Architecture for on-prem

**Exists and verified.** PostgreSQL queue backend with `FOR UPDATE SKIP LOCKED` claim and dead-lettering
(`packages/py/platform-common/src/bomagent_common/messaging.py`); S3-compatible object store with path-style option
(`config.py`, `s3_endpoint_url`, `s3_force_path_style`); SMTP mailer; OTLP export off unless configured
(`telemetry.py:64,96`); the all-in-one image composes API + workers + SPA with `BOMAGENT_ROLE=all|web|worker`
(`services/all-in-one/tests/test_allinone.py::test_role_decides_what_a_process_runs`); migrations as an explicit
`migrate`/`bootstrap` command; local Ollama models in the catalogue (`models.yaml:47-125`, all disabled).

**Cloud and SaaS dependency inventory and on-prem replacement** (full table: `evidence/A_...md` A1):

| Dependency | Where | On-prem replacement | Effort |
|---|---|---|---|
| AWS S3 / Supabase Storage | `bomagent_common/storage.py`, `config.py` | customer S3-compatible store (Ceph RGW, StorageGRID, SeaweedFS) or a **filesystem object store** for single-host installs (new) | S (fs store) |
| AWS SQS | `messaging.py` | PostgreSQL queue backend (exists) | none |
| Cognito / Supabase Auth | `services/api/.../sso.py`, `apps/web/src/lib/oidc.ts`, `supabase.ts` | customer OIDC IdP, optional bundled Keycloak (ADR-0023) | M-L |
| AWS Secrets Manager | `config.py` docstring | `*_FILE` secrets (Docker/Kubernetes secrets), generated at install (ADR-0025) | S |
| S3 Object Lock (audit anchors) | `audit_anchor.py` (`S3AnchorSink`, `FileAnchorSink`) | file sink on a WORM/separate mount, or customer S3 with object lock; plus SIEM forwarding | S |
| CloudFront/WAF, Fly edge | `ip_limits.py`, `FLY_APP_NAME` default header | customer reverse proxy; one trusted client-IP header, required in production | S |
| Bedrock / Azure OpenAI / Mistral | `catalog/models.yaml`, `eu_guard.py`, `gateway_config.py` | vLLM/Ollama in the customer network, `local-only` egress mode (ADR-0024) | M |
| Grafana Cloud / CloudWatch alarms | `infra/cdk/lib/operations-stacks.ts` | customer Prometheus/Grafana/Loki/OTel collector; `/metrics`, alert rules as files | M |
| GuardDuty Malware Protection | `infra/cdk` | clamd (or customer ICAP) with an offline signature mirror | M |
| LiteLLM cost-map fetch from GitHub | `deploy/compose/compose.yaml:102-113` (flag missing; set in the gateway Dockerfile) | `LITELLM_LOCAL_MODEL_COST_MAP=True` everywhere | S |
| RDS CA bundle download at build | `deploy/docker/python-service.Dockerfile:17-31` | optional build arg, default off on-prem | S |
| Problem-type URIs on `bomagent.eu` | `bomagent_common/problems.py:18` | fine as identifiers; do not require resolution | none |

No web CDN, no remote fonts, no analytics, no telemetry on by default (verified by grep; `evidence/A_...md` A2).
Unverified: whether tiktoken inside the upstream LiteLLM image downloads encodings (needs an air-gapped smoke test).

**`services/all-in-one` as the distribution base: yes.** It is the right unit (one image, roles, migrations as a
command, SPA served with a CSP). Gaps: no `web`/`worker` service pair in any compose; no secrets-from-files; no
`check` command validating the install; images arm64-only; tag-pinned bases (ONP-04). Upgrades: expand/contract
policy and a tested downgrade round trip exist (`packages/py/db-migrations/README.md:74-96`,
`test_revisions_roundtrip.py`), so the honest on-prem story is **maintenance window + pre-upgrade backup + migrate +
restart web then worker; rollback = restore** (ADR-0025). Zero-downtime is achievable later with two web replicas
because migrations are expand/contract.

**Sizing (numbers in code, nothing measured):** one ingest, one run and one KB consumer per process
(`max_messages=1`), run fan-out `RunConfig.concurrency` 8 (max 64), parse sandbox 1 GiB address space, 60 s CPU, 90 s
wall clock per file, uploads 64 MiB per file / 256 MiB per project, LLM call timeout up to 900 s, idle queue polling
1 s per queue per process (3 write transactions per second per worker process, no LISTEN/NOTIFY, ONP-A-06).
GPU: no documented requirement; catalogue notes imply ~16-18 GB for 20-24B models and runs fan out 8 parallel calls,
so a 48 GB GPU is the realistic recommendation (Q2). Capacity runbooks say explicitly "no figure here is measured".

**Doc drift:** `AS_BUILT.md` says no mail sender exists (SMTP is implemented), has no PostgreSQL-queue row and no
on-prem column; `FORMATS.md` still lists PyMuPDF (rejected for AGPL); ADR-0018 knows only two tiers; the
`deploy/supabase/README.md` documents the old email-verified claim default. (`evidence/A_...md` A5, `C1` row SEC-07.)

### B. Security (ASVS L2 checklist and STRIDE for the install)

Full ASVS chapter table and STRIDE table: `evidence/B_security.md` B1/B2. Summary by ASVS chapter:

| ASVS chapter | State | Note |
|---|---|---|
| V1 Architecture | partial | threat model exists for SaaS (`SECURITY.md`); none for the install site |
| V2 Authentication | **gap** | delegated to IdP by design, but only Supabase/Cognito work (ONP-01); no break-glass; API keys without lifetime cap (SEC-05 residual) |
| V3 Session management | **gap** | refresh token in `sessionStorage` (ONP-05); logout is client-side only |
| V4 Access control | verified | roles read from DB per request, forced RLS, isolation suite (50 tests green in baseline) |
| V5 Validation, sanitisation | verified/partial | defusedxml, bounded zip, schema-validated LLM output; `clean_free_text` not wired (SEC-12) |
| V6 Cryptography | partial | DB TLS (`sslmode=require/verify-full`); no CA bundle for other internal services (ONP-13); at-rest delegated to storage |
| V7 Errors and logging | partial | problem+json, redaction by key name; mixed plain/JSON log lines (ONP-D-04); no SIEM export (ONP-14) |
| V8 Data protection | partial | tenant prefixes, export; no retention/erasure (ONP-09) |
| V9 Communications | partial | HSTS set; internal HTTP in compose; https-only rule without private-CA support |
| V10 Malicious code | partial | licence gate, Trivy report-only, no signing (ONP-04) |
| V12 Files and resources | partial | streaming uploads, size limits, sandbox; EICAR-only scanner (ONP-08), parser jail best effort (ONP-07) |
| V13 API | verified | OpenAPI contract, Schemathesis, idempotency keys, cursor pagination; contract file freshness not gated (ONP-D-01) |
| V14 Configuration | **gap** | insecure default environment, default secrets, no hardening on most compose services (ONP-02) |

STRIDE at the customer site (highlights): **Spoofing** - unusable customer IdP pushes admins to `auth_mode=local`
(mock IdP) = total spoofing risk; **Tampering** - audit chain is tamper-evident but anchors default off and a host
admin can rewrite a local anchor dir; **Repudiation** - audit IP = proxy address unless the client-IP header is set;
**Information disclosure** - secrets in env, tokens in JS storage, parser child shares network with DB in the
all-in-one image; **Denial of service** - per-IP limits off by default, parse limits Linux-only (RLIMIT_AS not
enforced on macOS, see baseline); **Elevation** - platform role still `UPDATE`s any tenant row (`USING (true)`,
SEC-15 residual), acceptable single-tenant.

Supply chain and licences (`evidence/B_security.md` B3): runtime Python/JS dependencies are permissive (pypdf BSD,
ezdxf MIT; PyMuPDF rejected; `psycopg` LGPL-3.0 needs a notice); **no project `LICENSE`**; `grafana/otel-lgtm`
(AGPL) and Langfuse/LiteLLM `ee/` directories must stay out of the bundle; the Claude Agent SDK (variant A runtime,
commercial terms, needs Anthropic API) must be excluded from the on-prem image; Llama-licensed weights must not be
bundled. SBOM + provenance exist only on pushed images (BuildKit); no cosign; Trivy/Bandit report-only.

Hardening: `ingest-worker` in dev compose has `read_only`, `cap_drop: ALL`, `mem_limit`, an internal network; no
other service has; images run as non-root (uid 10001 in the all-in-one image); `HEALTHCHECK` present in the
all-in-one image.

Vulnerability handling: `SECURITY.md` points to GitHub private reporting, which a customer without repository
access cannot use; no support period, fix SLA, advisory channel or CRA reporting duty (ONP-10).

### C. Data and compliance

- **GDPR:** org export works and is tested (`services/api/tests/test_org_export.py::test_export_end_to_end`,
  `::test_export_is_tenant_isolated`) but omits design files, KB bodies and members; project and file deletion
  remove objects (`test_lifecycle.py`); **organisation deletion, user erasure and retention are MISSING**; audit
  `source_ip`/`actor_id` kept forever (ONP-09). On-prem the customer is controller; the vendor needs only a support
  DPA if a support session touches data (Q9).
- **Backup/restore on-prem:** no tooling or tested procedure across DB + object store + anchors (ONP-12).
- **AI Act transparency:** per-field provenance glyphs and a "where each field came from" panel exist; no explicit
  AI-assisted statement, and exports lose the model/prompt/rule versions (ONP-C-06, ONP-15). Classification: not
  high-risk, human approval stays mandatory (Q12).
- **Evidence trail per BOM item:** stored per field (`Provenance`: parser / rule with pack version / agent with model,
  prompt version, citations / user), `kb_snapshot_id` and `input_files` manifest per run (ARCH-06, ADR-0021) -
  VERIFIED in tests (`test_api_flow.py:172-177`). Missing: an evidence export a quality engineer can file in the
  design history (FEAT-13), LLM transcripts per decision (optional, ONP-C-08), a validation pack for ISO 13485 §4.1.6
  customers.

### D. Engineering quality

Verified: strict mypy (green with `--platform linux`; 3 `unreachable` false positives on macOS, baseline), two
import-linter contracts incl. routers > services > repositories, ~1,065 test functions with 0 `assert_called*` vs
2,786 `assert` (behaviour, not mocks), isolation suite (5 files, 50 tests, green on pg17), Schemathesis contract,
migration downgrade/upgrade round trip, per-package coverage gate, total coverage 93 % (baseline).
Gaps: **isolation stops at the database** (no HTTP IDOR suite, no object-store prefix test in the blocking job,
ONP-D-02); **no on-prem topology in CI** (compose uses moto; ONP-D-03); OpenAPI file freshness not gated (ONP-D-01);
`routers/sso.py` still has 12 raw `text(` calls (ARCH-04 AC unmet); test doubles and thesis tooling ship in product
packages (ONP-D-06); 12 tool tests resolve the real `flyctl` when it is installed on a developer machine
(**ONP-D-08, new**: a hermeticity risk, the shims must be the only `fly` on `PATH`); no README in `deploy/compose`,
`deploy/docker` (ONP-D-07); all packages at version `0.1.0`, no tags (ARCH-10).

### E. Operations (customer IT)

Exists: `/healthz` and `/readyz` (DB only), container `HEALTHCHECK` in the all-in-one image, OTLP traces and metrics,
`bomagent-ops env|queries` (read-only), `tools/restore_drill.py` (never run on a real cluster), 18 runbooks all
written for Fly/Supabase/AWS and a vendor operator. Missing for customer IT (ONP-11, ONP-12): install, upgrade,
backup/restore, TLS and secret rotation, air-gap import, sizing runbooks; a support bundle without customer data; a
Prometheus scrape endpoint and alert rules as files; readiness covering object store, queue, model endpoint and
schema version (ONP-E-05); a leader lock for the maintenance loop when more than one web replica runs (ONP-E-07);
log rotation/shipping guidance (ONP-E-06).

### F. Product and UX for designers

**Current flow** (upload -> run -> review -> correct -> export; `evidence/E_...md` F1): works end to end for KiCad,
IPC-2581, ODB++, EDIF, DXF, PDF and CSV BOMs; per-field provenance and BOM version history/diff are real strengths.
**Where designers lose time:** native Altium/OrCAD files are rejected (manual export first); parse quality
(`confidence`, `limitations`) is invisible before a run, so a missing KiCad sub-sheet silently yields a partial BOM;
review is one line at a time, every save creates a BOM version, no bulk edit, no "reviewed" mark, no keyboard flow;
the run dialog exposes thesis concepts (variant A/B, model catalogue); exports are fixed to 11 columns; the
`reviewer` role gates nothing; UI is PL/EN only.

**Proposed features** (value 1-5, cost S/M/L/XL; full table with acceptance criteria in `evidence/E_...md` F3):

| ID | Feature | Value | Cost | Risk | On-prem |
|---|---|---|---|---|---|
| FEAT-01 | Export templates per customer (columns, order, names, DNP split) | 5 | S | low | offline |
| FEAT-13 | Evidence pack per BOM version (provenance, versions, input hashes) | 5 | S | low | offline |
| FEAT-05 | Customer part library import + company part number (IPN) mapping as `rule` provenance | 5 | M | medium | offline |
| FEAT-06 | Lifecycle and RoHS/REACH from an imported offline catalogue + rule | 5 | M | medium | offline; distributor API optional behind allowlist |
| FEAT-04 | Per-line review state (unreviewed/accepted/flagged), filter, export column | 5 | M | low | offline |
| FEAT-09 | BOM diff across design revisions with cause per line | 5 | M | medium | offline |
| FEAT-10 | Approval and release (designer -> engineer -> purchasing), released BOM immutable with hash | 5 | L | medium | offline |
| FEAT-12 | Altium native import (`.SchDoc`, `.PrjPcb`), then OrCAD | 5 | XL | high | offline |
| FEAT-02 | Keyboard review mode (J/K, A accept, F flag, E edit) | 4 | S | low | offline |
| FEAT-14 | Parse report on upload; block Run on missing sub-sheet | 4 | S | low | offline |
| FEAT-03 | Bulk edit / find-replace saved as one BOM version | 4 | M | medium | offline |
| FEAT-07 | Approved alternates, one-click swap | 4 | M | medium | offline |
| FEAT-08 | Series cost roll-up (build qty, unit price, MOQ, lead time) | 4 | M | low | offline |
| FEAT-16 | Waivers for findings with reason, persisted per project | 4 | M | low | offline |
| FEAT-11 | Webhooks / ERP-PLM push (HMAC, outbox, allowlist) | 4 | M | medium (SSRF) | internal egress |
| FEAT-18 | German and French UI and agent output language | 4 | M | low | offline |
| FEAT-17 | Simple run dialog with org defaults and "stays on this network" badge | 3 | S | low | offline |
| FEAT-15 | Folder/zip upload with multi-sheet grouping | 3 | S | low | offline |

### G. Thesis

The experiment runs from the `bomagent experiment` CLI without importing the API, DB or workers, and pins prompts
(version + sha8), rule-pack version, catalogue entries, a KB content hash and the commit in `manifest.json`. Not
pinned: parser versions, `uv.lock`, design/reference BOM hashes, gateway version, rule-pack content hash; **no test
fails when the frozen configuration drifts**. TH-01/02/04/05/06 partial, TH-03 (dataset: one real design, no
reference BOM) and TH-07 (Agent SDK arm) open. On-prem work threatens repeatability only if it edits shared
packages (parsers, rules, prompts, catalogue, retrieval) without a pin; guard-rails: a pin test of the frozen
configuration, an import-linter contract keeping the experiment path free of deployment packages, CODEOWNERS on
the pinned paths, cassette replay of the frozen matrix in CI (`evidence/C2_...md`, "Guard-rails").

---

## 3. All consolidated findings

| ID | Sev | Area | Finding | Sources |
|---|---|---|---|---|
| ONP-01 | Critical | Identity | customer IdP cannot be connected (see top-15) | A-01, B-01, SEC-02 |
| ONP-02 | Critical | Config | insecure default environment and default secrets | B-04, B-05, SEC-08 |
| ONP-03 | Critical (air-gap) | LLM | no customer-hosted LLM/embedder path; `check_environment` unwired | A-02, B-18, ARCH-08, DATA-02 |
| ONP-04 | High | Packaging | no on-prem artefact, arm64-only, tag-pinned, unsigned, no offline bundle | A-04, B-05, B-15, SEC-10, ARCH-10 |
| ONP-05 | High | Session | tokens in `sessionStorage`, `unsafe-inline` styles, missing headers | SEC-02, B-21 |
| ONP-06 | High | Secrets | env-only secrets, no `*_FILE`, no on-prem rotation | A-09, B-06 |
| ONP-07 | High | Parser | netns isolation ineffective in containers, no seccomp, test skips | SEC-01, B-08 |
| ONP-08 | High | Malware | EICAR stub default, no clamd, no offline signatures | SEC-09, A-05, B-09 |
| ONP-09 | High | GDPR | no deletion/erasure/retention; audit IP forever; export incomplete | SEC-14, C-01..04 |
| ONP-10 | High | CRA/licence | no LICENSE/notices; SECURITY.md lacks CRA; gate ignores images | B-16, B-20, DOC-03 |
| ONP-11 | High | Ops | no customer runbooks, support bundle, `/metrics`, alert rules | E-01..03, A-10, OPS-01/02/06 |
| ONP-12 | High | Backup | no on-prem backup/restore tooling; anchor epoch missing | E-04, C-07, OPS-05 |
| ONP-13 | High | PKI | https-only rule without CA bundle support | A-03 |
| ONP-14 | High | Audit | no SIEM export; anchors off by default | B-14, SEC-04, A-11 |
| ONP-15 | High | Product | native EDA rejected; commercial BOM layer and evidence export missing | F-01..03 |
| ONP-16 | High | Testing | isolation suite DB-only; on-prem topology never tested in CI | D-02, D-03 |
| ONP-17 | Medium | Edge | client-IP header Fly-shaped; per-IP limits silently off behind a proxy | A-07, SEC-03 |
| ONP-18 | Medium | Readiness | `/readyz` checks only the DB; no `check` command validating an install | E-05, A-09 |
| ONP-19 | Medium | Ops | maintenance loop runs in every web replica without a leader lock | E-07 |
| ONP-20 | Medium | Performance | queue polls every second with a write transaction; capacity unmeasured | A-06, OPS-09, E-09 |
| ONP-21 | Medium | Contract | OpenAPI file freshness not gated | D-01 |
| ONP-22 | Medium | Tenancy | self-service organisation creation open on a closed install | B-07 |
| ONP-23 | Medium | Auth | API keys without lifetime cap; no break-glass admin | SEC-05, B-19, B-02 |
| ONP-24 | Medium | Injection | `clean_free_text` not wired; no injection success metric | SEC-12, B-12 |
| ONP-25 | Medium | Thesis | no pin test for the frozen experiment configuration | TH-02/04, C2 guard-rails |
| ONP-26 | Medium | UX | parse report invisible; slow line-by-line review; thesis concepts in the run dialog | F-05, F-08, F-09 |
| ONP-27 | Medium | i18n | UI PL/EN only for DE/PL/FR customers | F-07 |
| ONP-28 | Medium | Logging | mixed plain/JSON log lines; tracebacks not scrubbed; no rotation guidance | D-04, E-06 |
| ONP-29 | Low | Tests | tool tests resolve the real `flyctl` on developer machines (hermeticity) | D-08 (new, baseline) |
| ONP-30 | Low | Docs | AS_BUILT/FORMATS/README drift; missing READMEs in `deploy/*`; gitleaks false positives not allowlisted | A-12, D-07, baseline |

---

## 4. Recommendations: what the customer gains

| Recommendation | What the manufacturer / its IT gains |
|---|---|
| Generic OIDC (PKCE) with group-to-role mapping, optional Keycloak profile (ONP-01, ADR-0023) | SSO with their AD/Entra accounts, MFA and leaver deprovisioning handled in their directory |
| Secure-by-default install profile with startup refusal of demo settings and default secrets (ONP-02, ONP-06) | passes the first configuration review; no "demo left on" incident |
| `local-only` egress mode and a supported vLLM/Ollama path (ONP-03, ADR-0024) | design data never leaves the site; the strongest single argument in a security review |
| Signed offline bundle with SBOM, licence file and notices (ONP-04, ONP-10, ADR-0025) | verifiable supply chain, NIS2 supplier evidence, CRA conformity path |
| Customer runbooks, support bundle, metrics, backup tooling (ONP-11, ONP-12) | IT can run, monitor, back up and upgrade it without the vendor on site |
| Erasure, retention, complete export (ONP-09) | DPO sign-off and a clean contract exit |
| Evidence export, review state, approval, part-number mapping (ONP-15, FEAT-01/04/05/10/13) | purchasing and quality can release the BOM the designer produced; ISO 13485 design-history evidence |

New dependencies are justified only where the customer gains directly: a Prometheus exporter (standard IT
monitoring), ClamAV (customer expectation, optional profile), Keycloak (optional profile only). No new runtime
dependency is needed for `*_FILE` secrets, the filesystem object store, the support bundle or the egress policy.

---

## 5. Proposed ADRs (status Proposed)

- `docs/adr/0022-on-premise-primary-deployment.md` - on-prem at the customer as the primary model; hosted tiers secondary.
- `docs/adr/0023-identity-provider-on-prem.md` - the customer's OIDC IdP, optional Keycloak, break-glass CLI.
- `docs/adr/0024-local-llm-serving-egress-policy.md` - vLLM/Ollama behind one OpenAI-compatible endpoint; `local-only` egress mode; licence rules for weights.
- `docs/adr/0025-air-gapped-distribution-updates.md` - signed offline bundle, SBOM, offline licence, `*_FILE` secrets, vulnerability handling.

---

## 6. Compliance mapping (short)

| Regulation | Relevance | Product obligation | Status |
|---|---|---|---|
| GDPR | customer is controller | erasure, retention, export, minimal personal data in audit | gaps (ONP-09) |
| NIS2 | customers are important entities (Annex II manufacturing) | supplier evidence: SBOM, vulnerability policy, patch SLA | gaps (ONP-04, ONP-10) |
| Cyber Resilience Act | product with digital elements, default category | Annex I secure by default, vulnerability handling, SBOM, 24 h reporting (from 2026-09-11), support period | gaps (ONP-02, ONP-04, ONP-10) |
| AI Act | not high-risk; Art. 4 AI literacy, honest transparency | AI-assisted labelling in UI and exports, model documentation | partial (provenance yes, disclosure/export no) |
| ISO 27001 (customer supplier controls) | security questionnaires | secure development, vulnerability management evidence | partial |
| IEC 62443 | only if installed in OT | document IT-network boundary | n/a by assumption |
| ISO 13485 / IEC 62304 / CSV | medical customers validate the tool | validation pack, evidence export, change log of models/prompts/rules | missing (FEAT-13, validation pack) |

---

## 7. Thesis safety of the on-prem work

Rules for every task in `03_TASKS.md`: no change to `packages/py/agents`, `packages/py/rules`,
`packages/py/cad-parsers` parsing logic, the model catalogue entries used by experiments, prompts or retrieval
defaults; new behaviour is opt-in configuration; the pin test (T-25 in the task list) lands first so later drift
fails CI.

---

## 8. Night run scope

Executable tonight without the owner, without breaking `main`, highest value per cost: see
`docs/plans/2026-12-09-onprem-night-run.md` and `PROGRESS.md`. Owner-only items (keys, signing keys, licence choice,
legal review, hardware, customer IdP) are marked `needs-owner` in `03_TASKS.md`.

---

## 9. Roadmap to on-prem readiness 7/10 (6-8 weeks)

1. Weeks 1-2: identity (ONP-01), secure defaults and secrets (ONP-02, ONP-06), egress mode and local models (ONP-03),
   on-prem compose with web/worker/postgres/clamd profiles (ONP-04 part), CA bundle (ONP-13).
2. Weeks 3-4: release bundle with SBOM/signing/x86 (ONP-04), LICENSE/notices/SECURITY.md (ONP-10), customer runbooks,
   support bundle, `/metrics`, backup tooling (ONP-11, ONP-12), HTTP isolation suite and on-prem CI job (ONP-16).
3. Weeks 5-6: GDPR erasure/retention/export (ONP-09), SIEM export (ONP-14), session BFF (ONP-05), parser container
   with seccomp (ONP-07).
4. Weeks 7-8 (designers): FEAT-01, FEAT-13, FEAT-04, FEAT-05, FEAT-14, FEAT-02; DE locale (FEAT-18); measured sizing.

---

## 10. What was verified and how

| Verification | Command / method | Result |
|---|---|---|
| Baseline static checks | `uv run ruff check .`, `ruff format --check .`, `mypy --platform linux` (16 packages), `lint-imports`, `pnpm run lint`, `pnpm -r run lint`, `pnpm -r run typecheck` | all green (mypy without `--platform linux` shows 3 macOS-only `unreachable`) |
| Baseline tests | `uv run pytest -m 'not smoke and not e2e' --cov` against PostgreSQL 17.11 + pgvector 0.8.7 | 1,290 passed, 14 failed (all environment-specific, classified in `BASELINE.md`), coverage 93 % |
| Isolation suite | `uv run pytest -m isolation` | 50 passed |
| Frontend | `pnpm -r run test` | 273 passed (web 231, api-client 6, infra 36) |
| Secrets in history | `gitleaks git --redact .` | 2 findings, both false positives (`BASELINE.md`) |
| Tool tests resolving real `flyctl` | re-ran one failing test, read stderr ("no access token available", flyctl text) and `tests/tools/test_pilot_llm_key.py:60-82` | confirmed ONP-29 |
| ONP-01 | read `services/all-in-one/src/bomagent_allinone/app.py:160-170,383-412`, `apps/web/src/lib/oidc.ts:88,186,210`, `apps/web/src/lib/session.tsx:26,66,75` | confirmed: only `local`/`supabase` config, Cognito-shaped URLs, Supabase-only `connect-src`, refresh token in `sessionStorage` |
| ONP-02 | read `config.py:26` (`environment: Environment = "local"`), `deploy/compose/compose.yaml:17,22,32-35` | confirmed default `local` and `${VAR:-local-*}` defaults |
| ONP-03 | read `catalog/models.yaml:47-94`, `eu_guard.py:84`, `grep check_environment` | confirmed local models disabled and guard unwired |
| Upload limit (Q8) | `services/api/src/bomagent_api/routers/projects.py:35` | `MAX_UPLOAD = 64 MiB` |
| OIDC configurability (Q4) | `services/api/src/bomagent_api/app.py:97-99,316-318` | issuer and JWKS URL configurable on the API side |
| Evidence collection | six read-only subagents, each claim with `path:line`; their files are in `evidence/` | Sonnet output, spot-checked as above; claims marked `~` are approximate line numbers |

Limitations: no dynamic test against a running install (no images built: ~2 GB free disk); integration tests ran on
PostgreSQL 17 locally (CI uses 16); macOS cannot exercise Linux-only sandbox limits; licences classified from package
identity, not from licence texts; no access to the customer environments the assumptions describe.
