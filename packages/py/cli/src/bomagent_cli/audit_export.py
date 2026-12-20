"""``bomagent-ops audit-export``: tenant audit events as JSON lines or RFC 5424 syslog (ONP-14).

The command is a pull for the customer's SIEM collector: it writes to a file or stdout and
sends nothing over the network. Events are read per organisation inside
:func:`tenant_transaction` with the application role, so RLS decides what is visible (there is
no export-specific policy, grant or BYPASSRLS). Organisations are listed with the platform
role, which may read ``tenancy.tenants`` (policy ``platform_tenants_read``).

Only stored ``audit.events`` columns are exported; ``before`` / ``after`` (diffs that can hold
customer data) are not. The state file ``{tenant_id: last_seq}`` is replaced atomically, and
only after the events it covers were written and flushed, so a crash re-exports (duplicates,
identified by ``tenant_id`` + ``seq``) instead of losing events.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import socket
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, TextIO

import typer
from sqlalchemy import text

from bomagent_common.config import ServiceSettings
from bomagent_common.db import make_engine, platform_transaction, tenant_transaction

#: facility 13 (log audit) * 8 + severity 6 (informational) = 110, RFC 5424 version 1
SYSLOG_PREFIX = "<110>1 "
#: private enterprise number reserved for documentation (RFC 5612), see the runbook
_SD_ID = "bomagent@32473"
_BATCH = 1000

_SELECT = text(
    """
    SELECT id, tenant_id, seq, occurred_at, actor_type, actor_id, action, object_type,
           object_id, host(source_ip) AS source_ip, request_id, trace_id, prev_hash, hash
      FROM audit.events
     WHERE tenant_id = :tenant  -- defence in depth, RLS already restricts to this tenant
       AND ((CAST(:after AS bigint) IS NOT NULL AND seq > :after)
            OR (CAST(:after AS bigint) IS NULL
                AND (CAST(:since AS timestamptz) IS NULL OR occurred_at >= :since)))
     ORDER BY seq
     LIMIT :lim
    """
)
_TENANTS = text("SELECT id FROM tenancy.tenants ORDER BY id")


class EventSource(Protocol):
    async def tenants(self) -> list[uuid.UUID]: ...

    async def events(
        self, tenant: uuid.UUID, after_seq: int | None, since: datetime | None, limit: int
    ) -> list[dict[str, Any]]: ...


class DbSource:
    """Reads through the database roles; both engines are created by :meth:`open`."""

    def __init__(self, app_url: str, platform_url: str | None) -> None:
        self._app = make_engine(app_url, pool_size=1)
        self._platform = make_engine(platform_url, pool_size=1) if platform_url else None

    async def close(self) -> None:
        await self._app.dispose()
        if self._platform is not None:
            await self._platform.dispose()

    async def tenants(self) -> list[uuid.UUID]:
        if self._platform is None:
            raise RuntimeError("platform database not configured")
        async with platform_transaction(self._platform) as conn:
            return [row.id for row in await conn.execute(_TENANTS)]

    async def events(
        self, tenant: uuid.UUID, after_seq: int | None, since: datetime | None, limit: int
    ) -> list[dict[str, Any]]:
        async with tenant_transaction(self._app, tenant) as conn:
            result = await conn.execute(
                _SELECT, {"tenant": tenant, "after": after_seq, "since": since, "lim": limit}
            )
            return [_record(row._mapping) for row in result]


def _record(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "tenant_id": str(row["tenant_id"]),
        "seq": int(row["seq"]),
        "occurred_at": row["occurred_at"].isoformat(),
        "actor_type": row["actor_type"],
        "actor_id": row["actor_id"],
        "action": row["action"],
        "object_type": row["object_type"],
        "object_id": row["object_id"],
        "source_ip": row["source_ip"],
        "request_id": row["request_id"],
        "trace_id": row["trace_id"],
        "prev_hash": row["prev_hash"],
        "hash": row["hash"],
    }


def format_jsonl(event: dict[str, Any]) -> str:
    return json.dumps(event, ensure_ascii=False, separators=(",", ":"))


def _sd_value(value: object) -> str:
    """RFC 5424 section 6.3.3: escape ``"``, ``\\`` and ``]``; line breaks become spaces."""
    cleaned = re.sub(r"[\r\n]", " ", str(value))
    return re.sub(r'(["\\\]])', r"\\\1", cleaned)


def _hostname() -> str:
    name = socket.gethostname()
    return name if re.fullmatch(r"[\x21-\x7e]{1,255}", name) else "-"


def format_syslog(event: dict[str, Any], hostname: str | None = None) -> str:
    stamp = (
        datetime.fromisoformat(event["occurred_at"])
        .astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )
    sd = (
        f'[{_SD_ID} tenant="{_sd_value(event["tenant_id"])}" seq="{_sd_value(event["seq"])}"'
        f' action="{_sd_value(event["action"])}"]'
    )
    host = hostname if hostname is not None else _hostname()
    return f"{SYSLOG_PREFIX}{stamp} {host} bomagent - audit {sd} {format_jsonl(event)}"


class StateFileError(Exception):
    """The state file is unreadable or malformed; the message names the problem, never content."""


def _load_state(path: Path) -> dict[str, int]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise StateFileError(f"state file {path} is not readable JSON") from None
    if not isinstance(raw, dict):
        raise StateFileError(f"state file {path} must be a JSON object of tenant -> last seq")
    for key, value in raw.items():
        if type(value) is not int or value < 0:  # bool is an int subclass: reject it too
            raise StateFileError(
                f"state file {path}: value for {key!r} is not a non-negative integer"
            )
    return {str(k): v for k, v in raw.items()}


def _save_state(path: Path, state: dict[str, int]) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with open(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(state, sort_keys=True, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)  # a leftover temp file from a crash may have had other bits
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()


def _flush(out: TextIO) -> None:
    out.flush()
    with contextlib.suppress(OSError, ValueError, AttributeError):  # stdout without a descriptor
        os.fsync(out.fileno())


async def export_events(
    source: EventSource,
    state_path: Path,
    out: TextIO,
    *,
    fmt: Literal["jsonl", "syslog"],
    since: datetime | None,
    orgs: list[uuid.UUID] | None,
) -> int:
    """Write new events of every (selected) organisation to ``out``; returns the count."""
    state = _load_state(state_path)
    render = format_jsonl if fmt == "jsonl" else format_syslog
    tenants = orgs if orgs else await source.tenants()
    total = 0
    for tenant in tenants:
        after = state.get(str(tenant))
        use_since = since
        while True:
            rows = await source.events(tenant, after, use_since if after is None else None, _BATCH)
            if not rows:
                break
            for row in rows:
                out.write(render(row) + "\n")
            _flush(out)  # the state moves only once the events are out
            after = rows[-1]["seq"]
            state[str(tenant)] = after
            _save_state(state_path, state)
            total += len(rows)
            use_since = None
            if len(rows) < _BATCH:
                break
    return total


def _fail(message: str, code: int = 2) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(code)


def audit_export(
    state: Annotated[Path, typer.Option("--state", help="JSON file {tenant_id: last_seq}")],
    since: Annotated[
        str | None,
        typer.Option("--since", help="ISO 8601 time; used for organisations without state"),
    ] = None,
    fmt: Annotated[str, typer.Option("--format", help="jsonl or syslog (RFC 5424)")] = "jsonl",
    output: Annotated[
        str, typer.Option("--output", help="file to append to, or - for stdout")
    ] = "-",
    org: Annotated[
        list[str] | None, typer.Option("--org", help="organisation id; repeat; default all")
    ] = None,
) -> None:
    """Export audit events for a SIEM (JSON lines or RFC 5424 syslog) to a file or stdout.

    Read-only, per organisation under RLS; writes nothing to the network. Run it from cron or
    a systemd timer; the state file makes each run export only new events.
    """
    if fmt not in ("jsonl", "syslog"):
        raise _fail(f"--format must be jsonl or syslog, not {fmt!r}")
    since_dt: datetime | None = None
    if since is not None:
        try:
            since_dt = datetime.fromisoformat(since)
        except ValueError:
            raise _fail("--since must be an ISO 8601 time, e.g. 2026-12-01T00:00:00Z") from None
        if since_dt.tzinfo is None:
            since_dt = since_dt.replace(tzinfo=UTC)
    try:
        orgs = [uuid.UUID(value) for value in org] if org else None
    except ValueError:
        raise _fail("--org must be an organisation UUID") from None
    try:
        settings = ServiceSettings()
        app_url, platform_url = settings.database_url, settings.platform_database_url
    except Exception as exc:
        raise _fail(f"settings: {type(exc).__name__}", 1) from None
    if not app_url:
        raise _fail("BOMAGENT_DATABASE_URL (or the database host/password settings) is required")
    if orgs is None and not platform_url:
        raise _fail("BOMAGENT_PLATFORM_DATABASE_URL is required to list organisations (or --org)")
    kind: Literal["jsonl", "syslog"] = "syslog" if fmt == "syslog" else "jsonl"
    try:
        count = asyncio.run(_run(app_url, platform_url, state, output, kind, since_dt, orgs))
    except StateFileError as exc:
        raise _fail(str(exc), 1) from None
    except Exception as exc:  # the message may contain a connection string
        raise _fail(f"audit-export failed: {type(exc).__name__}", 1) from None
    typer.echo(f"exported {count} events", err=True)


async def _run(
    app_url: str,
    platform_url: str | None,
    state: Path,
    output: str,
    fmt: Literal["jsonl", "syslog"],
    since: datetime | None,
    orgs: list[uuid.UUID] | None,
) -> int:
    source = DbSource(app_url, platform_url)
    try:
        if output == "-":
            return await export_events(source, state, sys.stdout, fmt=fmt, since=since, orgs=orgs)
        fd = os.open(output, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with open(fd, "a", encoding="utf-8", newline="\n") as handle:  # noqa: ASYNC230 - one local file
            return await export_events(source, state, handle, fmt=fmt, since=since, orgs=orgs)
    finally:
        await source.close()
