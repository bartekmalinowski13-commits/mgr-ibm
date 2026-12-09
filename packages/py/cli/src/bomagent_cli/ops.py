"""``bomagent-ops``: read-only, local operator helpers (OPS-03, ONP-11).

No cloud access. ``env``, ``queries`` and ``airgap-check`` touch no database: they print
information a human then uses through the normal, audited paths. ``bundle`` opens one
read-only transaction with the platform role and reads counts and versions only. Mutating
tools (requeue, purge) are deliberately absent until they can run inside the tenant context
(RLS) with an audit event.

bomagent-ops env                  BOMAGENT_* settings of this shell, secrets hidden
bomagent-ops queries [NAME]       read-only SQL for stuck outbox / dead queue messages
bomagent-ops bundle --out ZIP     diagnostic bundle for a support ticket (no customer data)
bomagent-ops airgap-check         every outbound destination: private / public / unset
"""

from __future__ import annotations

import json
import os
import platform
import re
import urllib.error
import urllib.request
import zipfile
from importlib import metadata
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import SplitResult, urlsplit, urlunsplit

import typer
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.exc import ProgrammingError

import bomagent_migrations
from bomagent_common.config import ServiceSettings
from bomagent_llm.eu_guard import is_private_endpoint

app = typer.Typer(no_args_is_help=True, add_completion=False, help="BOM Agent operator helpers")

_SECRET_MARKERS = ("KEY", "SECRET", "PASSWORD", "TOKEN", "URL")

_TENANT_NOTE = (
    "-- RLS applies: run inside one tenant, e.g.\n"
    "--   BEGIN; SELECT set_config('app.tenant_id', '<tenant uuid>', true); <query>; COMMIT;\n"
)

#: name -> (description, SQL). Every statement is a plain SELECT.
QUERIES: dict[str, tuple[str, str]] = {
    "outbox-pending": (
        "outbox rows not yet sent and not dead, oldest first",
        "SELECT id, queue, attempts, last_error, created_at FROM app.outbox\n"
        " WHERE sent_at IS NULL AND dead_at IS NULL ORDER BY created_at LIMIT 100;",
    ),
    "outbox-dead": (
        "outbox rows that exhausted their delivery attempts",
        "SELECT id, queue, attempts, last_error, created_at, dead_at FROM app.outbox\n"
        " WHERE dead_at IS NOT NULL ORDER BY dead_at DESC LIMIT 100;",
    ),
    "queue-dead": (
        "Postgres-queue messages that were dead-lettered",
        "SELECT id, queue, receive_count, enqueued_at, dead_at FROM app.queue_messages\n"
        " WHERE dead_at IS NOT NULL ORDER BY dead_at DESC LIMIT 100;",
    ),
}


def redact(name: str, value: str) -> str:
    return "<set, hidden>" if any(m in name.upper() for m in _SECRET_MARKERS) else value


@app.command()
def env() -> None:
    """Print BOMAGENT_* variables of this shell (secret-like values are hidden)."""
    for name in sorted(os.environ):
        if name.startswith("BOMAGENT_"):
            typer.echo(f"{name}={redact(name, os.environ[name])}")


@app.command()
def queries(name: Annotated[str | None, typer.Argument()] = None) -> None:
    """List the read-only SQL helpers, or print one."""
    if name is None:
        for key, (description, _) in QUERIES.items():
            typer.echo(f"{key:<16} {description}")
        return
    if name not in QUERIES:
        typer.echo(f"unknown query {name!r}; choose from: {', '.join(QUERIES)}", err=True)
        raise typer.Exit(2)
    typer.echo(_TENANT_NOTE + QUERIES[name][1])


# ---------------------------------------------------------------- support bundle (ONP-11)

#: Variable names whose value is never written to a bundle. Matching is by substring, so
#: when in doubt a variable is hidden: a bundle goes to a third party.
_BUNDLE_SECRET_MARKERS = (
    "PASSWORD",
    "PASSWD",
    "KEY",
    "SECRET",
    "TOKEN",
    "CREDENTIAL",
    "DSN",
    "SALT",
    "PRIVATE",
    "SIGNING",
    "USERNAME",
    "EMAIL",
    "SENDER",
    "TENANT",
)
REDACTED = "<redacted>"
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")
_WORD = re.compile(r"^[A-Za-z][A-Za-z_-]{0,30}$")  # booleans, enums, log levels
_HOSTNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")
_IDENTIFIER_PACKAGES = ("sqlalchemy", "alembic", "pydantic", "fastapi", "psycopg", "typer")
_NETWORK_TIMEOUT_S = 5


def _strip_url(value: str) -> str:
    """Host, port and path of a URL; userinfo and query (may carry a password) are removed."""
    try:
        parts = urlsplit(value)
        host = parts.netloc.rpartition("@")[2]
        has_userinfo = "@" in parts.netloc
    except ValueError:
        return REDACTED
    netloc = f"{REDACTED}@{host}" if has_userinfo else host
    query = "<query redacted>" if parts.query else ""
    return urlunsplit(SplitResult(parts.scheme, netloc, parts.path, "", "")) + (
        f"?{query}" if query else ""
    )


def scrub_value(name: str, value: str) -> str:
    """The value of a setting as it may appear in a support bundle (allowlist mindset)."""
    upper = name.upper()
    if upper.endswith("_FILE"):  # a path is not a secret; the content is never read
        return value
    if any(marker in upper for marker in _BUNDLE_SECRET_MARKERS):
        return REDACTED
    if "://" in value:
        return _strip_url(value)
    if _NUMBER.match(value) or _WORD.match(value):
        return value
    if upper.endswith(("_HOST", "_HOSTS")) and _HOSTNAME.match(value):
        return value
    return REDACTED


def _scrub_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _scrub_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_json(v) for v in value]
    if isinstance(value, str):
        return scrub_value("", value)
    return value if isinstance(value, bool | int | float) or value is None else REDACTED


def _versions() -> dict[str, Any]:
    packages: dict[str, str] = {}
    for dist in metadata.distributions():
        name = dist.metadata["Name"] or ""
        if name.lower().startswith("bomagent") or name.lower() in _IDENTIFIER_PACKAGES:
            packages[name.lower()] = dist.version
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "packages": dict(sorted(packages.items())),
    }


def _settings() -> dict[str, str]:
    return {
        name: scrub_value(name, os.environ[name])
        for name in sorted(os.environ)
        if name.startswith("BOMAGENT_")
    }


def _alembic_head() -> str | None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(bomagent_migrations.__file__).parent))
    return ScriptDirectory.from_config(cfg).get_current_head()


_DB_QUEUES_SQL = (
    "SELECT queue, count(*) AS messages,"
    " count(*) FILTER (WHERE dead_at IS NOT NULL) AS dead,"
    " floor(extract(epoch FROM now() - min(enqueued_at)))::bigint AS oldest_age_s"
    " FROM app.queue_messages GROUP BY queue ORDER BY queue"
)


def _alembic_current(conn: Connection) -> str | None:
    """The revision in the database, or ``unreadable``: the platform role has no SELECT on
    ``public.alembic_version`` (owned by the migrator), so this is expected with a least-privilege
    login; give ``BOMAGENT_PLATFORM_DATABASE_URL`` a role that may read it to get the value."""
    try:
        with conn.begin_nested():
            return conn.execute(text("SELECT version_num FROM public.alembic_version")).scalar()
    except ProgrammingError:
        return "unreadable"


def _database() -> dict[str, Any]:
    """Versions and queue depth, nothing else; only the exception type is reported on failure."""
    try:
        url = ServiceSettings().platform_database_url
    except Exception as exc:
        return {"status": "error", "error": f"settings: {type(exc).__name__}"}
    if not url:
        return {"status": "not-configured", "alembic_head": _alembic_head()}
    result: dict[str, Any] = {"status": "ok", "alembic_head": _alembic_head()}
    try:
        engine = create_engine(url, connect_args={"connect_timeout": _NETWORK_TIMEOUT_S})
        try:
            with engine.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                result["alembic_current"] = _alembic_current(conn)
                result["postgresql"] = conn.execute(text("SHOW server_version")).scalar()
                result["pgvector"] = conn.execute(
                    text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
                ).scalar()
                result["queues"] = [
                    {
                        "queue": row.queue,
                        "messages": row.messages,
                        "dead": row.dead,
                        "oldest_age_s": row.oldest_age_s,
                    }
                    for row in conn.execute(text(_DB_QUEUES_SQL))
                ]
        finally:
            engine.dispose()
    except Exception as exc:  # the message may contain the connection string
        return {
            "status": "error",
            "error": type(exc).__name__,
            "alembic_head": result["alembic_head"],
        }
    return result


def _readyz(url: str | None) -> dict[str, Any]:
    if not url:
        return {"status": "not-requested"}
    target = url.rstrip("/") + "/readyz"
    if urlsplit(target).scheme not in {"http", "https"}:
        return {"status": "error", "error": "unsupported URL scheme"}
    try:
        with urllib.request.urlopen(target, timeout=_NETWORK_TIMEOUT_S) as response:  # noqa: S310
            code, raw = response.status, response.read(65536)
    except urllib.error.HTTPError as exc:
        code, raw = exc.code, exc.read(65536)
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__}
    try:
        body: Any = _scrub_json(json.loads(raw))
    except ValueError:
        body = None
    return {"status": "ok", "http_status": code, "body": body}


@app.command()
def bundle(
    out: Annotated[Path, typer.Option("--out", help="zip file to write")],
    url: Annotated[
        str | None, typer.Option("--url", help="base URL of the API; adds its /readyz answer")
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="overwrite an existing file")] = False,
) -> None:
    """Write a diagnostic zip for a support ticket: versions, settings, DB state, /readyz.

    Contains no tenant ids, project or file names, BOM content, user e-mails or secrets:
    setting values are redacted unless clearly harmless, the database part is counts and
    versions only.
    """
    if out.exists() and not force:
        typer.echo(f"{out} exists; use --force to overwrite", err=True)
        raise typer.Exit(2)
    files = {
        "versions.json": _versions(),
        "settings.json": _settings(),
        "database.json": _database(),
        "readyz.json": _readyz(url),
    }
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, json.dumps(content, indent=2, sort_keys=True) + "\n")
    typer.echo(f"wrote {out} ({', '.join(files)})")


# ---------------------------------------------------------------- air-gap check (ONP-11)

#: label -> (environment variable, scheme to assume for a bare host/address)
_DESTINATIONS: tuple[tuple[str, str, str], ...] = (
    ("llm-gateway", "BOMAGENT_LLM_GATEWAY_URL", ""),
    ("otlp", "BOMAGENT_OTEL_EXPORTER_OTLP_ENDPOINT", ""),
    ("s3", "BOMAGENT_S3_ENDPOINT_URL", ""),
    ("aws", "BOMAGENT_AWS_ENDPOINT_URL", ""),
    ("oidc-issuer", "BOMAGENT_OIDC_ISSUER", ""),
    ("oidc-jwks", "BOMAGENT_OIDC_JWKS_URL", ""),
    ("oidc-userinfo", "BOMAGENT_OIDC_USERINFO_URL", ""),
    ("supabase", "BOMAGENT_SUPABASE_URL", ""),
    ("smtp", "BOMAGENT_SMTP_HOST", "smtp://"),
    ("clamd", "BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", "tcp://"),
    ("anchor", "BOMAGENT_AUDIT_ANCHOR_ENDPOINT_URL", ""),
)


def _env_value(var: str) -> str | None:
    """The variable, or the first line of the file named by ``<var>_FILE`` (like the services)."""
    value = os.environ.get(var)
    if value is None and (path := os.environ.get(f"{var}_FILE")):
        try:
            value = Path(path).read_text(encoding="utf-8").splitlines()[0]
        except (OSError, UnicodeDecodeError, IndexError):
            value = None
    return value.strip() if value and value.strip() else None


def classify_destination(value: str | None, scheme: str, allowed: list[str]) -> tuple[str, str]:
    """``(private|public|unset, shown destination)``; the shown part never has credentials."""
    if value is None:
        return "unset", "-"
    if "://" not in value:
        value = scheme + value
    if value.startswith("unix:"):
        return "private", value
    return ("private" if is_private_endpoint(value, allowed) else "public"), _strip_url(value)


@app.command("airgap-check")
def airgap_check(
    strict: Annotated[
        bool, typer.Option("--strict", help="exit 1 if any destination is public")
    ] = False,
) -> None:
    """List every configured outbound destination as private, public or unset.

    ``BOMAGENT_EGRESS_ALLOWED_HOSTS`` (comma separated; ``.suffix`` or exact host) marks
    additional hosts as inside the customer's network, exactly as the API does.
    """
    allowed = [h for h in os.environ.get("BOMAGENT_EGRESS_ALLOWED_HOSTS", "").split(",") if h]
    rows = [
        (label, *classify_destination(_env_value(var), scheme, allowed))
        for label, var, scheme in _DESTINATIONS
    ]
    width = max(len(label) for label, _, _ in rows)
    shown = max(len(dest) for _, _, dest in rows)
    for label, status, dest in rows:
        typer.echo(f"{label:<{width}}  {dest:<{shown}}  {status}")
    if not os.environ.get("BOMAGENT_OBJECT_STORE_DIR") and _env_value(_DESTINATIONS[2][1]) is None:
        typer.echo(
            "note: no S3 endpoint and no BOMAGENT_OBJECT_STORE_DIR: objects would go to AWS S3",
            err=True,
        )
    public = [label for label, status, _ in rows if status == "public"]
    if strict and public:
        typer.echo(f"public destinations: {', '.join(public)}", err=True)
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
