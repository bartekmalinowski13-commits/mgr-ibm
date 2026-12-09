# Audit export for your SIEM

Audience: the administrator who forwards the platform's audit log to a log collector. The command
only writes a file or stdout; it opens no network connection. Your collector (Filebeat, Vector,
rsyslog `imfile`, Splunk forwarder) picks the file up.

## Run it

```
sudo docker compose exec web \
  bomagent-ops audit-export --state /var/lib/bomagent/audit/state.json \
  --format jsonl --output /var/lib/bomagent/audit/audit.jsonl
```

The `web` service has the settings the command reads (`BOMAGENT_DATABASE_URL_FILE`, application role;
`BOMAGENT_PLATFORM_DATABASE_URL_FILE`, lists the organisations). Use a directory in the container
that survives restarts and that your collector can read (mount one, for example); the path above is
an example and not yet verified. Alternatively run `uv run bomagent-ops audit-export ...` on the host. Run it every few minutes
from cron or a systemd timer. Options:

| Option | Meaning |
|---|---|
| `--state FILE` | JSON `{tenant_id: last_seq}`; required. Only events with a higher `seq` are exported |
| `--since ISO8601` | for an organisation with no state yet, export only events at or after this time |
| `--format jsonl\|syslog` | JSON lines (default) or RFC 5424 syslog lines |
| `--output PATH\|-` | file to append to (mode 0600), or `-` for stdout |
| `--org ID` | restrict to this organisation; repeat for several |

## Formats

JSON line fields: `id, tenant_id, seq, occurred_at, actor_type, actor_id, action, object_type,
object_id, source_ip, request_id, trace_id, prev_hash, hash`. `source_ip` is the stored value (it
may already be minimised by the IP mode). The `before`/`after` diffs are not exported.

Syslog: `<110>1 TIMESTAMP HOST bomagent - audit [bomagent@32473 tenant="..." seq="..." action="..."] {json}`.
Priority 110 = facility 13 (log audit) and severity 6 (informational). In the structured data `"`,
`\` and `]` are escaped with a backslash. The message is the JSON record. `32473` is the
documentation enterprise number; change it in your collector rules if you prefer your own.

## Guarantees and limits

- Per organisation, events come ordered by `seq`. The state file moves only after the events were
  written and flushed, and is replaced atomically. After a crash the last batch (up to 1000 events)
  can appear twice; deduplicate on `tenant_id` + `seq`. Events are never skipped.
- Reading goes through row-level security as the application role: one organisation at a time.
- The hash chain (`prev_hash`, `hash`) is exported so your SIEM can check continuity; verification
  against the stored chain is described in the backup runbook.
- On failure the command prints the exception type only (the message could contain a connection
  string); exit code 1. Exit code 2 means bad arguments or missing settings.
- OTLP log export is not implemented; planned for later.

Verified by: unit tests and a database test with two organisations (`packages/py/cli/tests/test_audit_export.py`).
Not yet verified against a real collector.
