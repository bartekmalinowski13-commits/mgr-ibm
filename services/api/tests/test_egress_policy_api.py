"""T-04b: the egress policy (ADR-0024) wired into the API settings and start-up."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from bomagent_api.app import Settings, create_app, egress_problems
from bomagent_llm.catalog import OVERRIDE_ENV, load_catalog

#: a hosted deployment on a private network: every endpoint inside the plant
PLANT: dict[str, Any] = {
    "environment": "dev",
    "auth_mode": "oidc",
    "oidc_issuer": "http://keycloak.plant.internal/realms/bom",
    "oidc_jwks_url": "http://keycloak.plant.internal/realms/bom/certs",
    "client_ip_header": "X-Forwarded-For",
    "llm_gateway_url": "http://vllm:8000/v1",
    "llm_gateway_key": "ci-gateway-key",
    "s3_endpoint_url": "http://minio:9000",
    "aws_endpoint_url": "http://elasticmq:9324",
    "otel_exporter_otlp_endpoint": "http://otel:4318",
    "smtp_host": "mail.plant.internal",
    "smtp_sender": "bom@plant.internal",
    "egress_policy": "local-only",
}


@pytest.fixture
def local_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A catalogue override that switches the hosted (EU cloud) entries off."""
    override = tmp_path / "override.yaml"
    override.write_text("disable_hosted: true\n", encoding="utf-8")
    monkeypatch.setenv(OVERRIDE_ENV, str(override))


def _app(**kw: Any):
    return create_app(Settings(**(PLANT | kw)))


def test_default_policy_keeps_todays_behaviour() -> None:
    s = Settings(environment="test", auth_mode="local")
    assert s.egress_policy == "eu"
    assert s.egress_allowed_hosts == ""
    app = create_app(s)
    assert app.state.allow_local_models is True  # local/test, as before
    hosted = create_app(
        Settings(
            environment="dev",
            allow_fake_llm=True,
            auth_mode="oidc",
            oidc_issuer="https://idp.example.eu",
            oidc_jwks_url="https://idp.example.eu/jwks",
        )
    )
    assert hosted.state.allow_local_models is False
    with pytest.raises(ValidationError, match="oidc_jwks_url must use https"):
        Settings(environment="dev", oidc_jwks_url="http://keycloak.plant.internal/certs")


def test_local_only_allows_local_models(local_catalog: None) -> None:
    app = _app()
    assert app.state.allow_local_models is True
    enabled = [m for m in app.state.catalog.models if m.enabled]
    assert enabled
    assert all(m.residency == "local" for m in enabled)


def test_local_only_accepts_http_gateway_on_private_host(local_catalog: None) -> None:
    s = Settings(**PLANT)  # http:// JWKS and S3 endpoint on private hosts pass the https rule
    assert (s.oidc_jwks_url or "").startswith("http://")
    create_app(s)


def test_local_only_refuses_public_gateway(local_catalog: None) -> None:
    with pytest.raises(RuntimeError, match=r"llm_gateway_url: endpoint gw\.example\.eu") as exc:
        _app(llm_gateway_url="https://gw.example.eu/v1")
    assert "ci-gateway-key" not in str(exc.value)
    with pytest.raises(ValidationError, match="oidc_jwks_url must use https"):  # public plain http
        Settings(**(PLANT | {"oidc_jwks_url": "http://idp.example.com/jwks"}))
    for name, url in (
        ("otel_exporter_otlp_endpoint", "https://otel.example.com"),
        ("s3_endpoint_url", "https://s3.example.com"),
        ("oidc_jwks_url", "https://idp.example.com/jwks"),
        ("smtp_host", "smtp.example.com"),
    ):
        with pytest.raises(RuntimeError, match=name):
            _app(**{name: url})


def test_local_only_refuses_enabled_cloud_model() -> None:
    with pytest.raises(RuntimeError, match=r"model openai-eu: residency eu-geo") as exc:
        _app()  # the default catalogue enables hosted models
    assert OVERRIDE_ENV in str(exc.value)


def test_local_only_without_s3_endpoint_would_use_aws(local_catalog: None) -> None:
    with pytest.raises(RuntimeError, match="s3_endpoint_url"):
        _app(s3_endpoint_url=None, aws_endpoint_url=None)


def test_allowed_hosts_setting_is_honoured(local_catalog: None) -> None:
    url = "https://models.corp.example.com/v1"
    with pytest.raises(RuntimeError, match=r"models\.corp\.example\.com"):
        _app(llm_gateway_url=url)
    _app(llm_gateway_url=url, egress_allowed_hosts="other.example.com, .corp.example.com")
    _app(llm_gateway_url=url, egress_allowed_hosts="models.corp.example.com")
    # the allow list also lets plain http through the https rule, for that host only
    Settings(
        **(
            PLANT
            | {"s3_endpoint_url": "http://s3.corp.example.com"}
            | {"egress_allowed_hosts": ".corp.example.com"}
        )
    )


def test_local_only_refuses_sqs_queues_without_a_private_endpoint(local_catalog: None) -> None:
    queues = {"runs_queue_url": "http://elasticmq:9324/000000000000/runs"}
    with pytest.raises(RuntimeError, match=r"queue_backend.*postgres"):
        _app(aws_endpoint_url=None, s3_endpoint_url="http://minio:9000", **queues)
    with pytest.raises(RuntimeError, match=r"runs_queue_url: endpoint sqs\.eu-central-1"):
        _app(
            queue_backend="sqs",
            aws_endpoint_url="http://elasticmq:9324",
            runs_queue_url="https://sqs.eu-central-1.amazonaws.com/1/runs",
        )
    _app(**queues)
    postgres = Settings(**(PLANT | {"queue_backend": "postgres", "aws_endpoint_url": None}))
    assert egress_problems(postgres, load_catalog(), own_store=False) == [] or all(
        "queue_backend" not in m for m in egress_problems(postgres, load_catalog(), own_store=False)
    )


def test_local_only_refuses_audit_anchor_bucket_without_a_private_endpoint(
    local_catalog: None,
) -> None:
    with pytest.raises(RuntimeError, match="audit_anchor_endpoint_url"):
        _app(audit_anchor_bucket="anchors")
    _app(audit_anchor_bucket="anchors", audit_anchor_endpoint_url="http://minio:9000")
    with pytest.raises(RuntimeError, match="audit_anchor_endpoint_url"):
        _app(audit_anchor_bucket="anchors", audit_anchor_endpoint_url="https://s3.example.com")


def test_local_only_refuses_cognito(local_catalog: None) -> None:
    with pytest.raises(RuntimeError, match="cognito"):
        _app(cognito_user_pool_id="eu-central-1_abc", cognito_client_id="client")
    with pytest.raises(RuntimeError, match="cognito"):
        _app(cognito_client_id="client")


def test_problem_messages_never_echo_credentials_in_urls(local_catalog: None) -> None:
    with pytest.raises(RuntimeError) as exc:
        _app(llm_gateway_url="https://svcuser:svcpass@api.example.com/v1?k=querysecret")
    text = str(exc.value)
    assert re.search(r"\bendpoint api\.example\.com is not\b", text)
    for leaked in ("svcuser", "svcpass", "querysecret"):
        assert leaked not in text


def test_a_filesystem_object_store_needs_no_s3_endpoint(local_catalog: None) -> None:
    plant = {k: v for k, v in PLANT.items() if k not in {"s3_endpoint_url", "aws_endpoint_url"}}
    plant["environment"] = "prod"
    plant["queue_backend"] = "postgres"
    without = Settings(**plant)
    assert any("s3_endpoint_url" in p for p in egress_problems(without, load_catalog()))
    with_dir = Settings(**plant, object_store_dir="/var/lib/bomagent/objects")
    assert egress_problems(with_dir, load_catalog()) == []
