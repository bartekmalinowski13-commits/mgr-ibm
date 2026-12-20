"""The committed OpenAPI contract must match what the code generates (ADR-0015)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bomagent_api.app import openapi_document

CONTRACT = Path(__file__).resolve().parents[1] / "openapi.json"
HINT = "services/api/openapi.json is stale: run `just openapi` and commit"


def _diff(committed: dict[str, Any], generated: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for section in ("paths", "components"):
        a, b = committed.get(section, {}), generated.get(section, {})
        if section == "components":
            for kind in sorted(set(a) | set(b)):
                a_k, b_k = a.get(kind, {}), b.get(kind, {})
                out += [
                    f"components.{kind}.{n}"
                    for n in sorted(set(a_k) | set(b_k))
                    if a_k.get(n) != b_k.get(n)
                ]
        else:
            out += [f"paths.{p}" for p in sorted(set(a) | set(b)) if a.get(p) != b.get(p)]
    out += [
        k
        for k in sorted(set(committed) | set(generated))
        if k not in ("paths", "components") and committed.get(k) != generated.get(k)
    ]
    return out


def test_committed_openapi_matches_generated() -> None:
    committed = json.loads(CONTRACT.read_text(encoding="utf-8"))
    # Same code path and settings as the `just openapi` recipe (bomagent_api.openapi).
    generated = json.loads(json.dumps(openapi_document(), sort_keys=True))
    assert committed == generated, f"{HINT}. Differences: {_diff(committed, generated)[:20]}"


def test_detects_a_modified_contract() -> None:
    generated = json.loads(json.dumps(openapi_document(), sort_keys=True))
    modified = json.loads(json.dumps(generated))
    modified["paths"].pop(next(iter(modified["paths"])))
    assert modified != generated
    assert _diff(modified, generated)
