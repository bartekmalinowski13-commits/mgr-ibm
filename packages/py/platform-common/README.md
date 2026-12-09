# bomagent-platform-common (`bomagent_common`)

**Responsibility:** cross-cutting runtime concerns shared by every service. No domain logic.

## Public interface
| Module | What |
|---|---|
| `tenancy` | `TenantContext` (tenant, actor, roles), `tenant_scope()`, `require_tenant()` - no "all tenants" fallback |
| `db` | `make_engine()` (psycopg 3, `hide_parameters`; URLs composed by `ServiceSettings` use `sslmode=verify-full` with `BOMAGENT_DB_SSL_ROOT_CERT`, the RDS CA bundle path, else `sslmode=require`), `tenant_transaction()` sets `app.tenant_id` via `set_config(..., true)`; `platform_transaction()`; `ping()` |
| `audit` | `emit_audit()` inside the data transaction; `verify_chain()` (+ external anchors), `chain_head()` for the Object Lock export (ADR-0011) |
| `messaging` | `Message` envelope with `tenant_id` + W3C trace carrier; `SqsQueue` (AWS), `PostgresQueue` (Supabase pilot: `app.queue_messages`, migration 0013 - producer engine = app role inserting in the message's tenant, consumer engine = platform role; visibility timeout, receive count, `dead_at` after `max_receive_count` receives, `FOR UPDATE SKIP LOCKED`, long polling by re-query, `dead_letter_count()`/`purge_dead()`), `InMemoryQueue`; `process_one()`/`consume_forever()` restore tenant + trace context, ack only on success, poison messages are dead-lettered; a cancelled handler (shutdown) releases its message (`Queue.release`, after `release_delay_s`) and `RetryLaterError` releases it after the handler's delay instead of the visibility timeout (hand-backs do not count towards dead-lettering where the backend allows); `heartbeat_s`/`extend_s` keep a running handler's message invisible (`Queue.extend`); `stop_consumer()` cancels after a grace period |
| `shutdown` | `ShutdownSignal` (`app.state.shutdown`, set by every `create_service_app`), `GracefulServer`/`serve()` for the container entrypoints: SIGTERM ends long-lived responses (run SSE) and runs registered callbacks (consumers stop claiming) before uvicorn waits for open connections, bounded by `BOMAGENT_SHUTDOWN_GRACE_S` (15 s) |
| `storage` | `tenant_key()` (`tenants/{id}/...`, traversal-safe); `S3ObjectStore`/`InMemoryObjectStore` refuse keys outside the active tenant's prefix; `make_object_store(settings, bucket)` builds AWS S3 by default or an S3-compatible store (Supabase Storage) from `BOMAGENT_S3_ENDPOINT_URL`, `BOMAGENT_S3_REGION`, `BOMAGENT_S3_FORCE_PATH_STYLE` (credentials from the standard `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`; optional CRC checksums off for non-AWS endpoints) |
| `fs_storage` | `FileObjectStore`: objects in a directory (`<BOMAGENT_OBJECT_STORE_DIR>/<bucket>/tenants/...`) for single-host installs without S3/MinIO. `make_object_store` picks it when `BOMAGENT_OBJECT_STORE_DIR` is set (it wins over the S3 settings). Same tenant-prefix check as the S3 store; keys with `..`, absolute paths, backslashes or NUL are refused and every path component is opened with `O_NOFOLLOW` relative to its parent directory, so symlinks cannot lead out of the bucket directory. Atomic writes (temp file + `os.replace`), files `0o600`, directories `0o700`. `presign_*` raise `PresignUnsupportedError`: org export download links need an S3-compatible store until an API-served download exists (the API answers `501` problem+json `download-links-unsupported`). The directory must be a persistent volume. |
| `logging` | structlog JSON; drops content-like keys (`prompt`, `content`, ...), masks secrets, adds `trace_id`/`tenant_id`. `configure_logging` routes the root logger through structlog's `ProcessorFormatter`, so every stdlib logger (uvicorn, uvicorn.access, sqlalchemy, httpx, alembic, litellm) emits one JSON object per line (`timestamp`, `level`, `logger`, `event`, `service`); `json=False` keeps the console renderer. Exceptions are rendered without frame locals and `scrub_text(text)` masks URL userinfo (`***@`), `password/passwd/pwd/secret/token/api_key/apikey=<value>`, `Bearer <token>` and every value passed to `register_secret(value)` (min length 8; `secret_files` registers each `*_FILE` value it loads). Applied to `event`, `exception` and `stack`. Runbook: `docs/platform/runbooks/onprem/logging.md` |
| `telemetry` | OTel tracer provider (OTLP/HTTP), FastAPI/SQLAlchemy/httpx instrumentation (`make_engine` traces every engine, best effort: the SQLAlchemy instrumentation is pinned because a private API is used, and a failure logs one warning; `outbox.deliver` is a PRODUCER span) |
| `prometheus`, `queue_stats` | `GET /metrics` support (T-33): `PrometheusReader` renders the OTel metrics in the Prometheus text format without a new dependency and never exports the `tenant` label (points that become identical are merged) and exports only `bomagent_*` families (no third-party instruments). An empty `BOMAGENT_METRICS_TOKEN` (or empty `_FILE`) while metrics are enabled fails at settings load. `BOMAGENT_METRICS_ENABLED` (default `false`) switches the route on in the API (and all-in-one); `BOMAGENT_METRICS_TOKEN` (`_FILE` supported) makes it require `Authorization: Bearer`, compared in constant time. New instruments: `bomagent_llm_call_duration_s{model}` (timing around the gateway request only; retries and back-off included) and `bomagent_queue_messages{queue,state}` (observable gauge; `set_queue_depth()` fed by the leader's maintenance sweep, values exported for 3x the sweep interval only and cleared when leadership is lost or the read fails from `QUEUE_DEPTH_SQL`/`read_queue_depth()`, platform role, no tenant label). Example alert rules: `deploy/onprem/prometheus/alerts.yaml` |
| `request_origin` | the request's source address for audit events (`source_ip_scope`, `minimise_ip`); `BOMAGENT_AUDIT_IP_MODE` = `full` (default) / `truncated` (IPv4 /24, IPv6 /48, IPv4-mapped IPv6 as IPv4) / `off` (store none); minimised before the event is hashed, so `verify_chain()` stays valid; invalid addresses are stored as `NULL`; per-IP rate limiting reads the full address separately and never stores it. Note: `docs/platform/SECURITY.md` is not yet updated (spec change pending) |
| `outbox` | transactional outbox: `enqueue()`, `deliver()` (SKIP LOCKED; after `MAX_ATTEMPTS`=10 failures a row gets `dead_at` and is no longer retried, `outbox_message_dead` is logged), `cleanup_sent()` (default retention 7 days) |
| `problems` | RFC 9457 `application/problem+json` handlers (incl. a catch-all 500 `internal`, with optional `error_headers`), `ProblemError` |
| `config`, `secret_files` | `ServiceSettings` (env prefix `BOMAGENT_`), inherited by every service's settings; see "Secrets from files" below |
| `health`, `service` | `/healthz`, `/readyz`; `create_service_app()` used by all four services |

## Secrets from files
Every text setting `x` can be supplied as `BOMAGENT_X_FILE=/run/secrets/x` (Docker/Podman secrets) instead of `BOMAGENT_X`.
The value is the file content with one trailing newline removed. Precedence: init kwargs > environment > file > default.
Setting both `BOMAGENT_X` and `BOMAGENT_X_FILE` is an error, as is an unreadable file (the message names the variable and
the path, never the content). Subclasses of `ServiceSettings` (API, all-in-one, workers) inherit this.

Outside `BOMAGENT_ENVIRONMENT` `local`/`test`, settings ending in `password`, `_key`, `secret` or `token` and the password
inside any `*_url` setting must not be one of `KNOWN_DEFAULT_SECRETS` (the placeholders of the local compose stack,
`changeme`, `postgres`, ...): startup fails with `<field> uses a well-known default value`. Validation errors never echo
input values (`hide_input_in_errors`).

## Testing
```bash
uv run pytest packages/py/platform-common           # unit + integration (needs Postgres)
uv run pytest -m isolation                          # cross-tenant suite
```
Database fixtures: `packages/py/testing/README.md`.
