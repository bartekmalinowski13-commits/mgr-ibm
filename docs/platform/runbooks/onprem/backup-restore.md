# Runbook: backup and restore

## Purpose
Back up and restore the three stores that must match each other: the database (`pgdata`), the customer files
(`objects`) and the audit-chain anchors (`anchors`), plus the configuration. There is no backup tool in the bundle yet
(task T-16, see "Known gap"); this runbook is the documented manual procedure.

## What to back up
| What | Where | Note |
|---|---|---|
| Database `bomagent` | PostgreSQL in `postgres` | `pg_dump -Fc` of the whole database, all tenants |
| Customer files | volume `bomagent-onprem_objects` (`/var/lib/bomagent/objects`) | must match the database |
| Audit anchors | volume `bomagent-onprem_anchors` (`/var/lib/bomagent/anchors`) | keep a copy off the host, write-once if you can |
| Configuration | `.env`, `secrets/`, `compose.yaml`, `Caddyfile`, `catalog-override.yaml`, `certs/` | secrets: store like keys, not with the data |

Backups contain customer data: same protection as production, encrypted, access-controlled, kept inside your plant.
Choose a retention yourself; the product sets none. Recovery objectives (RPO/RTO) are not set for on-prem; you decide
and measure them with a drill (step 6).

## Backup (about to change data? stop writers first)
Order, with `web` and `worker` stopped so database and files match:
1. `sudo docker compose stop web worker` (the proxy may keep running).
2. Database: `sudo docker compose exec -T postgres pg_dump -U postgres -Fc bomagent > bomagent-$(date -u +%F).dump`
3. Objects: `docker run --rm -v bomagent-onprem_objects:/src:ro -v "$PWD":/out alpine tar -C /src -czf /out/objects-$(date -u +%F).tar.gz .`
4. Anchors, last: same with volume `bomagent-onprem_anchors` -> `anchors-<date>.tar.gz`. Copy it off the host.
5. Configuration: copy `.env`, `secrets/`, `compose.yaml`, `Caddyfile`, `catalog-override.yaml`, `certs/` to protected storage.
6. `sudo docker compose start web worker`. Record dump size, duration and checksum (`sha256sum`).
A running (hot) backup is possible but then files and rows can disagree; the product does not detect that.

## Restore (order matters)
1. Stop `web`, `worker` (and `proxy`).
2. Database: make sure `postgres` is up and the roles exist (`sudo docker compose up -d postgres migrate` on a new host).
   Then `sudo docker compose exec -T postgres dropdb -U postgres bomagent`, `createdb -U postgres bomagent`, and
   `sudo docker compose exec -T postgres pg_restore -U postgres -d bomagent < bomagent-<date>.dump`.
3. Objects: empty the volume, then extract `objects-<date>.tar.gz` into it (the files belong to uid 10001, mode 600/700).
4. Anchors: extract the anchor copy taken in the same backup (not a newer one).
5. Restore configuration if the host is new, then `sudo docker compose up -d` (`migrate` runs; safe to repeat).
6. Check: [install.md](install.md) "Check that it worked", open a project and download a file.

Validate a dump without touching production: `tools/restore_drill.py` (repository, on another machine) restores a dump into a
scratch database `restore_drill_<date>` and runs `audit.verify_chain` per tenant; usage in
`docs/platform/runbooks/backup-restore-dr.md` section 3. It needs a PostgreSQL server you control and the dump file; it does
not touch objects or anchors.

## Known gap: audit anchors after a restore (T-16, not done)
Anchors are immutable daily records of the audit chain head. After a restore to an earlier point, the chain is shorter
than an anchor written later, and verification reads that as tampering. The "anchor epoch" that would mark a legitimate
restore does not exist yet (task T-16 in `docs/audit/onprem/03_TASKS.md`: backup tool with an anchor epoch). Until then:
- restore the anchor copy from the same backup (step 4) so anchors and chain match as far as possible;
- do not delete anchors to silence a warning; write down the tenants and the restore time and keep the record with your
  audit documentation;
- `tools/restore_drill.py` does not compare the chain with the anchors.
Also not covered: the bundle has no audit export to a SIEM.

Verified by: not yet verified. Static facts are checked by `tests/deploy/test_onprem_compose.py` (volumes, anchor directory
setting); `tools/restore_drill.py` has its own tests (`tests/tools/`). The `pg_dump`/`pg_restore` and `tar` commands have not
been run against this bundle.
