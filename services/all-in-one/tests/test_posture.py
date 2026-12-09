"""Startup security posture line (T-02): derived from what the app built, never a secret."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from structlog.testing import capture_logs

from bomagent_agents.fake_responder import heuristic_responder
from bomagent_allinone.app import Settings, create_app
from bomagent_allinone.posture import is_weak, log_security_posture, security_posture
from bomagent_common.messaging import InMemoryQueue
from bomagent_common.storage import InMemoryObjectStore
from bomagent_llm.chat import FakeChat, GatewayChat
from bomagent_llm.embeddings import GatewayEmbeddings, HashingEmbeddings

SECRET = "s3cr3t-pw-do-not-leak"


class ClamdScanner:  # stands in for bomagent_ingest.scanner.ClamdScanner (matched by name)
    pass


class EicarScanner:
    pass


class PostgresQueue:
    pass


class S3ObjectStore:
    pass


class FileObjectStore:
    pass


class NoopScanner:
    pass


class OddStore:
    pass


def _state(**kw: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "store": InMemoryObjectStore(),
        "queues": {"runs": InMemoryQueue("runs")},
        "chat": FakeChat(heuristic_responder),
        "embedder": HashingEmbeddings(),
        "scanner": EicarScanner(),
    }
    return SimpleNamespace(**(base | kw))


def _settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {"environment": "local", "auth_mode": "local"}
    return Settings(**(base | kw))


def _hardened_settings() -> Settings:
    return _settings(
        environment="prod", client_ip_header="X-Forwarded-For", audit_anchor_dir="/anchors"
    )


def _hardened_state(**kw: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "store": S3ObjectStore(),
        "queues": {"runs": PostgresQueue()},
        "chat": GatewayChat("https://gw.example.eu", "k"),
        "embedder": GatewayEmbeddings("https://gw.example.eu", "k", "m"),
        "scanner": ClamdScanner(),
    }
    return SimpleNamespace(**(base | kw))


def test_posture_reports_demo_settings_in_local():
    p = security_posture(_settings(), _state())
    assert p == {
        "environment": "local",
        "auth_mode": "local",
        "object_store": "memory",
        "queue": "memory",
        "llm": "fake",
        "embeddings": "hashing",
        "malware_scanner": "eicar-only",
        "audit_anchors": "none",
        "client_ip_header": False,
        "mfa_enforced": False,
        "egress_policy": "eu",
        "metrics": "off",
    }


def test_posture_reports_hardened_settings():
    state = _state(
        store=S3ObjectStore(),
        chat=GatewayChat("https://gw.example.eu", "k"),
        embedder=GatewayEmbeddings("https://gw.example.eu", "k", "m"),
        scanner=ClamdScanner(),
    )
    s = _settings(
        environment="prod",
        client_ip_header="X-Forwarded-For",
        mfa_enforced=True,
        audit_anchor_dir="/anchors",
        audit_anchor_bucket="b",
    )
    p = security_posture(s, state)
    assert (p["object_store"], p["llm"], p["embeddings"], p["malware_scanner"]) == (
        "s3",
        "gateway",
        "gateway",
        "clamd",
    )
    assert (p["audit_anchors"], p["client_ip_header"], p["mfa_enforced"]) == ("s3", True, True)
    assert (
        security_posture(s.model_copy(update={"audit_anchor_bucket": None}), state)["audit_anchors"]
        == "file"
    )


def test_unknown_classes_yield_their_lowercase_name():
    p = security_posture(_settings(), _state(store=OddStore(), scanner=OddStore()))
    assert p["object_store"] == "oddstore"
    assert p["malware_scanner"] == "oddstore"


def test_posture_flags_weak_settings_as_warning_outside_local():
    weak = security_posture(_settings(environment="test"), _state())
    with capture_logs() as logs:
        log_security_posture(weak)
    assert [(e["event"], e["log_level"]) for e in logs] == [("security_posture", "warning")]

    strong = security_posture(
        _settings(
            environment="prod",
            client_ip_header="X-Forwarded-For",
            audit_anchor_dir="/anchors",
        ),
        _state(
            store=S3ObjectStore(),
            queues={"runs": PostgresQueue()},
            chat=GatewayChat("https://gw.example.eu", "k"),
            embedder=GatewayEmbeddings("https://gw.example.eu", "k", "m"),
            scanner=ClamdScanner(),
        ),
    )
    with capture_logs() as logs:
        log_security_posture(strong)
    assert [(e["event"], e["log_level"]) for e in logs] == [("security_posture", "info")]


def test_posture_never_contains_secret_values():
    s = _settings(
        database_url=f"postgresql+psycopg://app:{SECRET}@db:5432/x",
        llm_gateway_key=SECRET,
        client_ip_header="X-Real-IP",
    )
    p = security_posture(s, _state())
    with capture_logs() as logs:
        log_security_posture(p)
    assert SECRET not in repr(p)
    assert SECRET not in repr(logs)
    assert all(isinstance(v, str | bool) for v in p.values())


def test_file_object_store_is_fs():
    assert security_posture(_settings(), _state(store=FileObjectStore()))["object_store"] == "fs"


def test_mixed_queue_kinds_with_memory_are_weak():
    p = security_posture(
        _hardened_settings(),
        _hardened_state(queues={"a": PostgresQueue(), "b": InMemoryQueue("b")}),
    )
    assert p["queue"] == "memory,postgres"
    assert is_weak(p)


def test_missing_llm_noop_scanner_and_missing_scanner_are_none_and_weak():
    base = _hardened_state()
    assert not is_weak(security_posture(_hardened_settings(), base))
    for kw, key in (
        ({"chat": None}, "llm"),
        ({"embedder": None}, "embeddings"),
        ({"scanner": NoopScanner()}, "malware_scanner"),
        ({"scanner": None}, "malware_scanner"),
    ):
        p = security_posture(_hardened_settings(), _hardened_state(**kw))
        assert p[key] == "none"
        if key != "embeddings":
            assert is_weak(p)


@pytest.mark.integration
async def test_readyz_does_not_expose_the_posture(app_engine, platform_engine):
    app = create_app(
        _settings(supabase_url="https://abcdefghijklmnop.supabase.co", start_workers=False),
        engine=app_engine,
        platform_engine=platform_engine,
        store=InMemoryObjectStore(),
    )
    with capture_logs() as logs:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
        ):
            text = (await c.get("/readyz")).text
    assert "posture" not in text
    assert "eicar" not in text
    assert [e for e in logs if e["event"] == "security_posture"]


def test_eicar_only_and_none_are_weak_even_in_a_hardened_prod():
    hardened = _hardened_settings()
    assert not is_weak(security_posture(hardened, _hardened_state()))
    for scanner in (EicarScanner(), NoopScanner()):
        posture = security_posture(hardened, _hardened_state(scanner=scanner))
        assert posture["environment"] == "prod"
        assert is_weak(posture), posture["malware_scanner"]
    assert security_posture(hardened, _hardened_state(scanner=None))["malware_scanner"] == "none"


def test_the_posture_docstring_does_not_claim_readyz():
    import bomagent_allinone.posture as module

    assert "readyz" not in (module.__doc__ or "")


def test_metrics_without_a_token_is_weak_in_prod_only():
    state = _hardened_state()
    off = security_posture(_hardened_settings(), state)
    assert off["metrics"] == "off"
    assert not is_weak(off)
    open_ = security_posture(
        _hardened_settings().model_copy(update={"metrics_enabled": True}), state
    )
    assert open_["metrics"] == "open"
    assert is_weak(open_)
    tokened = security_posture(
        _hardened_settings().model_copy(update={"metrics_enabled": True, "metrics_token": "x"}),
        state,
    )
    assert tokened["metrics"] == "token"
    assert not is_weak(tokened)
    assert "x" not in str(tokened.values()).replace("prod", "")  # a label, never the token
