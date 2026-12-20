"""Static checks of the Helm chart (``deploy/helm/bomagent``).

``helm`` is not required: values.yaml is parsed as YAML and the templates are checked as text for
the security-relevant shape (they are Go templates, not YAML). When ``helm`` is on PATH the chart
is also rendered and the rendered objects are checked; CI (workflow ``helm``) additionally runs
``helm lint`` and kube-linter.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from bomagent_common.config import KNOWN_DEFAULT_SECRETS

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "deploy" / "helm" / "bomagent"
TEMPLATES = CHART / "templates"
VALUES: dict[str, Any] = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))
SECRET_NAME = re.compile(r"PASSWORD|KEY|SECRET|TOKEN|URL", re.IGNORECASE)
APP_WORKLOADS = ("web.yaml", "worker.yaml", "migrate-job.yaml")


def _text(name: str) -> str:
    """One template file alone: assertions must hold in that file, not via shared helpers."""
    return (TEMPLATES / name).read_text(encoding="utf-8")


def _helpers() -> str:
    return (TEMPLATES / "_helpers.tpl").read_text(encoding="utf-8")


def _walk(node: Any, path: str = "") -> list[tuple[str, Any]]:
    if isinstance(node, dict):
        return [x for k, v in node.items() for x in _walk(v, f"{path}.{k}" if path else str(k))]
    if isinstance(node, list):
        return [x for i, v in enumerate(node) for x in _walk(v, f"{path}[{i}]")]
    return [(path, node)]


def test_chart_metadata() -> None:
    chart = yaml.safe_load((CHART / "Chart.yaml").read_text(encoding="utf-8"))
    assert chart["apiVersion"] == "v2"
    assert chart["name"] == "bomagent"
    assert chart["type"] == "application"
    assert (CHART / "README.md").is_file()


def test_single_replica_of_each_workload() -> None:
    assert VALUES["web"]["replicas"] == 1
    assert VALUES["worker"]["replicas"] == 1
    assert VALUES["clamav"]["enabled"] is True  # scanning is required (compose does the same)


def test_no_inline_secrets_in_values() -> None:
    """Secrets live in an existing Secret, never in values; no default passwords or keys."""
    assert VALUES["existingSecret"] == ""
    for path, value in _walk(VALUES):
        leaf = path.rsplit(".", 1)[-1]
        if path.startswith("secretKeys."):
            continue  # names of keys inside the existing Secret, not values
        if re.search(r"PASSWORD|SECRET|TOKEN", leaf, re.IGNORECASE) and leaf != "existingSecret":
            assert value in ("", None), f"{path}: a secret value in values.yaml"
        if isinstance(value, str):
            assert value not in KNOWN_DEFAULT_SECRETS, path
            assert not re.search(r"://[^/\s:@]+:[^/\s@]+@", value), f"credentials in URL: {path}"
    assert set(VALUES["secretKeys"]) >= {
        "appDatabaseUrl",
        "platformDatabaseUrl",
        "llmGatewayKey",
        "adminDatabaseUrl",
        "migratorDatabaseUrl",
        "migratorPassword",
        "appPassword",
        "platformPassword",
    }


def test_templates_pass_secrets_as_files_only() -> None:
    """Secrets reach the pods as *_FILE paths under /run/secrets, never as plain env values."""
    for path in TEMPLATES.iterdir():
        text = path.read_text(encoding="utf-8")
        for name in re.findall(r"name:\s*(BOMAGENT_[A-Z0-9_]+)", text):
            if (
                re.search(r"PASSWORD|KEY|SECRET|TOKEN|DATABASE_URL", name)
                and "API_KEY_MAX" not in name
            ):
                assert name.endswith("_FILE"), f"{path.name}: {name}"
    assert "mountPath: /run/secrets" in _text("web.yaml")
    assert "mountPath: /run/secrets" in _text("worker.yaml")
    assert "secretKeyRef" not in "".join(p.read_text(encoding="utf-8") for p in TEMPLATES.iterdir())
    for path in TEMPLATES.glob("*.yaml"):
        assert not re.search(r"^kind:\s*Secret\s*$", path.read_text(encoding="utf-8"), re.M), path


def test_pod_security_defaults() -> None:
    pod = VALUES["podSecurityContext"]
    assert pod["runAsNonRoot"] is True
    assert pod["runAsUser"] == 10001
    assert pod["seccompProfile"] == {"type": "RuntimeDefault"}
    container = VALUES["containerSecurityContext"]
    assert container["allowPrivilegeEscalation"] is False
    assert container["readOnlyRootFilesystem"] is True
    assert container["capabilities"] == {"drop": ["ALL"]}
    assert container["privileged"] is False


@pytest.mark.parametrize("name", APP_WORKLOADS)
def test_app_templates_use_the_hardened_contexts(name: str) -> None:
    text = _text(name)
    assert "podSecurityContext" in text
    assert "containerSecurityContext" in text
    assert "automountServiceAccountToken: false" in text
    assert "mountPath: /tmp" in text or 'include "bomagent.commonMounts"' in text
    assert "mountPath: /tmp" in text or "mountPath: /tmp" in _helpers()  # read-only root: /tmp
    assert "resources:" in text
    assert "privileged: true" not in text
    assert "hostNetwork" not in text


def test_resources_are_requested_and_limited() -> None:
    for key in ("web", "worker", "migrate", "clamav"):
        resources = VALUES[key]["resources"]
        assert resources["requests"]["cpu"], key
        assert resources["requests"]["memory"], key
        assert resources["limits"]["memory"], key


def test_probes() -> None:
    web, worker = _text("web.yaml"), _text("worker.yaml")
    assert "/readyz" in web
    assert "readinessProbe" in web
    assert "/healthz" in web
    assert "livenessProbe" in web
    assert "/healthz" in worker
    assert "livenessProbe" in worker
    assert "BOMAGENT_ROLE" in web
    assert "BOMAGENT_ROLE" in worker


def test_migrate_runs_as_a_hook_job() -> None:
    text = _text("migrate-job.yaml")
    assert "kind: Job" in text
    assert "helm.sh/hook" in text
    assert "pre-install,pre-upgrade" in text
    assert "bootstrap" in text
    assert "migrate" in text
    assert "restartPolicy: Never" in text or "restartPolicy: OnFailure" in text


def test_image_is_pinned_not_latest() -> None:
    assert VALUES["image"]["tag"] not in ("", "latest")
    assert VALUES["clamav"]["image"]["tag"] not in ("", "latest")
    assert VALUES["image"]["pullPolicy"] == "IfNotPresent"


def test_network_policy_is_default_deny_with_an_egress_allowlist() -> None:
    values = VALUES["networkPolicy"]
    assert values["enabled"] is True
    text = _text("networkpolicy.yaml")
    deny = text.split("---")[0]
    assert 'policyTypes: ["Ingress", "Egress"]' in deny
    assert "egress:" not in deny, "default deny allows nothing"
    assert "ingress:" not in deny, "default deny allows nothing"
    for source in ("database", "llm", "idp", "clamd", "clamavUpdates"):
        assert values["egress"][source] == [], (
            f"{source}: no destination unless the operator sets one"
        )
    assert "0.0.0.0/0" not in text, "no wide-open egress rule in the template"
    assert "0.0.0.0/0" not in (CHART / "values.yaml").read_text(encoding="utf-8")
    assert "port: 53" in text  # DNS only to the cluster resolver
    assert "app.kubernetes.io/component: clamav" in text  # the scanner is reachable in-release


def test_object_store_and_anchors_use_volumes() -> None:
    assert VALUES["persistence"]["objects"]["size"]
    assert VALUES["persistence"]["anchors"]["size"]
    assert "BOMAGENT_OBJECT_STORE_DIR" in _helpers()
    assert "mountPath: /var/lib/bomagent/objects" in _text("web.yaml")
    assert "mountPath: /var/lib/bomagent/objects" in _text("worker.yaml")
    assert "BOMAGENT_AUDIT_ANCHOR_DIR" in _text("web.yaml")


def test_config_mirrors_the_compose_bundle() -> None:
    compose = yaml.safe_load((ROOT / "deploy" / "onprem" / "compose.yaml").read_text("utf-8"))
    compose_names = set(compose["x-app-env"]) | {"BOMAGENT_ROLE", "BOMAGENT_AUDIT_ANCHOR_DIR"}
    chart_text = "".join(p.read_text(encoding="utf-8") for p in TEMPLATES.iterdir())
    missing = {n for n in compose_names if n not in chart_text and n != "BOMAGENT_CA_BUNDLE"}
    assert not missing, f"settings of the compose bundle absent from the chart: {sorted(missing)}"
    for name, value in (
        ("BOMAGENT_EGRESS_POLICY", "local-only"),
        ("BOMAGENT_MALWARE_SCAN_REQUIRED", "true"),
        ("BOMAGENT_ENVIRONMENT", "prod"),
        ("BOMAGENT_AUTH_MODE", "oidc"),
        ("BOMAGENT_QUEUE_BACKEND", "postgres"),
    ):
        assert re.search(rf'name: {name}\n\s+value: "?{value}"?\n', chart_text), name


def test_ci_workflow_pins_actions_and_lints_the_chart() -> None:
    text = (ROOT / ".github" / "workflows" / "helm.yml").read_text(encoding="utf-8")
    for use in re.findall(r"uses:\s*(\S+)", text):
        assert re.search(r"@[0-9a-f]{40}$", use), f"action not pinned by SHA: {use}"
    assert "helm lint" in text
    assert "helm template" in text
    assert "kube-linter" in text


def test_clamav_seeds_the_signature_volume_from_the_image() -> None:
    """An empty volume hides the signatures baked into the image: an init container seeds it."""
    text = _text("clamav.yaml")
    assert "initContainers:" in text
    assert "cp -a /var/lib/clamav/. /mnt/db/" in text
    assert '[ -z "$(ls -A /mnt/db)" ]' in text  # only when the volume is empty
    assert text.count("readOnlyRootFilesystem: {{ .Values.clamav.readOnlyRootFilesystem }}") == 2
    assert text.count('drop: ["ALL"]') == 2  # both containers
    assert VALUES["clamav"]["persistence"]["enabled"] is False
    assert VALUES["clamav"]["persistence"]["size"]
    assert "claimName" in text  # optional PVC for the signature directory
    readme = (CHART / "README.md").read_text(encoding="utf-8")
    assert "clamavUpdates" in readme
    assert "air gap" in readme.lower()


def test_clamd_address_is_required_without_the_chart_scanner() -> None:
    helpers = _helpers()
    assert "config.clamdAddr is required when clamav.enabled is false" in helpers


def test_web_ingress_default_is_not_any_namespace() -> None:
    source = VALUES["networkPolicy"]["ingress"]["from"]
    assert source != [{"namespaceSelector": {}}]
    assert all(item["namespaceSelector"].get("matchLabels") for item in source)


def test_empty_catalogue_enable_renders_an_empty_list() -> None:
    assert "enable: []" in _text("configmap.yaml")


def test_kube_linter_exclusions_have_reasons() -> None:
    config = yaml.safe_load((CHART / "ci" / "kube-linter.yaml").read_text(encoding="utf-8"))
    assert "minimum-three-replicas" in config["checks"]["exclude"]
    text = (CHART / "ci" / "kube-linter.yaml").read_text(encoding="utf-8")
    for check in config["checks"]["exclude"]:
        line = next(x for x in text.splitlines() if x.strip().startswith(f"- {check}"))
        assert "#" in line, f"{check}: give a reason"
    workflow = (ROOT / ".github" / "workflows" / "helm.yml").read_text(encoding="utf-8")
    assert "--namespace bomagent" in workflow
    assert "BOMAGENT_HELM_TESTS" in workflow
    assert "test_rendered_chart_is_hardened" in workflow


@pytest.mark.skipif(
    os.environ.get("BOMAGENT_HELM_TESTS") != "1",
    reason="set BOMAGENT_HELM_TESTS=1 (needs helm on PATH) to render the chart; helm.yml does",
)
def test_rendered_chart_is_hardened() -> None:
    assert shutil.which("helm"), "BOMAGENT_HELM_TESTS=1 needs helm on PATH"
    args = [
        "helm", "template", "rel", str(CHART),
        "--set", "existingSecret=bomagent-secrets",
        "--set", "config.oidc.issuer=https://idp.example.internal/realms/x",
        "--set", "config.oidc.clientId=bomagent",
        "--set", "config.oidc.redirectUri=https://bom.example.internal/auth/callback",
        "--set", "config.oidc.jwksUrl=https://idp.example.internal/realms/x/certs",
        "--set", "config.oidc.audience=bomagent",
        "--set", "config.llmGatewayUrl=http://ollama.example.internal:11434",
        "--set", "config.embeddingModel=bge-m3",
        "--set", "config.auditIpMode=truncated",
    ]  # fmt: skip
    out = subprocess.run(args, capture_output=True, text=True, check=True).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    kinds = {d["kind"] for d in docs}
    assert {"Deployment", "Job", "Service", "NetworkPolicy", "ConfigMap"} <= kinds
    for doc in docs:
        if doc["kind"] not in ("Deployment", "Job"):
            continue
        spec = doc["spec"]["template"]["spec"]
        assert spec["securityContext"]["runAsNonRoot"] is True
        for container in spec["containers"]:
            sc = container["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False
            assert sc["capabilities"]["drop"] == ["ALL"]
            assert container["resources"]["limits"]["memory"]
            if "clamav" not in doc["metadata"]["name"]:
                assert sc["readOnlyRootFilesystem"] is True
    for doc in docs:
        assert doc["kind"] != "Secret", "the chart never creates a Secret"
