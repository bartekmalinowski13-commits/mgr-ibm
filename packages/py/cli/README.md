# bomagent-cli (`bomagent`)

```bash
uv run bomagent parse evals/fixtures/kicad/ecg-frontend --summary
uv run bomagent bom evals/fixtures/kicad/ecg-frontend --format json --out /tmp/bom.json
uv run bomagent eval /tmp/bom.json evals/fixtures/kicad/ecg-frontend/reference_bom.csv
```
`bom` is the deterministic pipeline (parser + grouping + rules, no LLM). `run --variant A|B`
(agents, M3) and `experiment run` (M8) are added in later milestones.

## `bomagent-ops` (OPS-03, read-only)
Local operator helpers, no cloud or database access: `bomagent-ops env` (BOMAGENT_* settings,
secrets hidden) and `bomagent-ops queries [NAME]` (read-only SQL for stuck outbox rows and
dead-lettered queue messages, to run inside one tenant's context). Requeue/purge are not
provided yet: they must run under RLS with an audit event.

### Support bundle (`bomagent-ops bundle --out support.zip [--url https://host] [--force]`)
A zip for a support ticket, safe to hand over: `versions.json` (Python, platform, package
versions), `settings.json`, `database.json` (alembic head in code vs the database, PostgreSQL and
pgvector versions, per queue: message count, dead count, oldest age; counts only, read-only
transaction with `BOMAGENT_PLATFORM_DATABASE_URL`/parts) and `readyz.json` (with `--url`; only
booleans, numbers and status words survive). `settings.json` is deny-by-default: every
`BOMAGENT_*` name is listed, but the value is shown only for an explicit allowlist of non-secret
settings (modes, switches, ports, regions, ...) and for URLs, reduced to `scheme://host[:port]`
(no userinfo, path or query); everything else, every unknown variable included, is
`<redacted>`. `*_FILE` variables keep their path, never the content. Failures report only the
exception type. The platform role cannot read `public.alembic_version`, so `alembic_current` is
`unreadable` unless that URL names a role that may (e.g. the migrator).

### Air-gap check (`bomagent-ops airgap-check [--strict]`)
Table (`name destination status`) of every outbound destination, classified `private`, `public`
or `unset` by `bomagent_llm.eu_guard.is_private_endpoint`, with `BOMAGENT_EGRESS_ALLOWED_HOSTS`
as the extra allowlist: LLM gateway, OTLP, OIDC issuer/JWKS/userinfo, Supabase, SMTP host, clamd
(`BOMAGENT_MALWARE_SCAN_CLAMD_ADDR`), the SQS queue URLs (`BOMAGENT_INGEST_QUEUE_URL`,
`RUNS_QUEUE_URL`, `KB_QUEUE_URL`, `BOMAGENT_QUEUE_URL`). Implicit AWS defaults are `public`
with destination `AWS default`: `BOMAGENT_QUEUE_BACKEND` sqs (the API default; unset counts as
sqs), S3 without an endpoint and without `BOMAGENT_OBJECT_STORE_DIR`, an audit-anchor bucket
without an endpoint; `BOMAGENT_AWS_ENDPOINT_URL` (private) overrides them. `--strict` exits 1
when any row is `public`. Only `scheme://host[:port]` is printed, never credentials or paths.

### Install validator (`bomagent-ops check`)
Checks an install from inside the container without starting the app; one line per check,
`OK|FAIL|SKIP  <check>  <reason>`, exit 1 on any `FAIL` (`SKIP` is not a failure). `/readyz` is
unchanged (unauthenticated, no component detail). Reasons are exception types and fixed words;
every secret the environment holds (`*_FILE` contents, URL passwords) is also masked.
- Service checks plug in through the entry-point group `bomagent.ops_checks` (the CLI sits below
  the services in the import layers and must not import them). A check is a zero-argument callable
  returning `list[bomagent_cli.ops.CheckResult]`; plugins run in name order after the generic
  checks. A plugin that raises is one `FAIL  plugin:<name>  check raised <ExceptionType>` line
  (never its message). With no plugin installed: `SKIP  service-checks  no service package
  installed`. The all-in-one package registers `allinone`
  (`bomagent_allinone.ops_checks`): `settings` (the all-in-one `Settings` loads, `*_FILE` secrets
  included, which runs its validators: well-known default secrets outside local/test, OIDC issuer,
  https rules), `auth-config` (`bomagent_api.app.check_auth_config`) and `egress-policy`
  (`egress_problems`, the functions `create_app` runs at start-up).
- `llm-endpoints`: under `local-only` (`BOMAGENT_EGRESS_POLICY`), the gateway host and every
  enabled catalogue model must be inside the network (`eu_guard.check_local_only`; DNS is not
  resolved, no request is sent); `SKIP` under `eu`.
- `database`: connects with the app role (`BOMAGENT_DATABASE_URL` or its parts; `SKIP` when the common settings do not load); `migrations`:
  revision equals the alembic head. The app role cannot read `public.alembic_version`, so
  without `BOMAGENT_MIGRATOR_DATABASE_URL` this is `SKIP`.
- `object-store`: filesystem store (`BOMAGENT_OBJECT_STORE_DIR`) gets a probe object written,
  read and deleted; S3 and the in-memory store are `SKIP`.
- `clamd`: `PING` must return `PONG` (`BOMAGENT_MALWARE_SCAN_CLAMD_ADDR`, `tcp://host[:port]` or
  `unix:///path`, 5 s timeout); `SKIP` when not configured.

Testing: `uv run pytest packages/py/cli`.

## Experiment (`bomagent experiment run CONFIG.yaml`)
The matrix (designs x models x variants x repetitions, plus error injection) is crash-safe:
`manifest.json` is written before the first run (commit, dirty flag, run `budget`,
`minimum_run_timeout_s` per model), and every run / validation baseline / injection trial is
appended to `runs.jsonl` / `injection_baselines.jsonl` / `injection.jsonl` (BOMs under
`boms/`) as soon as it is paid for. Running the same command again resumes: finished cells
are skipped and never re-billed. A restart is refused when the configuration, budget, prompt
versions, rule pack, KB snapshot or model entries changed, and when the commit changed unless
`--allow-code-drift` is given (recorded; `report.md` lists the commits of the runs).
An exception inside a run is recorded (`status: error`, exception type) and scored like a
failed run (empty BOM with the spend so far), so the design stays in the paired test; the
report gives pairs and dropped pairs per metric. A
validator call that fails is a failed trial (no rates), not a miss; calls with estimated or
unbilled usage are counted per run (`billing`) and in the report's cost-accounting table.
`budget.timeout_s` (default 3600 s) must cover one call of every sequential step at its
per-call budget, else the run is refused. With `cassettes:` a real model replays recordings
only (`bomagent record --model <id>` first).

## Thesis assets (TH-08/TH-09)
`bomagent experiment appendices RUN_DIR` writes appendices A (prompts with version and sha256),
B (BOM JSON Schema), C (reproduction steps) and the RQ -> metric -> code -> test table into
`RUN_DIR/appendices/`; `bomagent experiment status RUN_DIR` writes a static `status.html`
(progress, models, primary metrics) from the run's manifest and tables. Code: `thesis_assets.py`.

## Audit export for a SIEM (`bomagent-ops audit-export`, ONP-14)
`bomagent-ops audit-export --state FILE [--since ISO8601] [--format jsonl|syslog]
[--output PATH|-] [--org ID ...]` writes new `audit.events` rows as JSON lines or RFC 5424
syslog (`<110>1`, facility 13, severity 6) to a file (appended, mode 0600) or stdout; it sends
nothing over the network. Each organisation is read inside `tenant_transaction` with the
application role (`BOMAGENT_DATABASE_URL`, RLS applies, no extra policy); organisations are
listed with the platform role (`BOMAGENT_PLATFORM_DATABASE_URL`, may read `tenancy.tenants`) or
given with `--org`. Only stored columns are exported (no `before`/`after` diffs). The state file
`{tenant_id: last_seq}` is replaced atomically after each flushed batch; `--since` only applies to
organisations without state. Failures print the exception type only. Code: `audit_export.py`;
runbook: `docs/platform/runbooks/onprem/audit-export.md`.
