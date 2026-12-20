# Dockerfiles

Build from the repository root.

| File | Builds | Notes |
|---|---|---|
| `allinone.Dockerfile` | The all-in-one image: API, ingest/agent/KB workers and the built web app in one image | Default command `python -m bomagent_allinone serve` on port 8000; `migrate` and `bootstrap` are the other commands. Used by the on-prem bundle and the Fly + Supabase pilot |
| `python-service.Dockerfile` | One Python service per image (`--build-arg PACKAGE=... --build-arg MODULE=...`) | Used by the AWS tier and the local stack. Includes the RDS CA bundle (checked by SHA-256) |
| `llm-gateway.Dockerfile` | LiteLLM gateway with a config rendered at build time from the model catalogue | Only enabled and verified, EU-checked models; no secrets in the file |

## All-in-one image

- `BOMAGENT_ROLE` selects what a container runs: `all` (default), `web` (API, web app, maintenance loop: outbox, reaper,
  audit anchors) `worker` (consumers only) or `parser` (the parser service: no database, queue or web app; jobs arrive through `BOMAGENT_PARSER_SPOOL_DIR`, ADR-0026). See `services/all-in-one/README.md`.
- `BOMAGENT_ENVIRONMENT=prod` is baked in as the default (secure by default, ADR-0022); set `local`, `test` or `dev`
  explicitly for development.
- Runs as the non-root user `10001:10001` (`app`); healthcheck on `/healthz`.
- Data directories for single-host installs, created owned by uid 10001 so a fresh named volume stays writable:
  `/var/lib/bomagent/objects` (`BOMAGENT_OBJECT_STORE_DIR`), `/var/lib/bomagent/anchors`
  (`BOMAGENT_AUDIT_ANCHOR_DIR`) and `/var/lib/bomagent/spool` (`BOMAGENT_PARSER_SPOOL_DIR`).

The customer-facing bundle that uses this image is [`deploy/onprem/`](../onprem/README.md); runbooks:
[`docs/platform/runbooks/onprem/`](../../docs/platform/runbooks/onprem/README.md).
