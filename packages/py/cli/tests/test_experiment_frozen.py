"""Tripwire for the frozen thesis experiment: pins every input that defines it.

The expected values live in ``evals/experiments/frozen/expected-hashes.json``. A change to any
of them is a new experiment version, not a refactor (see the README next to that file).
Regenerate with ``uv run python packages/py/cli/tests/test_experiment_frozen.py``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from bomagent_agents.contracts import RunConfig
from bomagent_agents.prompts import load_prompt
from bomagent_agents.retrieval import InMemoryRetriever
from bomagent_cli.experiment import PROMPT_IDS, ExperimentConfig, RunBudget, kb_snapshot
from bomagent_llm.catalog import load_catalog
from bomagent_llm.chat import DEFAULT_TEMPERATURE
from bomagent_rules import base, core_v1

REPO_ROOT = Path(__file__).resolve().parents[4]
EXPERIMENTS = REPO_ROOT / "evals" / "experiments"
EXPECTED = EXPERIMENTS / "frozen" / "expected-hashes.json"
DATASHEETS = REPO_ROOT / "evals" / "fixtures" / "datasheets"
HINT = (
    "a change here is a new experiment version: "
    "update evals/experiments/frozen/expected-hashes.json in a dedicated commit"
)


def _sha256(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def _configs() -> list[ExperimentConfig]:
    return [ExperimentConfig.from_file(p) for p in sorted(EXPERIMENTS.glob("*.yaml"))]


def _tree_files(root: Path) -> list[Path]:
    """Regular files below ``root``; dotfiles (.DS_Store) and __pycache__ are ignored."""
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file()
        and not any(
            part.startswith(".") or part == "__pycache__" for part in p.relative_to(root).parts
        )
    )


def _design_hashes(configs: list[ExperimentConfig]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for config in configs:
        for design in config.designs:
            path = REPO_ROOT / design
            if not path.exists():
                raise AssertionError(f"design path {design} of a config does not exist: {path}")
            files = _tree_files(path) if path.is_dir() else [path]
            for file in files:
                hashes[file.relative_to(REPO_ROOT).as_posix()] = _sha256(file.read_bytes())
    return dict(sorted(hashes.items()))


def _datasheet_hash() -> dict[str, Any]:
    digest = hashlib.sha256()
    files = _tree_files(DATASHEETS)
    for file in files:
        name = file.relative_to(DATASHEETS).as_posix().encode("utf-8")
        digest.update(name + b"\0" + file.read_bytes() + b"\0")
    # kb_snapshot is the id the experiment manifest records for the retrieval corpus
    snapshot_id, _ = kb_snapshot(DATASHEETS)
    return {
        "kb_snapshot_id": snapshot_id,
        "files": len(files),
        "all_files": f"sha256:{digest.hexdigest()}",
    }


def _retrieval_defaults() -> dict[str, Any]:
    # the values the manifest records (``_manifest``), read from the objects the run uses
    retriever = InMemoryRetriever([])
    return {
        "embedding": type(retriever._emb).__name__,
        "embedding_dimensions": retriever._emb.dimensions,
        "reranker": type(retriever._reranker).__name__,
        "kb_k_run_config": RunConfig.model_fields["kb_k"].default,
        "kb_k_experiment_budget": RunBudget.model_fields["kb_k"].default,
    }


def current_hashes() -> dict[str, Any]:
    configs = _configs()
    catalog = load_catalog()
    models = sorted({m for c in configs for m in c.models})
    return {
        "prompts": {p: load_prompt(p).full_version for p in PROMPT_IDS},
        "rule_pack": {
            "version": core_v1.PACK_VERSION,
            "source_sha256": {
                Path(m.__file__ or "").name: _sha256(Path(m.__file__ or "").read_bytes())
                for m in (base, core_v1)
            },
        },
        "configs": {
            p.relative_to(REPO_ROOT).as_posix(): _sha256(p.read_bytes())
            for p in sorted(EXPERIMENTS.glob("*.yaml"))
        },
        "sampling": {"temperature": DEFAULT_TEMPERATURE},
        "retrieval": _retrieval_defaults(),
        "catalogue": {
            m: _sha256(
                json.dumps(
                    catalog.get(m).model_dump(mode="json"), sort_keys=True, separators=(",", ":")
                ).encode("utf-8")
            )
            for m in models
        },
        "datasheets": _datasheet_hash(),
        "designs": _design_hashes(configs),
    }


def _mismatch(key: str, expected: Any, actual: Any) -> str:
    if isinstance(expected, dict) and isinstance(actual, dict):
        diff = sorted(k for k in set(expected) | set(actual) if expected.get(k) != actual.get(k))
        return f"{key} changed ({', '.join(diff)}): {HINT}"
    return f"{key} changed: {HINT}"


def test_frozen_experiment_inputs_match_the_committed_hashes() -> None:
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
    actual = current_hashes()
    assert set(actual) == set(expected), f"keys differ: {sorted(set(actual) ^ set(expected))}"
    for key in actual:
        assert actual[key] == expected[key], _mismatch(key, expected[key], actual[key])


def test_expected_hashes_file_lists_every_prompt() -> None:
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
    assert sorted(expected["prompts"]) == sorted(PROMPT_IDS)
    assert expected["designs"], "no design files pinned"
    assert expected["catalogue"], "no catalogue entries pinned"


def test_tree_files_ignores_dotfiles_and_pycache(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / ".DS_Store").write_text("junk")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.txt").write_text("b")
    (tmp_path / "sub" / "__pycache__").mkdir()
    (tmp_path / "sub" / "__pycache__" / "x.pyc").write_text("c")
    assert [p.name for p in _tree_files(tmp_path)] == ["a.txt", "b.txt"]


def test_missing_design_path_fails_with_its_name(tmp_path: Path) -> None:
    config = ExperimentConfig(name="x", designs=[Path("evals/fixtures/kicad/no-such-design")])
    with pytest.raises(AssertionError, match="no-such-design"):
        _design_hashes([config])


def test_mismatch_message_names_the_differing_sub_keys() -> None:
    msg = _mismatch("designs", {"a": "1", "b": "2"}, {"a": "1", "b": "3"})
    assert "designs changed (b)" in msg
    assert "new experiment version" in msg


if __name__ == "__main__":
    EXPECTED.parent.mkdir(parents=True, exist_ok=True)
    EXPECTED.write_text(
        json.dumps(current_hashes(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {EXPECTED}")
