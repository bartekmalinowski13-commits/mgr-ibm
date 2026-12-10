# Runbook: sizing

## Purpose
Plan hardware for one host. Nothing here was measured on a running install; the figures are limits that exist in code and
the starting point of the bundle. Measure under your own load before you rely on them.

## Starting point (from `deploy/onprem/README.md`, not measured)
- Without local models: 8 vCPU, 32 GB RAM, 200 GB SSD.
- Memory limits in `compose.yaml`: `postgres` 4 GB, `web` 2 GB, `worker` 6 GB, `proxy` 256 MB, `migrate` 512 MB; add those of the
  optional services you enable.
- Local models: add the model's needs. GPU: no requirement is documented; the catalogue notes imply about 16-18 GB for 20-24B
  models, and a run fans out up to 8 parallel model calls, so a 48 GB GPU is the realistic recommendation (not measured).
  vLLM needs an NVIDIA GPU and the nvidia-container-toolkit.

## Limits in code (audit report `docs/audit/onprem/02_AUDIT_EN.md`, section A; not measured)
- One ingest, one run and one knowledge-base consumer per process (one message at a time per queue).
- Run fan-out `RunConfig.concurrency` 8 (maximum 64).
- Design-file parsing sandbox: 1 GiB address space, 60 s CPU, 90 s wall clock per file.
- Uploads: 64 MiB per file (`BOMAGENT_MAX_UPLOAD_MB`, capped by the parsers), 256 MiB per project; the proxy accepts 256 MB.
- Model call timeout up to 900 s.
- Idle queue polling: 1 s per queue per process, about 3 write transactions per second per worker process (no LISTEN/NOTIFY).
- Connection pools: `BOMAGENT_DB_POOL_SIZE` per process.

## Steps
1. Estimate designers working at the same time and files per day; the single worker handles one file and one run at a time,
   so concurrent users queue.
2. Size disk for `pgdata`, `objects` (design files, tenant prefixed), `anchors` (about 200 bytes per tenant and day), backups.
3. After install, watch `sudo docker stats` and queue counts in the support bundle (`database.json`) under real use; change
   `mem_limit` in `compose.yaml` if a container is killed (`sudo docker compose ps`, `docker inspect`).
4. The parse jobs live on the `spool` volume, a RAM-backed tmpfs capped at 1 GiB (`size=` in `compose.yaml`; the
   `parser` container itself has a 6 GB limit). A project is at most 256 MiB in and 64 MiB out; the worker refuses a
   job when less than that is free, and parses of larger projects need a larger `size=` and more RAM on the host.

## Check that it worked
No container restarts for out-of-memory; queue age in `database.json` stays small; runs finish within your target.

Verified by: not yet verified (no measurement exists). The limit values come from code and `docs/audit/onprem/02_AUDIT_EN.md`;
the memory limits are asserted by `tests/deploy/test_onprem_compose.py` (every app service has a limit).
