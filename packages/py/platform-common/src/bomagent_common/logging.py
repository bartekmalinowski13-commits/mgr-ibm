"""Structured JSON logging (structlog) with redaction.

Rules (SECURITY.md): no customer file contents, prompts or secrets in application logs.
The redaction processor drops content-like keys and masks credential-like keys, so a
careless ``log.info("x", prompt=...)`` cannot leak data.
"""

from __future__ import annotations

import logging
import re
import sys
import threading
from collections.abc import MutableMapping
from typing import Any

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


_SECRETS: set[str] = set()
_SECRETS_LOCK = threading.Lock()
MIN_SECRET_LENGTH = 8
_URL_USERINFO = re.compile(r"(://)[^/\s@]+@")
_KEY_VALUE = re.compile(
    r"""(?i)\b(password|passwd|pwd|secret|token|api_key|apikey)(["']?\s*[=:]\s*["']?)[^\s,;&"'}]+"""
)
_BEARER = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]+")


def register_secret(value: str) -> None:
    """Remember a secret value so ``scrub_text`` masks it everywhere (min length 8)."""
    if len(value) >= MIN_SECRET_LENGTH:
        with _SECRETS_LOCK:
            _SECRETS.add(value)


def scrub_text(text: str) -> str:
    """Mask credentials in free text (log messages, exception tracebacks)."""
    with _SECRETS_LOCK:
        secrets = sorted(_SECRETS, key=len, reverse=True)
    for secret in secrets:
        text = text.replace(secret, MASK)
    text = _URL_USERINFO.sub(r"\1***@", text)
    text = _KEY_VALUE.sub(rf"\1\2{MASK}", text)
    return _BEARER.sub(rf"\1{MASK}", text)


def scrub_event(_: Any, __: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """structlog processor scrubbing the message and the rendered exception/stack text."""
    for key in ("event", "exception", "stack"):
        value = event_dict.get(key)
        if isinstance(value, str):
            event_dict[key] = scrub_text(value)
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
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(level)


def get_logger(name: str | None = None) -> Any:
    if name:
        return structlog.get_logger(name, logger_name=name)  # stays lazy (capture_logs works)
    return structlog.get_logger()
