# Runbook: logs, rotation and shipping

## Purpose
Know where the application logs go, how long they are kept, what is removed from them, and how to forward them to
your log collector.

## Prerequisites
`sudo docker compose` in `deploy/onprem/`.

## Where logs go
Every service writes one JSON object per line to stdout. This includes the web server access log (`uvicorn.access`)
and the libraries (`sqlalchemy`, `httpx`, `alembic`, `litellm`), not only the application's own events. Fields:
`timestamp` (UTC, ISO 8601), `level`, `logger`, `event`, `service`, plus `trace_id`, `span_id` and `tenant_id` where
known. Docker keeps them with the `json-file` driver; read them with `sudo docker compose logs -f web worker`.
For a single line use `... | jq -c 'select(.level=="error")'`.

Setting `BOMAGENT_LOG_JSON=false` switches to a human readable console format (for a developer machine, not for
production: a collector cannot parse it).

## Rotation
The compose file sets, for every service (`x-logging`): `driver: json-file`, `max-size: 10m`, `max-file: 5`.
That is at most 50 MB per service on the host, and older lines are dropped. A test (`tests/deploy`) pins these values.
To keep logs longer, ship them (below); do not raise the limits without checking the free space of `/var/lib/docker`.

## What is removed from logs
- Keys that carry content (`prompt`, `content`, `text`, `body`, ...) are replaced by `[redacted]`; keys that look like
  credentials (`password`, `token`, `api_key`, `*_secret`, ...) by `***`.
- Every string in a log record (the message, the exception text and all fields, also inside nested lists and
  dictionaries) is scrubbed, including messages written by libraries. Exception text is rendered without the values of
  local variables.
- Scrubbed: credentials inside URLs (`scheme://user:pass@host` becomes `scheme://***@host`, also when the password
  contains `@`); `name=value`, `name: value` and `"name": "value"` where the name contains `token`, `secret`,
  `password`, `passwd`, `pwd`, `key`, `sig`, `signature`, `credential` or `auth` (query strings and headers such as
  `?access_token=`, `X-Api-Key:`, `client_secret=`); `Authorization: Basic|Bearer|Digest ...`; and the exact values of
  secrets loaded from `BOMAGENT_*_FILE` files, of `BOMAGENT_*` environment variables with such names, and the password
  part of URL settings (only values of 8 or more characters; mode, policy, host and path settings are not registered).

The logging handler is added to the root logger without removing handlers installed by others.

Scrubbing is a safety net, not a licence to log secrets. A secret that is not registered (see above) and has no
recognisable shape (for example a bare password in a sentence) cannot be found. If you spot one in a log, rotate it
(see `tls-and-secrets.md`) and tell us.

## Shipping to a collector
Pick one; all keep the local rotation.
1. Docker log driver on the host: set `"log-driver": "fluentd"`, `"syslog"` or `"gelf"` in `/etc/docker/daemon.json`
   (or per service in a compose override) and restart Docker. Check on your Docker version whether `docker compose logs`
   still works with that driver (not verified here).
2. An agent on the host reading `/var/lib/docker/containers/*/*-json.log` (Promtail, Filebeat, Fluent Bit, the OTel
   Collector `filelog` receiver). Parse each line as JSON; the container name identifies the service.
3. Forward from the collector only what policy allows: lines contain tenant identifiers and request paths but no
   document content.

## Verified by
Not yet verified on a running installation (no Docker host available). The JSON form and the scrubbing are covered by
`packages/py/platform-common/tests/test_logging.py`; the rotation options by `tests/deploy/test_onprem_compose.py`.
