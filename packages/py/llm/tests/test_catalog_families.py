"""Catalogue entries of every model family and the local-only override."""

from __future__ import annotations

from pathlib import Path

import pytest

from bomagent_llm.catalog import ModelNotAllowedError, load_catalog

from .test_eu_guard import PILOT_ENABLED

OLLAMA = {
    "ollama-qwen3-8b": "qwen3:8b",
    "ollama-qwen3-14b": "qwen3:14b",
    "ollama-llama3-1-8b": "llama3.1:8b",
    "ollama-mistral-small": "mistral-small:24b",
    "ollama-ministral-3-8b": "ministral-3:8b",
    "ollama-gpt-oss-20b": "gpt-oss:20b",
}
HOSTED_OPEN = {
    "qwen3-235b-bedrock-eu": "bedrock",
    "gpt-oss-120b-bedrock-eu": "bedrock",
    "ministral-8b-mistral-eu": "mistral",
    "mistral-small-mistral-eu": "mistral",
}


def test_every_new_entry_is_disabled_unverified_and_documented():
    catalog = load_catalog()
    by_id = {m.id: m for m in catalog.models}
    for model_id in [*OLLAMA, *HOSTED_OPEN]:
        spec = by_id[model_id]
        if model_id not in PILOT_ENABLED:
            assert spec.enabled is False
            assert spec.verified is False
        assert spec.license_class.value == "open-weight"
        assert spec.notes, model_id


def test_local_entries_use_the_ollama_tag_and_mention_memory():
    by_id = {m.id: m for m in load_catalog().models}
    for model_id, tag in OLLAMA.items():
        spec = by_id[model_id]
        assert spec.provider == "ollama"
        assert spec.residency == "local"
        assert spec.gateway_model == tag
        assert "GB" in spec.notes


def test_hosted_open_weight_entries_are_eu_only():
    by_id = {m.id: m for m in load_catalog().models}
    for model_id, provider in HOSTED_OPEN.items():
        spec = by_id[model_id]
        assert spec.provider == provider
        assert spec.residency in {"eu-region", "eu-geo"}
    assert by_id["gpt-oss-120b-bedrock-eu"].gateway_model == "bedrock/openai.gpt-oss-120b-1:0"
    assert not any("dashscope" in m.gateway_model for m in by_id.values())


def test_disabled_local_entries_are_refused():
    with pytest.raises(ModelNotAllowedError, match="disabled"):
        load_catalog().get("ollama-qwen3-8b")


def _override(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "override.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_local_override_enables_a_local_entry_without_touching_models_yaml(tmp_path):
    path = _override(tmp_path, "enable: [ollama-qwen3-8b]\n")
    catalog = load_catalog(override=path)
    assert catalog.get("ollama-qwen3-8b").gateway_model == "qwen3:8b"
    with pytest.raises(ModelNotAllowedError, match="local development only"):
        catalog.get("ollama-qwen3-8b", allow_local=False)
    # the shipped file is untouched
    with pytest.raises(ModelNotAllowedError):
        load_catalog().get("ollama-qwen3-8b")


def test_override_is_read_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "BOMAGENT_CATALOG_OVERRIDE", str(_override(tmp_path, "enable: [ollama-qwen3-14b]"))
    )
    assert load_catalog().get("ollama-qwen3-14b").provider == "ollama"


@pytest.mark.parametrize(
    "model_id", ["claude-sonnet-eu", "mistral-large-eu", "qwen3-235b-bedrock-eu"]
)
def test_override_can_never_enable_a_hosted_model(tmp_path, model_id):
    with pytest.raises(ValueError, match="local"):
        load_catalog(override=_override(tmp_path, f"enable: [{model_id}]"))


def test_override_with_an_unknown_id_fails(tmp_path):
    with pytest.raises(ValueError, match="unknown"):
        load_catalog(override=_override(tmp_path, "enable: [nope]"))


def test_enabled_hosted_models_carry_dated_price_provenance():
    """TH-05: a hosted model may only be switched on with a dated, sourced price."""
    from bomagent_llm.catalog import load_catalog

    for spec in load_catalog().models:
        if spec.residency == "local" or not (spec.enabled or spec.verified):
            continue
        assert spec.price_source_url, f"{spec.id}: price_source_url missing"
        assert spec.price_checked_on, f"{spec.id}: price_checked_on missing"


def test_price_provenance_fields_are_validated():
    import pytest
    from pydantic import ValidationError

    from bomagent_llm.catalog import ModelSpec

    base = {
        "id": "x",
        "gateway_model": "x",
        "provider": "fake",
        "license_class": "closed",
        "residency": "local",
    }
    ok = ModelSpec(**base, price_source_url="https://example.com/p", price_checked_on="2026-11-16")
    assert ok.price_checked_on.isoformat() == "2026-11-16"
    with pytest.raises(ValidationError):
        ModelSpec(**base, price_checked_on="not-a-date")


def test_hosted_models_have_a_readable_name_ending_in_eu():
    """The model picker shows names like "Mistral Large EU", never raw ids."""
    from bomagent_llm.catalog import load_catalog

    for spec in load_catalog().models:
        if spec.residency == "local" or "chat" not in spec.capabilities:
            continue
        assert spec.display_name, f"{spec.id}: display_name missing"
        assert spec.display_name.endswith(" EU"), spec.display_name


def test_label_falls_back_to_the_id():
    from bomagent_llm.catalog import ModelSpec

    spec = ModelSpec(
        id="x", gateway_model="x", provider="fake", license_class="closed", residency="local"
    )
    assert spec.label == "x"


def test_the_gpt_family_runs_on_the_pilot_with_room_to_reason():
    """Data Zone deployments exist since 2026-11-29; reasoning models need output headroom."""
    catalog = load_catalog()
    for name in ("6-2-astra", "6-2-sol", "6-1-terra", "6-luna", "5-4"):
        spec = catalog.get(f"gpt-{name}-eu")
        assert spec.gateway_model == f"azure/bomagent-gpt-{name}"
        assert spec.region == "swedencentral"
        assert spec.reasoning_tokens > 0
        assert not spec.coming_soon


def test_coming_soon_lists_planned_models_that_cannot_run_yet():
    from bomagent_llm.catalog import ModelNotAllowedError, load_catalog

    catalog = load_catalog()
    soon = {m.id for m in catalog.coming_soon("chat")}
    assert {"claude-sonnet-eu", "qwen3-235b-bedrock-eu"} <= soon
    assert not soon & {m.id for m in catalog.enabled()}
    import pytest

    with pytest.raises(ModelNotAllowedError):
        catalog.get("claude-sonnet-eu")
