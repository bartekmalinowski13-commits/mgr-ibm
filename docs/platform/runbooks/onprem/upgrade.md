# Runbook: upgrade to a new release (and roll back)

## Purpose
Install a new release of the application image with the database migrations it contains. Procedure (ADR-0025):
maintenance window + pre-upgrade backup + migrate + restart `web`, then `worker`. Rollback = restore the backup.
There is no zero-downtime upgrade and no supported downgrade of the database in the bundle.

## Prerequisites
- A maintenance window; tell users that sign-in and uploads stop.
- The new image archive and its checksums (`sha256sum -c`; verify against the values from the advisory or release
  notes you received over a second channel). Signature verification does not exist yet (`SECURITY.md`).
- A working backup procedure: [backup-restore.md](backup-restore.md). Read the release notes for the migration list.

## Steps
1. Back up everything with the procedure in [backup-restore.md](backup-restore.md) and check that the files exist and are
   not empty. Do not continue without it: the backup is the rollback.
2. Record the running tag: `grep 'image: bomagent-allinone' compose.yaml`, and `sudo docker compose ps`.
3. Load the new image: `docker load < bomagent-allinone-<new>.tar`.
4. Change the tag in `compose.yaml` (`x-app` -> `image:`). Keep a copy of the old file.
5. `sudo docker compose config --quiet`.
6. Apply migrations first, while the old `web` and `worker` still run (migrations are expand/contract, so the previous
   release keeps working against the new schema): `sudo docker compose run --rm migrate`. It must exit 0.
7. Restart `web` and wait until healthy, then `worker`:
   `sudo docker compose up -d --no-deps web`, `sudo docker compose ps web` until `healthy`,
   `sudo docker compose up -d --no-deps worker`. `web` first because the outbox relay, stuck-run reaper and audit
   anchors live there.
8. `sudo docker compose up -d` once more so every other service picks up changed files.

## Check that it worked
`sudo docker compose ps`; `sudo docker compose logs --since 10m web worker | grep -i error`; `curl -k https://<host>/readyz`;
sign in and open an existing project; `bomagent-ops bundle` shows the alembic head the new release expects
(`database.json`; `alembic_current` is `unreadable` with the platform role, see [diagnostics.md](diagnostics.md)).

## Roll back
Do not downgrade by hand. Stop `web` and `worker`, restore the pre-upgrade backup (database, objects, anchors) with
[backup-restore.md](backup-restore.md), put the old tag back in `compose.yaml`, start the stack. Everything entered after
the backup is lost. Read the anchor gap in that runbook before restoring: a restore to an earlier time can make audit
verification report tampering.

Verified by: the expand/contract rule and a tested downgrade round trip exist in `packages/py/db-migrations`
(`tests/test_revisions_roundtrip.py`, `tools/migration_lint.py`); the compose steps themselves: not yet verified.
