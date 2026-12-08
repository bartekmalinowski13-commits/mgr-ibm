"""Startup security posture: one structured log line (and a ``/readyz`` field) that tells the
operator's IT which security-relevant settings this process really runs with.

Every value is derived from the objects and settings the app actually built (not from what
was asked for) and is a short fixed label or a boolean - never a URL, a key or a password.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from bomagent_common.logging import get_logger

if TYPE_CHECKING:
    from bomagent_allinone.app import Settings

log = get_logger(__name__)

_STORES = {"S3ObjectStore": "s3", "FilesystemObjectStore": "fs", "InMemoryObjectStore": "memory"}
_QUEUES = {"SqsQueue": "sqs", "PostgresQueue": "postgres", "InMemoryQueue": "memory"}
_SCANNERS = {"ClamdScanner": "clamd", "EicarScanner": "eicar-only"}
#: environments that keep the demo conveniences or the relaxed development rules
_NOT_HARDENED = {"local", "test", "dev"}


def _label(obj: object | None, known: dict[str, str]) -> str:
    """Fixed label of a known class; an unknown class yields its lower-case class name."""
    if obj is None:
        return "none"
    name = type(obj).__name__
    return known.get(name, name.lower())


def _anchors(settings: Settings) -> str:
    if settings.audit_anchor_bucket:
        return "s3"
    if settings.audit_anchor_dir:
        return "file"
    return "none"


def security_posture(settings: Settings, app_state: Any) -> dict[str, str | bool]:
    """``app_state`` carries what was built: ``store``, ``queues`` (name -> queue), ``chat``,
    ``embedder`` and ``scanner``. Missing parts are reported by their absence (``none``)."""
    queues = getattr(app_state, "queues", None) or {}
    queue_kinds = sorted({_label(q, _QUEUES) for q in queues.values()})
    return {
        "environment": str(settings.environment),
        "auth_mode": str(settings.auth_mode),
        "object_store": _label(getattr(app_state, "store", None), _STORES),
        "queue": ",".join(queue_kinds) if queue_kinds else "none",
        "llm": "fake"
        if type(getattr(app_state, "chat", None)).__name__ == "FakeChat"
        else "gateway",
        "embeddings": (
            "hashing"
            if type(getattr(app_state, "embedder", None)).__name__ == "HashingEmbeddings"
            else "gateway"
        ),
        "malware_scanner": _label(getattr(app_state, "scanner", None), _SCANNERS),
        "audit_anchors": _anchors(settings),
        "client_ip_header": bool(settings.client_ip_header),
        "mfa_enforced": bool(settings.mfa_enforced),
    }


def is_weak(posture: dict[str, str | bool]) -> bool:
    return (
        posture["object_store"] == "memory"
        or posture["queue"] == "memory"
        or posture["llm"] == "fake"
        or posture["malware_scanner"] == "eicar-only"
        or posture["audit_anchors"] == "none"
        or not posture["client_ip_header"]
        or posture["environment"] in _NOT_HARDENED
    )


def log_security_posture(posture: dict[str, str | bool]) -> None:
    """One ``security_posture`` event: WARNING when anything is weak, otherwise INFO."""
    (log.warning if is_weak(posture) else log.info)("security_posture", **posture)
