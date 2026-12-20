"""``local-only`` egress policy checks (ADR-0024): pure, no DNS, no I/O."""

from __future__ import annotations

from typing import Any

import pytest

from bomagent_llm.catalog import Catalog, ModelSpec, load_catalog
from bomagent_llm.eu_guard import check_catalog, check_local_only, is_private_endpoint


def _spec(**over: Any) -> ModelSpec:
    base: dict[str, Any] = {
        "id": "m",
        "gateway_model": "ollama/llama",
        "provider": "ollama",
        "license_class": "open-weight",
        "residency": "local",
        "capabilities": ["chat"],
        "enabled": True,
        "verified": True,
    }
    return ModelSpec(**{**base, **over})


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:11434",
        "http://127.0.0.1:8000/v1",
        "http://127.1.2.3/v1",
        "http://[::1]:8000/v1",
        "http://10.0.0.5:8000",
        "http://172.16.0.1",
        "http://172.31.255.254",
        "http://192.168.1.10/v1",
        "http://169.254.10.10",
    ],
)
def test_loopback_and_rfc1918_are_private(url: str) -> None:
    assert is_private_endpoint(url)


@pytest.mark.parametrize("url", ["http://172.15.0.1", "http://172.32.0.1", "http://8.8.8.8"])
def test_public_ip_literals_are_not_private(url: str) -> None:
    assert not is_private_endpoint(url)


@pytest.mark.parametrize(
    "url",
    ["http://vllm:8000/v1", "http://litellm:4000", "http://VLLM:8000", "vllm:8000"],
)
def test_single_label_compose_service_is_private(url: str) -> None:
    assert is_private_endpoint(url)


@pytest.mark.parametrize("url", ["http://gpu.plant.internal/v1", "http://a.lan", "http://b.local"])
def test_private_suffixes_are_private(url: str) -> None:
    assert is_private_endpoint(url)


def test_home_arpa_is_private() -> None:
    assert is_private_endpoint("http://gpu.home.arpa")


@pytest.mark.parametrize(
    "url",
    [
        "https://api.mistral.ai/v1",
        "https://api.eu.mistral.ai/v1",
        "https://bedrock-runtime.eu-central-1.amazonaws.com",
        "https://my-resource.openai.azure.com",
    ],
)
def test_public_cloud_hosts_are_not_private(url: str) -> None:
    assert not is_private_endpoint(url)


def test_allowed_host_suffix_makes_a_corporate_host_private() -> None:
    assert not is_private_endpoint("https://llm.corp.example/v1")
    assert is_private_endpoint("https://llm.corp.example/v1", [".corp.example"])
    # exact entries match only the exact host
    assert is_private_endpoint("https://llm.corp.example", ["llm.corp.example"])
    assert not is_private_endpoint("https://x.llm.corp.example", ["llm.corp.example"])
    # a suffix entry must match on a label boundary
    assert not is_private_endpoint("https://evilcorp.example", [".corp.example"])
    assert not is_private_endpoint("https://api.mistral.ai", [".", ""])


def test_ipv6_ula_is_private() -> None:
    assert is_private_endpoint("http://[fd12:3456::1]:8000")
    assert is_private_endpoint("http://[fe80::1]")
    assert not is_private_endpoint("http://[2001:4860:4860::8888]")


@pytest.mark.parametrize(
    "url",
    [
        "http://134744072",
        "http://0x08080808",
        "http://8",
        "http://0x7f000001",
        "http://-x",
        "http://1abc",
    ],
)
def test_dotless_numeric_hosts_are_not_private(url: str) -> None:
    assert not is_private_endpoint(url)


@pytest.mark.parametrize("url", ["http://vllm", "http://ollama:11434", "http://my-svc-1:80"])
def test_letter_led_single_label_hosts_stay_private(url: str) -> None:
    assert is_private_endpoint(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://evil.com\\@10.0.0.1",
        "http://10.0.0.1\\evil.com",
        "http://evil.com\t@10.0.0.1",
        "http://10.0.0.1 .evil.com",
        "http://vllm\n:8000",
    ],
)
def test_backslash_and_whitespace_are_rejected(url: str) -> None:
    assert not is_private_endpoint(url)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://localhost.evil.com", False),
        ("http://10.example.com", False),
        ("http://127.0.0.1.evil.com", False),
        ("http://evil.internal.com", False),
        ("http://[::ffff:10.0.0.1]", True),
        ("http://[::ffff:8.8.8.8]", False),
        ("", False),
        ("http://", False),
        ("http://:8000", False),
        ("http://user:pw@vllm:8000/v1", True),
        ("http://user:pw@api.mistral.ai/v1", False),
        ("http://vllm.@evil.com/v1", False),
        ("http://LOCALHOST:8000", True),
        ("http://Gpu.Plant.INTERNAL", True),
        ("http://vllm.:8000", True),
        ("http://gpu.plant.internal./v1", True),
        ("https://API.Mistral.AI./v1", False),
    ],
)
def test_classification_edge_cases(url: str, expected: bool) -> None:
    assert is_private_endpoint(url) is expected


def test_enabled_cloud_model_is_a_problem_in_local_only() -> None:
    cloud = _spec(
        id="cloud",
        provider="mistral",
        residency="eu-region",
        gateway_model="mistral/large",
        region="eu",
    )
    problems = check_local_only([_spec(), cloud], {})
    assert len(problems) == 1
    assert "model cloud" in problems[0]
    assert "eu-region" in problems[0]


def test_disabled_cloud_model_is_ignored() -> None:
    cloud = _spec(id="cloud", provider="mistral", residency="eu-geo", enabled=False)
    assert check_local_only([cloud], {}) == []


def test_public_endpoint_is_a_problem() -> None:
    problems = check_local_only([], {"LITELLM_BASE": "https://api.mistral.ai/v1"})
    assert len(problems) == 1
    assert "LITELLM_BASE" in problems[0]
    assert "api.mistral.ai" in problems[0]


def test_endpoint_problem_does_not_leak_credentials_or_path() -> None:
    problems = check_local_only([], {"E": "https://user:s3cret@llm.example.com/v1?k=tok"})
    assert problems
    assert "s3cret" not in problems[0]
    assert "tok" not in problems[0]


def test_private_endpoint_passes_and_allowed_hosts_are_honoured() -> None:
    eps = {"A": "http://vllm:8000", "B": "https://llm.corp.example/v1"}
    assert len(check_local_only([], eps)) == 1
    assert check_local_only([], eps, [".corp.example"]) == []


def test_empty_endpoint_is_ignored() -> None:
    assert check_local_only([], {"A": None, "B": "", "C": "   "}) == []


def test_shipped_local_models_pass_local_only() -> None:
    local = [m for m in load_catalog().models if m.residency == "local"]
    assert local
    assert check_local_only(local, {}) == []


def test_existing_eu_checks_unchanged() -> None:
    catalog = load_catalog()
    assert check_catalog(catalog) == []
    cloud = _spec(id="c", provider="mistral", residency="eu-region", region="eu")
    assert check_catalog(Catalog(models=[cloud])) == []
