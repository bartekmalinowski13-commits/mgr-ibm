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

from bomagent_agents.prompts import load_prompt
from bomagent_cli.experiment import PROMPT_IDS, ExperimentConfig, kb_snapshot
from bomagent_llm.catalog import load_catalog
from bomagent_rules import core_v1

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
    return sorted(p for p in root.rglob("*") if p.is_file())


def _design_hashes(configs: list[ExperimentConfig]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for config in configs:
        for design in config.designs:
            path = REPO_ROOT / design
            files = _tree_files(path) if path.is_dir() else [path] if path.is_file() else []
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


def current_hashes() -> dict[str, Any]:
    configs = _configs()
    catalog = load_catalog()
    models = sorted({m for c in configs for m in c.models})
    return {
        "prompts": {p: load_prompt(p).full_version for p in PROMPT_IDS},
        "rule_pack": {
            "version": core_v1.PACK_VERSION,
            "source_sha256": _sha256(Path(core_v1.__file__).read_bytes()),
        },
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


def test_frozen_experiment_inputs_match_the_committed_hashes() -> None:
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
    actual = current_hashes()
    assert set(actual) == set(expected), f"keys differ: {sorted(set(actual) ^ set(expected))}"
    for key in actual:
        assert actual[key] == expected[key], f"{key} changed: {HINT}"


def test_expected_hashes_file_lists_every_prompt() -> None:
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
    assert sorted(expected["prompts"]) == sorted(PROMPT_IDS)
    assert expected["designs"], "no design files pinned"
    assert expected["catalogue"], "no catalogue entries pinned"


if __name__ == "__main__":
    EXPECTED.parent.mkdir(parents=True, exist_ok=True)
    EXPECTED.write_text(
        json.dumps(current_hashes(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {EXPECTED}")
