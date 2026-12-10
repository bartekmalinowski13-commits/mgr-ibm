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
bomagent-ops check                validate an install: settings, database, store, clamd, egress
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import platform
import re
import socket
import urllib.error
import urllib.request
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from importlib import metadata
from importlib.metadata import entry_points
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import typer
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.exc import ProgrammingError

import bomagent_migrations
from bomagent_cli.audit_export import audit_export
from bomagent_common.config import ServiceSettings
from bomagent_common.queue_stats import QUEUE_DEPTH_SQL
from bomagent_common.storage import make_object_store
from bomagent_llm.catalog import load_catalog
from bomagent_llm.eu_guard import check_local_only, is_private_endpoint

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="BOM Agent operator helpers",
    pretty_exceptions_show_locals=False,  # frame locals can hold secrets (URLs, passwords)
)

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


app.command("audit-export")(audit_export)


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

#: Deny by default: a setting's value appears in a bundle only when its name is listed here
#: (non-secret by construction: modes, switches, numbers, regions, host/port, local paths) or
#: when it is a URL, which is reduced to ``scheme://host[:port]``. Everything else, including
#: every unknown or future variable, becomes ``<redacted>``; a bundle goes to a third party.
_BUNDLE_PLAIN_SETTINGS = frozenset(
    f"BOMAGENT_{name}"
    for name in [
        "ENVIRONMENT",
        "SERVICE_NAME",
        "ROLE",
        "LOG_LEVEL",
        "LOG_JSON",
        "AUTH_MODE",
        "QUEUE_BACKEND",
        "QUEUE_NAME",
        "QUEUE_POLL_INTERVAL_S",
        "QUEUE_WAIT_SECONDS",
        "EGRESS_POLICY",
        "AUDIT_IP_MODE",
        "START_WORKERS",
        "USE_DOCLING",
        "ALLOW_FAKE_LLM",
        "DB_POOL_SIZE",
        "DATABASE_HOST",
        "DATABASE_PORT",
        "DATABASE_NAME",
        "AWS_REGION",
        "S3_REGION",
        "S3_FORCE_PATH_STYLE",
        "OTEL_CONSOLE_EXPORTER",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_IMPLICIT_TLS",
        "OBJECT_STORE_DIR",
        "AUDIT_ANCHOR_DIR",
        "OIDC_ALGORITHMS",
        "SSO_MAX_AUTH_AGE_S",
        "RUN_TRACE_MAX_BYTES",
        "DEAD_LETTER_RETENTION_S",
    ]
)
#: names that stay hidden even when the value is a URL
_BUNDLE_SECRET_MARKERS = (
    "PASSWORD",
    "PASSWD",
    "PASS",
    "PWD",
    "PW",
    "KEY",
    "SECRET",
    "TOKEN",
    "CREDENTIAL",
    "AUTH",
    "DSN",
    "SALT",
    "PEPPER",
    "PRIVATE",
    "SIGNING",
    "COOKIE",
    "SESSION",
    "BEARER",
    "CERT",
    "USERNAME",
    "EMAIL",
    "SENDER",
    "TENANT",
)
REDACTED = "<redacted>"
_PLAIN_VALUE = re.compile(r"^[A-Za-z0-9._/:, -]{0,200}$")
#: answers of /readyz that are status words, not data
_READYZ_WORDS = frozenset(
    {"ok", "ready", "up", "down", "fail", "failed", "error", "degraded", "unavailable", "none"}
)
_PACKAGES_OF_INTEREST = ("sqlalchemy", "alembic", "pydantic", "fastapi", "psycopg", "typer")
_NETWORK_TIMEOUT_S = 5


def _origin(value: str) -> str:
    """``scheme://host[:port]`` of a URL: no userinfo, path, query or fragment."""
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return REDACTED
    if not parts.scheme or not host:
        return REDACTED
    host = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "")


def scrub_value(name: str, value: str) -> str:
    """The value of a setting as it may appear in a support bundle (deny by default)."""
    upper = name.upper()
    if upper.endswith("_FILE"):  # a path is not a secret; the content is never read
        return value
    if upper in _BUNDLE_PLAIN_SETTINGS:
        return value if _PLAIN_VALUE.match(value) else REDACTED
    if any(marker in upper for marker in _BUNDLE_SECRET_MARKERS):
        return REDACTED
    if "://" in value:
        return _origin(value)
    return REDACTED


def _scrub_json(value: Any) -> Any:
    """``/readyz`` body: booleans, numbers and status words survive, nothing else."""
    if isinstance(value, dict):
        return {str(k): _scrub_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_json(v) for v in value]
    if isinstance(value, str):
        return value if value.lower() in _READYZ_WORDS else REDACTED
    return value if isinstance(value, bool | int | float) or value is None else REDACTED


def _versions() -> dict[str, Any]:
    packages: dict[str, str] = {}
    for dist in metadata.distributions():
        name = dist.metadata["Name"] or ""
        if name.lower().startswith("bomagent") or name.lower() in _PACKAGES_OF_INTEREST:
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
                    for row in conn.execute(text(QUEUE_DEPTH_SQL))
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
    ("oidc-issuer", "BOMAGENT_OIDC_ISSUER", ""),
    ("oidc-jwks", "BOMAGENT_OIDC_JWKS_URL", ""),
    ("oidc-userinfo", "BOMAGENT_OIDC_USERINFO_URL", ""),
    ("supabase", "BOMAGENT_SUPABASE_URL", ""),
    ("smtp", "BOMAGENT_SMTP_HOST", "smtp://"),
    # the real name, see bomagent_ingest.scanner.ENV_CLAMD_ADDR
    ("clamd", "BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", "tcp://"),
    ("ingest-queue", "BOMAGENT_INGEST_QUEUE_URL", ""),
    ("runs-queue", "BOMAGENT_RUNS_QUEUE_URL", ""),
    ("kb-queue", "BOMAGENT_KB_QUEUE_URL", ""),
    ("worker-queue", "BOMAGENT_QUEUE_URL", ""),
)
AWS_DEFAULT = "AWS default"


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
    return ("private" if is_private_endpoint(value, allowed) else "public"), _origin(value)


def _aws_destinations(allowed: list[str]) -> list[tuple[str, str, str]]:
    """Destinations that are AWS unless an endpoint says otherwise (boto's defaults)."""
    aws_endpoint = _env_value("BOMAGENT_AWS_ENDPOINT_URL")
    rows = [("aws-endpoint", *classify_destination(aws_endpoint, "", allowed))]

    def implicit(label: str, endpoint: str | None) -> tuple[str, str, str]:
        if endpoint is not None:
            return (label, *classify_destination(endpoint, "", allowed))
        if aws_endpoint is not None:  # boto falls back to the shared endpoint
            return (label, *classify_destination(aws_endpoint, "", allowed))
        return (label, "public", AWS_DEFAULT)

    if (_env_value("BOMAGENT_QUEUE_BACKEND") or "sqs") == "postgres":
        rows.append(("queue-backend", "private", "postgres"))
    else:  # sqs (the API default) is AWS SQS
        rows.append(implicit("queue-backend", None))
    if os.environ.get("BOMAGENT_OBJECT_STORE_DIR"):
        rows.append(("s3", "private", "filesystem"))
    else:
        rows.append(implicit("s3", _env_value("BOMAGENT_S3_ENDPOINT_URL")))
    if _env_value("BOMAGENT_AUDIT_ANCHOR_BUCKET"):
        rows.append(implicit("anchor", _env_value("BOMAGENT_AUDIT_ANCHOR_ENDPOINT_URL")))
    else:
        rows.append(
            (
                "anchor",
                *classify_destination(
                    _env_value("BOMAGENT_AUDIT_ANCHOR_ENDPOINT_URL"), "", allowed
                ),
            )
        )
    return rows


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
    ] + _aws_destinations(allowed)
    width = max(len(label) for label, _, _ in rows)
    shown = max(len(dest) for _, _, dest in rows)
    for label, status, dest in rows:
        typer.echo(f"{label:<{width}}  {dest:<{shown}}  {status}")
    public = [label for label, status, _ in rows if status == "public"]
    if strict and public:
        typer.echo(f"public destinations: {', '.join(public)}", err=True)
        raise typer.Exit(1)


# ---------------------------------------------------------------- install validator (ONP-18)

Status = Literal["OK", "FAIL", "SKIP"]
_CLAMD_DEFAULT_PORT = 3310
_CLAMD_ENV = "BOMAGENT_MALWARE_SCAN_CLAMD_ADDR"  # = bomagent_ingest.scanner.ENV_CLAMD_ADDR
_MIGRATOR_ENV = "BOMAGENT_MIGRATOR_DATABASE_URL"
_MIN_SECRET_LENGTH = 4  # shorter values would mangle ordinary words in a reason


@dataclass(frozen=True)
class CheckResult:
    status: Status
    name: str
    reason: str


def _ok(name: str, reason: str) -> CheckResult:
    return CheckResult("OK", name, reason)


def _fail(name: str, reason: str) -> CheckResult:
    return CheckResult("FAIL", name, reason)


def _skip(name: str, reason: str) -> CheckResult:
    return CheckResult("SKIP", name, reason)


def _secret_values() -> set[str]:
    """Values of secret-like ``BOMAGENT_*``/``AWS_*`` variables (and of their ``*_FILE`` files,
    and the password part of URLs): whatever a reason line must never contain."""
    found: set[str] = set()
    for name, value in os.environ.items():
        if not name.startswith(("BOMAGENT_", "AWS_")):
            continue
        candidates = []
        if name.endswith("_FILE"):
            with contextlib.suppress(OSError, UnicodeDecodeError):
                candidates.append(Path(value).read_text(encoding="utf-8").strip())
        elif name not in _BUNDLE_PLAIN_SETTINGS and any(
            marker in name for marker in _BUNDLE_SECRET_MARKERS
        ):
            candidates.append(value.strip())
        for candidate in [*candidates, value]:
            if "://" in candidate:
                try:
                    password = urlsplit(candidate).password
                except ValueError:
                    password = None
                if password:
                    found.add(password)
        found.update(c for c in candidates if "://" not in c)
    return {v for v in found if len(v) >= _MIN_SECRET_LENGTH}


def _hide_secrets(text_: str) -> str:
    """Defence in depth: a reason is built from exception types and fixed words, but any
    secret the environment holds is masked before it reaches the terminal."""
    for secret in sorted(_secret_values(), key=len, reverse=True):
        text_ = text_.replace(secret, "<hidden>")
    return text_


def _base_settings() -> ServiceSettings | None:
    """The settings every service shares (``*_FILE`` secrets included); ``None`` when they do
    not load: the service package's own ``settings`` check then names the reason."""
    try:
        return ServiceSettings()
    except Exception:
        return None


def _check_llm_endpoints() -> CheckResult:
    policy = os.environ.get("BOMAGENT_EGRESS_POLICY", "eu")
    if policy != "local-only":
        return _skip("llm-endpoints", f"egress policy is {policy}")
    allowed = [h.strip() for h in os.environ.get("BOMAGENT_EGRESS_ALLOWED_HOSTS", "").split(",")]
    allowed = [h for h in allowed if h]
    catalog = load_catalog()
    gateway = _env_value("BOMAGENT_LLM_GATEWAY_URL")
    problems = check_local_only(catalog.models, {"llm_gateway_url": gateway}, allowed)
    if problems:
        return _fail("llm-endpoints", "; ".join(problems))
    enabled = sum(1 for m in catalog.models if m.enabled)
    where = "gateway private" if gateway else "no gateway configured"
    return _ok("llm-endpoints", f"{where}; {enabled} enabled model(s), all local")


def _check_database(settings: ServiceSettings | None) -> list[CheckResult]:
    if settings is None:
        return [
            _skip("database", "settings did not load"),
            _skip("migrations", "settings did not load"),
        ]
    url = settings.database_url
    if not url:
        return [
            _fail("database", "BOMAGENT_DATABASE_URL (or host and password) is not set"),
            _skip("migrations", "database not checked"),
        ]
    try:
        engine = create_engine(url, connect_args={"connect_timeout": _NETWORK_TIMEOUT_S})
        try:
            with engine.connect() as conn:
                role = conn.execute(text("SELECT current_user")).scalar()
                current = _revision(conn) if not _env_value(_MIGRATOR_ENV) else None
        finally:
            engine.dispose()
    except Exception as exc:  # the message may contain the connection string
        return [
            _fail("database", f"cannot connect with the app role ({type(exc).__name__})"),
            _skip("migrations", "database not reachable"),
        ]
    results = [_ok("database", f"reachable as role {role}")]
    if migrator := _env_value(_MIGRATOR_ENV):
        try:
            engine = create_engine(migrator, connect_args={"connect_timeout": _NETWORK_TIMEOUT_S})
            try:
                with engine.connect() as conn:
                    current = _revision(conn)
            finally:
                engine.dispose()
        except Exception as exc:
            results.append(_fail("migrations", f"cannot read the revision ({type(exc).__name__})"))
            return results
    results.append(_check_head(current))
    return results


def _revision(conn: Connection) -> str | None:
    """The revision, ``missing`` (never migrated) or ``unreadable`` (no SELECT grant)."""
    if conn.execute(text("SELECT to_regclass('public.alembic_version')")).scalar() is None:
        return "missing"
    return _alembic_current(conn)


def _check_head(current: str | None) -> CheckResult:
    head = _alembic_head()
    if current == "missing":
        return _fail("migrations", f"the database was never migrated; head is {head}")
    if current == "unreadable":
        return _skip(
            "migrations",
            f"the app role cannot read the revision; set {_MIGRATOR_ENV} to verify head {head}",
        )
    if current is None:
        return _fail("migrations", f"no migration applied; head is {head}")
    if current != head:
        return _fail("migrations", f"database is at {current}, head is {head}")
    return _ok("migrations", f"at head {head}")


async def _probe_store(store: Any, key: str) -> None:
    await store.put(key, b"bomagent-ops check", "text/plain")
    try:
        if await store.get(key) != b"bomagent-ops check":
            raise OSError("probe object read back differently")
    finally:
        await store.delete(key)


def _store_skip(settings: ServiceSettings) -> CheckResult:
    if (
        settings.s3_endpoint_url
        or settings.aws_endpoint_url
        or settings.environment
        not in (
            "local",
            "test",
        )
    ):
        return _skip("object-store", "S3 store: not probed (nothing is written to a bucket)")
    return _skip("object-store", "in-memory store (local/test)")


def _check_store_creatable(root: Path) -> CheckResult:
    """A not-yet-created store directory is healthy when the app can create it on first write
    (``mkdir -p``): the nearest existing ancestor must be a directory we can write to."""
    ancestor = root.parent
    while not ancestor.exists() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    if ancestor.is_dir() and os.access(ancestor, os.W_OK | os.X_OK):
        return _ok(
            "object-store",
            f"store directory not created yet; parent {ancestor.name or '/'} is writable",
        )
    return _fail(
        "object-store",
        f"store directory does not exist and {ancestor.name or '/'} is not a writable directory",
    )


def _check_object_store(settings: ServiceSettings | None) -> CheckResult:
    if settings is None:
        return _skip("object-store", "settings did not load")
    if not settings.object_store_dir:
        return _store_skip(settings)
    bucket = _env_value("BOMAGENT_FILES_BUCKET") or "bomagent-local-files"
    root = Path(settings.object_store_dir) / bucket
    if not root.is_dir():  # the app creates it on first write; a probe must not (owner, mode)
        return _check_store_creatable(root)
    try:
        store = make_object_store(settings, bucket, enforce_tenant=False)
        asyncio.run(_probe_store(store, f"ops-check/{uuid.uuid4().hex}.probe"))
    except OSError as exc:
        return _fail("object-store", f"cannot write ({type(exc).__name__}: {exc.strerror})")
    except Exception as exc:
        return _fail("object-store", f"cannot write ({type(exc).__name__})")
    finally:
        with contextlib.suppress(OSError):  # best effort: only an empty directory goes
            (root / "ops-check").rmdir()
    return _ok("object-store", "wrote, read and deleted a probe file")


def _clamd_ping(address: str, timeout_s: float = _NETWORK_TIMEOUT_S) -> str:
    """The reply to ``PING`` (``PONG``); raises ``ValueError`` for an unusable address."""
    unix_path = address.removeprefix("unix://") if address.startswith("unix://") else ""
    host, _, port_text = address.removeprefix("tcp://").partition(":")
    if unix_path:
        sock = socket.socket(socket.AF_UNIX)
        with contextlib.ExitStack() as stack:
            stack.callback(sock.close)
            sock.settimeout(timeout_s)
            sock.connect(unix_path)
            return _ping(sock)
    if not address.startswith("tcp://") or not host or "@" in host:
        raise ValueError("address must be tcp://host[:port] or unix:///path")
    if port_text and not (port_text.isascii() and port_text.isdigit()):
        raise ValueError("port must be a number")
    return _ping(socket.create_connection((host, int(port_text or _CLAMD_DEFAULT_PORT)), timeout_s))


def _ping(sock: socket.socket) -> str:
    with sock:
        sock.sendall(b"zPING\0")
        reply = b""
        while not reply.endswith(b"\0") and len(reply) < 64:
            chunk = sock.recv(64)
            if not chunk:
                break
            reply += chunk
    return reply.rstrip(b"\0").decode("ascii", "replace").strip()


def _check_clamd() -> CheckResult:
    address = _env_value(_CLAMD_ENV)
    if not address:
        return _skip("clamd", "not configured (only the EICAR test signature is detected)")
    try:
        reply = _clamd_ping(address)
    except ValueError as exc:  # fixed messages only (see _clamd_ping)
        return _fail("clamd", f"{_CLAMD_ENV}: {exc}")
    except (OSError, TimeoutError) as exc:
        return _fail("clamd", f"no answer from clamd ({type(exc).__name__})")
    if reply != "PONG":
        return _fail("clamd", "clamd answered PING with something other than PONG")
    return _ok("clamd", "answered PING with PONG")


ENTRY_POINT_GROUP = "bomagent.ops_checks"
ServiceCheck = Callable[[], list[CheckResult]]


def _valid(results: object) -> list[CheckResult]:
    if not isinstance(results, list) or not all(
        isinstance(r, CheckResult) and r.status in ("OK", "FAIL", "SKIP") for r in results
    ):
        raise TypeError("invalid check result")
    return results


def _service_checks() -> list[CheckResult]:
    """Checks registered by service packages (entry-point group ``bomagent.ops_checks``): the
    CLI sits below the services in the import layers, so they plug in instead of being
    imported. Run in name order; a plugin that raises (``SystemExit`` included) or returns
    something that is not a list of valid results is one FAIL naming it and the exception
    type, never the message."""
    plugins = sorted(entry_points(group=ENTRY_POINT_GROUP), key=lambda ep: ep.name)
    if not plugins:
        return [_skip("service-checks", "no service package installed")]
    results: list[CheckResult] = []
    for plugin in plugins:
        try:
            check_fn: ServiceCheck = plugin.load()
            results.extend(_valid(check_fn()))
        except (Exception, SystemExit) as exc:
            results.append(_fail(f"plugin:{plugin.name}", f"check raised {type(exc).__name__}"))
    return results


def _guarded(name: str, fn: Callable[[], CheckResult | list[CheckResult]]) -> list[CheckResult]:
    """One check's results; an unexpected exception is one FAIL with its type only, so the
    report is always complete (and no message or traceback can carry a secret)."""
    try:
        out = fn()
    except Exception as exc:
        return [_fail(name, f"check raised {type(exc).__name__}")]
    return out if isinstance(out, list) else [out]


def run_checks() -> list[CheckResult]:
    settings = _base_settings()
    return [
        *_guarded("database", lambda: _check_database(settings)),
        *_guarded("object-store", lambda: _check_object_store(settings)),
        *_guarded("clamd", _check_clamd),
        *_guarded("llm-endpoints", _check_llm_endpoints),
        *_service_checks(),
    ]


@app.command()
def check() -> None:
    """Validate an install from inside the container, without starting the app.

    One line per check, ``OK|FAIL|SKIP  <check>  <reason>``; exit 1 on any FAIL. Checks the
    database with the app role and its migration revision, a probe file in the filesystem
    object store, clamd ``PING`` and, under ``local-only``, that the model endpoints stay inside
    the network; then the checks service packages register (settings incl. ``*_FILE`` secrets,
    sign-in configuration, egress policy, known default secrets). No request is sent to a model
    and ``/readyz`` is not involved. Reasons never contain a secret.
    """
    results = run_checks()
    for result in results:
        typer.echo(f"{result.status:<4}  {result.name:<14}  {_hide_secrets(result.reason)}")
    if any(r.status == "FAIL" for r in results):
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
