"""Service checks of ``bomagent-ops check`` registered by the all-in-one package."""

from __future__ import annotations

import os
import re

import pytest

from bomagent_allinone.ops_checks import ops_checks

GATEWAY_KEY = "sk-gateway-Zr4410"
PASSWORD = "SecretPw-7731xQ"
OVERRIDE = "disable_hosted: true\nenable:\n  - ollama-qwen3-8b\n"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("BOMAGENT_"):
            monkeypatch.delenv(name)


def _check():
    results = ops_checks()
    rows = {r.name: (r.status, r.reason) for r in results}
    output = "\n".join(f"{r.status} {r.name} {r.reason}" for r in results)
    return (1 if any(r.status == "FAIL" for r in results) else 0), rows, output


def _status(rows, name):
    return rows[name][0]


@pytest.fixture
def healthy(monkeypatch, tmp_path):
    monkeypatch.setenv("BOMAGENT_OBJECT_STORE_DIR", str(tmp_path))


def test_settings_refuse_a_known_default_secret_outside_local(monkeypatch):
    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "prod")
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD", "changeme")
    code, rows, output = _check()
    assert code == 1
    assert _status(rows, "settings") == "FAIL"
    assert "database_password" in rows["settings"][1]
    assert "changeme" not in output
    assert _status(rows, "auth-config") == "SKIP"  # needs loaded settings
    assert _status(rows, "egress-policy") == "SKIP"


def test_settings_read_secret_files(monkeypatch, tmp_path):
    secret = tmp_path / "db_password"
    secret.write_text("changeme\n")
    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "prod")
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD_FILE", str(secret))
    _, rows, _ = _check()
    assert _status(rows, "settings") == "FAIL"  # the default secret came in through the file
    secret.write_text(f"{PASSWORD}\n")
    monkeypatch.setenv("BOMAGENT_DATABASE_HOST", "127.0.0.1")
    monkeypatch.setenv("BOMAGENT_DATABASE_PORT", "1")
    _, rows, output = _check()
    assert _status(rows, "settings") == "OK"
    assert PASSWORD not in output


def test_settings_error_is_reported_without_the_value(monkeypatch):
    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "not-an-environment")
    code, rows, output = _check()
    assert code == 1
    assert _status(rows, "settings") == "FAIL"
    assert "not-an-environment" not in output


def test_auth_config_requires_issuer_and_jwks_outside_local(healthy, monkeypatch):
    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "dev")
    code, rows, _ = _check()
    assert code == 1
    assert _status(rows, "auth-config") == "FAIL"
    assert "BOMAGENT_OIDC_ISSUER" in rows["auth-config"][1]
    monkeypatch.setenv("BOMAGENT_OIDC_ISSUER", "https://idp.corp.internal/realms/x")
    monkeypatch.setenv("BOMAGENT_OIDC_JWKS_URL", "https://idp.corp.internal/certs")
    _, rows, _ = _check()
    assert _status(rows, "auth-config") == "OK"


def test_egress_policy_refuses_enabled_hosted_models_and_public_gateway(healthy, monkeypatch):
    monkeypatch.setenv("BOMAGENT_EGRESS_POLICY", "local-only")
    monkeypatch.setenv("BOMAGENT_QUEUE_BACKEND", "postgres")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_URL", "https://llm.example.com/v1")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_KEY", GATEWAY_KEY)
    code, rows, output = _check()
    assert code == 1
    assert _status(rows, "egress-policy") == "FAIL"
    assert re.search(r"(?<![\w.-])llm\.example\.com(?![\w.-])", rows["egress-policy"][1])
    assert GATEWAY_KEY not in output


def test_egress_policy_passes_with_local_models_and_a_private_gateway(
    healthy, monkeypatch, tmp_path
):
    override = tmp_path / "override.yaml"
    override.write_text(OVERRIDE)
    monkeypatch.setenv("BOMAGENT_CATALOG_OVERRIDE", str(override))
    monkeypatch.setenv("BOMAGENT_EGRESS_POLICY", "local-only")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_URL", "http://litellm:4000")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_KEY", GATEWAY_KEY)
    code, rows, output = _check()
    assert code == 0, output
    assert _status(rows, "egress-policy") == "OK"
    assert GATEWAY_KEY not in output
