"""``disable_hosted`` in the catalogue override (air-gapped installs, ADR-0024)."""

from pathlib import Path

from bomagent_llm.catalog import load_catalog


def test_disable_hosted_switches_off_every_non_local_entry(tmp_path: Path) -> None:
    override = tmp_path / "o.yaml"
    override.write_text("disable_hosted: true\nenable:\n  - ollama-qwen3-8b\n", encoding="utf-8")
    default = load_catalog()
    assert any(m.enabled and m.residency != "local" for m in default.models)
    catalog = load_catalog(override=override)
    enabled = {m.id for m in catalog.models if m.enabled}
    assert "ollama-qwen3-8b" in enabled
    assert all(m.residency == "local" for m in catalog.models if m.enabled)


def test_default_override_leaves_hosted_entries_alone(tmp_path: Path) -> None:
    override = tmp_path / "o.yaml"
    override.write_text("enable:\n  - ollama-qwen3-8b\n", encoding="utf-8")
    assert any(m.enabled and m.residency != "local" for m in load_catalog(override=override).models)
