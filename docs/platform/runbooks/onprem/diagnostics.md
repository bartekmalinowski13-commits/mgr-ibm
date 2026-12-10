# Runbook: diagnostics and the support bundle

## Purpose
Find out what is wrong, and prepare a package for the vendor that contains no secrets and no customer data.

## Prerequisites
`sudo docker compose` in `deploy/onprem/`. The application image contains the CLI: run it with
`sudo docker compose exec web bomagent-ops <command>` (it then has the application's environment and `*_FILE` secrets;
run it as the application user so a probe never creates root-owned files). Without the image, a machine with the repository
and `uv` works too (`uv run bomagent-ops ...`) with the values of your `.env`.

## Steps
1. State: `sudo docker compose ps` (health of every service); `sudo docker compose ps -a migrate` (exit code).
2. Logs (JSON, one event per line, rotated 10 MB x 5): `sudo docker compose logs -f web worker`,
   `sudo docker compose logs migrate proxy postgres`.
3. Start-up posture: `sudo docker compose logs web | grep security_posture` (values only; WARNING lists weak settings).
4. Probes: `curl -k https://<host>/healthz` (liveness), `curl -k https://<host>/readyz` (database and consumers; the `worker`
   service has its own `/readyz` on its container port; the web `/readyz` does not show a missing worker).
5. Does anything leave the network? `BOMAGENT_EGRESS_ALLOWED_HOSTS=<idp host> BOMAGENT_OBJECT_STORE_DIR=/x
   BOMAGENT_QUEUE_BACKEND=postgres BOMAGENT_OIDC_ISSUER=<issuer> BOMAGENT_LLM_GATEWAY_URL=<model url>
   uv run bomagent-ops airgap-check --strict` - a table `name destination status` (`private`/`public`/`unset`), exit 1 when any
   row is `public`.
5a. Validate the install: `sudo docker compose exec web bomagent-ops check` (the application's environment, `*_FILE` secrets
   included; set `BOMAGENT_MIGRATOR_DATABASE_URL` to verify the migration revision). One line per check
   (`OK|FAIL|SKIP  <check>  <reason>`: database, migrations, object-store, clamd, llm-endpoints, then the service checks
   settings, auth-config, egress-policy registered by the all-in-one package), exit 1 on any `FAIL`; no secret appears and no request goes to a model. `llm-endpoints` and `egress-policy` can both FAIL for one cause
   (different scopes: model endpoints vs. every outbound setting); an unexpected error in a check is one `FAIL` line with the
   exception type only. The object-store probe never creates the store directory (a missing one is a `FAIL`).
6. Support bundle: `uv run bomagent-ops bundle --out support.zip --url https://<host>` (add `--force` to overwrite; the platform
   database URL comes from `BOMAGENT_PLATFORM_DATABASE_URL`). It contains `versions.json`, `settings.json` (deny by default:
   only an allowlist of non-secret values; URLs reduced to `scheme://host[:port]`; everything else `<redacted>`),
   `database.json` (alembic head in code vs database, PostgreSQL and pgvector versions, queue counts, no rows) and
   `readyz.json`. Open the zip and read it before sending. Never attach `.env`, `secrets/`, dumps or logs with file names
   you consider confidential.
7. Typical findings: a start-up error naming a setting (public endpoint, enabled hosted model, no object store, well-known
   default secret); `403` for organisation creation (by design, the operator creates organisations); `413 file-too-large`
   (upload limit `BOMAGENT_MAX_UPLOAD_MB`, default and cap 64 MiB per file; the proxy allows 256 MB per request); no
   malware scan beyond the EICAR signature (clamd not configured); audit rows with the proxy address (client-IP header).

## Check that it worked
The bundle zip lists the four files and no `<redacted>` where you expect a mode or a port; `airgap-check --strict` exits 0.

Verified by: `packages/py/cli/tests/test_ops_bundle.py` (bundle content, redaction, no leak of the connection string, no tenant
data) and `packages/py/cli/tests/test_ops.py` (air-gap classification and exit code) and `packages/py/cli/tests/test_ops_check.py` (every `check` result, no secret in the output). Running them against a live install:
not yet verified.

## Prometheus metrics (optional)

Set `BOMAGENT_METRICS_ENABLED=true` and, unless the network is private, `BOMAGENT_METRICS_TOKEN_FILE`
(an empty token is refused at startup). Scrape `/metrics` with the bearer token; example alert rules
are in `deploy/onprem/prometheus/alerts.yaml`. In a split deployment (`BOMAGENT_ROLE=web` and
`worker`) scrape every web and worker instance as job `bomagent`: run and LLM metrics come from the
workers, queue depth from the web process holding the maintenance lock. Queue depth series vanish
when no process has refreshed them for three sweep intervals (the `BomagentScrapeAbsent` alert and
the maintenance logs then tell why).
