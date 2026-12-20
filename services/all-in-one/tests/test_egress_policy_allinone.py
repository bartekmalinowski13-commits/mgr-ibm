"""T-04b: the egress policy (ADR-0024) in the all-in-one settings (gateway URL rule)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from bomagent_allinone.app import Settings

BASE: dict[str, Any] = {
    "environment": "prod",
    "auth_mode": "oidc",
    "oidc_issuer": "https://idp.example.eu/realms/bom",
    "oidc_jwks_url": "https://idp.example.eu/realms/bom/certs",
    "start_workers": False,
    "llm_gateway_key": "ci-gateway-key",
}


def test_default_policy_keeps_todays_behaviour() -> None:
    with pytest.raises(ValidationError, match="llm_gateway_url must use https"):
        Settings(**BASE, llm_gateway_url="http://vllm:8000/v1")
    s = Settings(**BASE, llm_gateway_url="http://litellm.internal:4000")  # Fly 6PN, as before
    assert s.egress_policy == "eu"


def test_local_only_accepts_http_gateway_on_private_host() -> None:
    for url in ("http://vllm:8000/v1", "http://10.1.2.3:8000/v1", "http://gpu.plant.lan/v1"):
        s = Settings(**BASE, llm_gateway_url=url, egress_policy="local-only")
        assert s.llm_gateway_url == url


def test_local_only_refuses_public_gateway_over_http() -> None:
    with pytest.raises(ValidationError, match="llm_gateway_url must use https"):
        Settings(**BASE, llm_gateway_url="http://api.example.com/v1", egress_policy="local-only")


def test_allowed_hosts_setting_is_honoured() -> None:
    url = "http://models.corp.example.com/v1"
    with pytest.raises(ValidationError, match="llm_gateway_url"):
        Settings(**BASE, llm_gateway_url=url, egress_policy="local-only")
    s = Settings(
        **BASE,
        llm_gateway_url=url,
        egress_policy="local-only",
        egress_allowed_hosts=".corp.example.com",
    )
    assert s.llm_gateway_url == url


def test_supabase_url_must_be_private_too_under_local_only() -> None:
    with pytest.raises(ValidationError, match="must use https"):
        Settings(**BASE, supabase_url="http://db.example.com", egress_policy="local-only")
