# On-prem runbooks for the customer's IT

Audience: the Linux administrator who installs and runs the BOM Agent on-prem bundle
(`deploy/onprem/`, one host, Docker Compose v2). The cloud runbooks one level up
(`docs/platform/runbooks/`) describe the hosted service and are not for you.

Read `deploy/onprem/README.md` first. These runbooks only describe what exists in the repository
today. Every file ends with a "Verified by:" line. Nothing here has been run against a real
installation yet (no Docker host was available when these were written), so every procedure that
needs a running stack says "not yet verified". Treat them as a reviewed draft and tell us what differs.

| Runbook | Use it to |
|---|---|
| [install.md](install.md) | prepare the host, create secrets, start the stack, first sign-in |
| [upgrade.md](upgrade.md) | move to a new release inside a maintenance window, and roll back |
| [backup-restore.md](backup-restore.md) | back up database, files and audit anchors; restore; the known anchor gap |
| [tls-and-secrets.md](tls-and-secrets.md) | certificates, a private CA, rotating secrets |
| [diagnostics.md](diagnostics.md) | health checks, logs, the support bundle |
| [audit-export.md](audit-export.md) | forward the audit log to a SIEM as JSON lines or syslog |
| [logging.md](logging.md) | where logs go, rotation, what is scrubbed, shipping to a collector |
| [airgap.md](airgap.md) | operate without internet: models, images, advisories, malware signatures |
| [sizing.md](sizing.md) | hardware, with the limits that exist in code (nothing measured) |

Conventions: `<...>` is a placeholder; commands run in `deploy/onprem/` on the host unless said
otherwise; `.env` and `secrets/` never leave your control and never go into a ticket.
