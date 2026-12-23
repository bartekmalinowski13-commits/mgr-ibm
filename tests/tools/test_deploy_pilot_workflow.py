"""The pilot deploy must only ever be started by a person, from main (CLAUDE.md rule 6)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/deploy-pilot.yml"


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def test_only_a_person_can_start_it_and_only_from_main():
    wf = _workflow()
    on = wf.get("on", wf.get(True))  # PyYAML reads the bare key `on` as True
    assert list(on) == ["workflow_dispatch"]
    assert on["workflow_dispatch"]["inputs"]["confirm"]["required"] is True
    assert wf["jobs"]["deploy"]["if"] == "github.ref == 'refs/heads/main'"


def test_the_token_never_reaches_a_third_party_action():
    steps = _workflow()["jobs"]["deploy"]["steps"]
    for step in steps:
        if "uses" in step:
            assert "FLY_API_TOKEN" not in str(step)
            assert re.search(r"@[0-9a-f]{40}$", step["uses"])
    assert "FLY_API_TOKEN" not in str(_workflow()["jobs"]["deploy"].get("env", {}))


def test_it_deploys_the_app_of_the_fly_config():
    fly = ROOT / "deploy/supabase/fly.toml"
    app = tomllib.loads(fly.read_text())["app"]
    text = WORKFLOW.read_text()
    assert "--config deploy/supabase/fly.toml" in text
    assert f'"$CONFIRM" != "{app}"' in text
    assert f"https://{app}.fly.dev/readyz" in text
