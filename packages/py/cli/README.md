Local operator helpers (`bomagent-ops`): `env` (BOMAGENT_* settings, secrets hidden) and
`queries [NAME]` (read-only SQL for stuck outbox rows and dead-lettered queue messages, to run
inside one tenant's context) touch no database. Requeue/purge are not provided yet: they must
run under RLS with an audit event.

### Support bundle (`bomagent-ops bundle --out support.zip [--url https://host] [--force]`)
A zip for a support ticket, safe to hand over: `versions.json` (Python, platform, package
versions), `settings.json` (every `BOMAGENT_*` variable name; values redacted unless clearly
harmless: names with PASSWORD/KEY/SECRET/TOKEN/USERNAME/EMAIL/SENDER/TENANT... are always
hidden, URLs keep scheme/host/path but lose userinfo and query, free text is hidden, `*_FILE`
keeps its path, never the content), `database.json` (alembic head in code vs the database, PostgreSQL and
pgvector versions, per queue: message count, dead count, oldest age; counts only, read-only
transaction with `BOMAGENT_PLATFORM_DATABASE_URL`/parts) and `readyz.json` (with `--url`).
Failures report only the exception type, never a message that could carry a connection string.
The platform role cannot read `public.alembic_version`, so `alembic_current` is `unreadable`
unless that URL names a role that may (e.g. the migrator).

### Air-gap check (`bomagent-ops airgap-check [--strict]`)
Table of every configured outbound destination (LLM gateway, OTLP, S3 and AWS endpoints, OIDC
issuer/JWKS/userinfo, Supabase, SMTP host, clamd address, audit-anchor endpoint) as `private`,
`public` or `unset`, classified by `bomagent_llm.eu_guard.is_private_endpoint` with
`BOMAGENT_EGRESS_ALLOWED_HOSTS` as the extra allowlist. `--strict` exits 1 when any is
`public`. Credentials in URLs are never printed.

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
