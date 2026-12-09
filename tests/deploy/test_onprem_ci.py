"""Shape of the on-prem compose topology job (``.github/workflows/onprem.yml``, T-43).

The job itself only runs on GitHub (it needs Docker). These checks keep the workflow and
its CI-only files from regressing: pinned actions, the required proofs, no committed secrets.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "onprem.yml"
CI = ROOT / "deploy" / "onprem" / "ci"
TEXT = WORKFLOW.read_text(encoding="utf-8")


class _Loader(yaml.SafeLoader):
    """Safe loader that also reads compose's ``!reset`` tag."""


_Loader.add_constructor("!reset", lambda loader, node: None)
DOC: dict[str, Any] = yaml.load(TEXT, Loader=_Loader)
SMOKE = (CI / "smoke.sh").read_text(encoding="utf-8")


def _triggers() -> dict[str, Any]:
    return DOC[True] if True in DOC else DOC["on"]  # YAML reads `on` as a boolean


def _steps() -> list[dict[str, Any]]:
    return DOC["jobs"]["topology"]["steps"]


def test_triggers_permissions_and_docs_only_skip() -> None:
    assert set(_triggers()) == {"pull_request", "workflow_dispatch"}
    assert DOC["permissions"] == {"contents": "read"}
    assert DOC["jobs"]["topology"]["needs"] == ["changes"]
    assert "docs_only != 'true'" in DOC["jobs"]["topology"]["if"]
    assert "tools/ci_docs_only.py" in TEXT


def test_actions_are_pinned_by_sha() -> None:
    steps = [step for job in DOC["jobs"].values() for step in job["steps"]]
    uses = [step["uses"] for step in steps if "uses" in step]
    assert uses
    for ref in uses:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ref), ref
    for step in steps:
        if step.get("uses", "").startswith("actions/checkout"):
            assert step["with"]["persist-credentials"] is False


def test_the_job_builds_starts_and_uploads_logs() -> None:
    steps = _steps()
    runs = [step.get("run", "").strip() for step in steps]
    assert any("allinone.Dockerfile" in r and "bomagent-allinone:0.1.0" in r for r in runs)
    assert any("generate-secrets.sh" in r for r in runs)
    assert "docker compose version" in runs
    assert "deploy/onprem/ci/up.sh" in runs
    assert "deploy/onprem/ci/smoke.sh" in runs
    assert runs.index("deploy/onprem/ci/up.sh") < runs.index("deploy/onprem/ci/smoke.sh")
    upload = [s for s in steps if s.get("uses", "").startswith("actions/upload-artifact")]
    assert [s["if"] for s in upload] == ["failure()"]
    (promtool,) = [r for r in runs if "promtool" in r]
    assert re.search(r"prom/prometheus:v[\d.]+@sha256:[0-9a-f]{64}", promtool)
    assert "check rules" in promtool
    assert (CI / "dc.sh").read_text(encoding="utf-8").count("--profile keycloak") == 1
    up = (CI / "up.sh").read_text(encoding="utf-8")
    code = [ln for ln in up.splitlines() if not ln.lstrip().startswith("#")]
    assert not any("--wait" in ln for ln in code)
    assert "up -d --wait" not in TEXT
    assert "clamav" in up
    assert "for attempt in 1 2" in up


def test_passwords_are_generated_masked_and_never_traced() -> None:
    for name in ("CI_USER_A_PASSWORD", "CI_USER_B_PASSWORD", "CI_KEYCLOAK_ADMIN_PASSWORD"):
        assert name in TEXT
    assert "::add-mask::" in TEXT
    for script in [*CI.glob("*.sh"), WORKFLOW]:
        body = script.read_text(encoding="utf-8")
        assert "set -x" not in body, script.name
        assert "bash -x" not in body, script.name
    gitignore = (ROOT / "deploy" / "onprem" / ".gitignore").read_text(encoding="utf-8")
    assert "ci/realm.json" in gitignore


def test_the_shipped_bundle_is_not_weakened_by_the_ci_overlay() -> None:
    base = (ROOT / "deploy" / "onprem" / "compose.yaml").read_text(encoding="utf-8")
    assert 'BOMAGENT_ALLOW_ORGANIZATION_CREATION: "false"' in base
    assert "ALLOW_FAKE_LLM" not in base
    assert "directAccessGrants" not in base


def test_the_smoke_script_proves_each_property() -> None:
    assert SMOKE.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in SMOKE
    assert os.access(CI / "smoke.sh", os.X_OK)
    for needle in (
        "/readyz",
        "bomagent-ops check",
        "airgap-check --strict",
        "create_connection",  # the egress probe
        "EICAR",
        "file.rejected",
        "404",  # org B on org A's project
    ):
        assert needle in SMOKE, needle


def test_ci_override_uses_the_fake_provider_and_no_shipped_secret() -> None:
    override = yaml.load((CI / "compose.ci.yaml").read_text(encoding="utf-8"), Loader=_Loader)
    for service in ("web", "worker"):
        env = override["services"][service]["environment"]
        assert env["BOMAGENT_ALLOW_FAKE_LLM"] == "true"
    text = (CI / "compose.ci.yaml").read_text(encoding="utf-8")
    for service in ("web", "worker"):  # removed inline per service, not through an anchor
        env = override["services"][service]["environment"]
        assert env["BOMAGENT_LLM_GATEWAY_URL"] is None
        assert env["BOMAGENT_LLM_GATEWAY_KEY_FILE"] is None
    assert "&fake" not in text
    assert "*fake" not in text
    assert "BOMAGENT_PUBLIC_HOSTNAME" in (CI / "ci.env").read_text(encoding="utf-8")


def test_realm_template_has_two_users_and_only_placeholder_passwords() -> None:
    raw = (CI / "realm.template.json").read_text(encoding="utf-8")
    realm = json.loads(raw)
    users = realm["users"]
    assert len(users) == 2
    for user in users:
        (cred,) = user["credentials"]
        assert re.fullmatch(r"\$\{CI_USER_[AB]_PASSWORD\}", cred["value"]), cred["value"]
        assert user["emailVerified"] is True
    (client,) = realm["clients"]
    assert client["publicClient"] is True
    assert client["directAccessGrantsEnabled"] is True
    assert "ci" in realm["realm"]  # direct grants exist only in the CI realm
