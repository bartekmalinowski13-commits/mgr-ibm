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


def test_triggers_and_docs_only_skip() -> None:
    triggers = DOC[True] if True in DOC else DOC["on"]  # YAML reads `on` as a boolean
    assert {"pull_request", "workflow_dispatch"} <= set(triggers)
    assert "tools/ci_docs_only.py" in TEXT
    job = DOC["jobs"]["topology"]
    assert "docs_only" in job["if"]
    assert DOC["permissions"] == {"contents": "read"}


def test_actions_are_pinned_by_sha() -> None:
    uses = re.findall(r"uses:\s*(\S+)", TEXT)
    assert uses
    for ref in uses:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ref), ref


def test_the_job_builds_starts_and_uploads_logs() -> None:
    assert "deploy/docker/allinone.Dockerfile" in TEXT
    assert "bomagent-allinone:0.1.0" in TEXT
    assert "generate-secrets.sh" in TEXT
    assert "up -d --wait" in TEXT
    assert "--profile keycloak" in (CI / "dc.sh").read_text(encoding="utf-8")
    assert "smoke.sh" in TEXT
    assert "if: failure()" in TEXT
    assert "upload-artifact" in TEXT
    assert "prom/prometheus" in TEXT
    assert "promtool check rules" in TEXT
    assert "deploy/onprem/prometheus/alerts.yaml" in TEXT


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
    assert "!reset" in text  # the gateway URL and key are removed, not faked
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
