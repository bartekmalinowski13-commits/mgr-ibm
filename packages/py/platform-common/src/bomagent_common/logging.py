"""Structured JSON logging (structlog) with redaction.

Rules (SECURITY.md): no customer file contents, prompts or secrets in application logs.
The redaction processor drops content-like keys and masks credential-like keys, so a
careless ``log.info("x", prompt=...)`` cannot leak data.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import threading
from collections.abc import Mapping, MutableMapping
from typing import Any
from urllib.parse import unquote

import structlog
from opentelemetry import trace

from bomagent_common.tenancy import current_tenant

DROPPED_KEYS = frozenset(
    {"content", "file_content", "file_bytes", "prompt", "messages", "completion", "text", "body"}
)
MASKED_KEYS = frozenset(
    {
        "password",
        "secret",
        "token",
        "authorization",
        "api_key",
        "apikey",
        "x-api-key",
        "cookie",
        "set-cookie",
        "dsn",
        "database_url",
        "private_key",
    }
)
MASKED_SUFFIXES = ("_token", "_secret", "_password", "_key", "-key", "_dsn", "_url_with_password")
MASK = "***"


_SECRET_MARKERS = "token|secret|password|passwd|pwd|key|sig|signature|credential|auth"  # noqa: S105 - name fragments, not a secret
# credentials in URLs: everything up to the LAST "@" before the path (passwords may contain "@")
_URL_USERINFO = re.compile(r"(://)[^/\s]*@")
# <name containing a secret marker> followed by "=", ":" (query string, header, JSON-ish);
# anchored at the start of a name so the scan stays linear
_KEY_VALUE = re.compile(
    rf"""(?i)((?<![\w.-])[\w.-]*(?:{_SECRET_MARKERS})[\w.-]*["']?\s*[=:]\s*["']?)"""
    r"""(?:"[^"]*"|'[^']*'|[^\s,;&"'{}\[\]()]+)"""
)
_BEARER = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]+")
_BASIC = re.compile(r"(?i)\b((?:Basic|Digest)\s+)[A-Za-z0-9._~+/=-]{8,}")
_ENV_PREFIX = "BOMAGENT_"
_ENV_NOT_SECRET = re.compile(r"(?i)(mode|policy|host|hostname|_dir|_file|_path|_enabled|_url)$")
_URL_PASSWORD = re.compile(r"://[^/\s:@]*:([^/\s]*)@")
_SECRETS: set[str] = set()
_SECRETS_LOCK = threading.Lock()
MIN_SECRET_LENGTH = 8
_MAX_DEPTH = 8


def register_secret(value: str) -> None:
    """Remember a secret value so ``scrub_text`` masks it everywhere (min length 8)."""
    if len(value) >= MIN_SECRET_LENGTH:
        with _SECRETS_LOCK:
            _SECRETS.add(value)


def register_settings_secrets(values: Mapping[str, Any]) -> None:
    """Register secret-looking values of settings (name or env var) and URL passwords.

    ``values`` maps setting/env names to values. A value is registered when its name contains a
    secret marker (not a mode/policy/host/path/flag setting) and it is a string of at least 8
    characters; the password part of any URL value is registered as well.
    """
    marker = re.compile(rf"(?i)(?:{_SECRET_MARKERS})")
    for name, value in values.items():
        if not isinstance(value, str) or not value:
            continue
        match = _URL_PASSWORD.search(value)
        if match:
            register_secret(match.group(1))
            register_secret(unquote(match.group(1)))
        if marker.search(name) and not _ENV_NOT_SECRET.search(name):
            register_secret(value)


def register_env_secrets(environ: Mapping[str, str] | None = None) -> None:
    """Register secret values from ``BOMAGENT_*`` environment variables."""
    env = os.environ if environ is None else environ
    register_settings_secrets({k: v for k, v in env.items() if k.upper().startswith(_ENV_PREFIX)})


def scrub_text(text: str) -> str:
    """Mask credentials in free text (log messages, exception tracebacks)."""
    with _SECRETS_LOCK:
        secrets = sorted(_SECRETS, key=len, reverse=True)
    for secret in secrets:
        text = text.replace(secret, MASK)
    text = _URL_USERINFO.sub(r"\1***@", text)
    text = _BEARER.sub(rf"\1{MASK}", text)
    text = _BASIC.sub(rf"\1{MASK}", text)
    return _KEY_VALUE.sub(rf"\1{MASK}", text)


def _scrub_value(value: Any, depth: int = 0) -> Any:  # noqa: PLR0911
    """Return a scrubbed copy of ``value`` (never mutates the caller's objects)."""
    if isinstance(value, str):
        return scrub_text(value)
    if value is None or isinstance(value, bool | int | float):
        return value
    if depth >= _MAX_DEPTH:
        return MASK
    if isinstance(value, bytes | bytearray):
        return scrub_text(bytes(value).decode("utf-8", errors="replace"))
    if isinstance(value, dict):
        return {k: _scrub_value(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        items = [_scrub_value(v, depth + 1) for v in value]
        return items if isinstance(value, set | frozenset) else type(value)(items)
    return scrub_text(repr(value))  # what the JSON renderer would print for it


def scrub_event(_: Any, __: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """structlog processor scrubbing every string in the event (message, exception, fields)."""
    for key in list(event_dict.keys()):
        event_dict[key] = _scrub_value(event_dict[key])
    return event_dict


def redact(_: Any, __: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """structlog processor removing sensitive values (recursively for nested dicts)."""

    def _value(v: Any) -> Any:
        if isinstance(v, dict):
            return _clean(dict(v))
        if isinstance(v, list | tuple):
            return type(v)(_value(x) for x in v)
        return v

    def _clean(d: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
        for key in list(d.keys()):
            lk = str(key).lower()
            if lk in DROPPED_KEYS:
                d[key] = "[redacted]"
            elif lk in MASKED_KEYS or lk.endswith(MASKED_SUFFIXES):
                d[key] = MASK
            else:
                d[key] = _value(d[key])
        return d

    return _clean(event_dict)


def rename_logger_name(
    _: Any, __: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Expose the name given to ``get_logger`` as ``logger`` (stdlib records already have it)."""
    name = event_dict.pop("logger_name", None)
    if name is not None:
        event_dict.setdefault("logger", name)
    return event_dict


def add_context(_: Any, __: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """Attach trace/span ids and tenant id for log ↔ trace correlation."""
    span_ctx = trace.get_current_span().get_span_context()
    if span_ctx.is_valid:
        event_dict.setdefault("trace_id", format(span_ctx.trace_id, "032x"))
        event_dict.setdefault("span_id", format(span_ctx.span_id, "016x"))
    tenant = current_tenant()
    if tenant is not None:
        event_dict.setdefault("tenant_id", str(tenant.tenant_id))
    return event_dict


def configure_logging(service_name: str, *, level: str = "INFO", json: bool = True) -> None:
    """Configure structlog + stdlib logging once per process.

    Every stdlib logger (uvicorn, sqlalchemy, httpx, ...) propagates to the root logger, whose
    handler renders through structlog's ``ProcessorFormatter``: one record per line, JSON by
    default. Exceptions are rendered without frame locals and scrubbed (``scrub_text``).
    """
    renderer: Any = structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer()
    shared: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        rename_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        add_context,
        redact,
    ]
    tail: list[Any] = [
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        scrub_event,
        renderer,
    ]
    structlog.configure(
        processors=[*shared, *tail],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level)),
        logger_factory=structlog.PrintLoggerFactory(),  # resolves sys.stdout per call
        cache_logger_on_first_use=False,
    )
    structlog.contextvars.bind_contextvars(service=service_name)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[structlog.stdlib.add_logger_name, *shared],
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                *tail,
            ],
        )
    )
    root = logging.getLogger()
    for old in list(root.handlers):
        if getattr(old, "_bomagent_log_handler", False):
            root.removeHandler(old)  # ours from an earlier call; foreign handlers stay
    handler._bomagent_log_handler = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(level)


def get_logger(name: str | None = None) -> Any:
    if name:
        return structlog.get_logger(name, logger_name=name)  # stays lazy (capture_logs works)
    return structlog.get_logger()
