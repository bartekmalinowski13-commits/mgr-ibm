"""Static checks of the on-prem compose bundle (``deploy/onprem``).

Pure YAML/text checks: ``docker compose config`` needs images, which CI of this test does not
pull. They keep the properties a customer's security review looks at from regressing:
secrets only from files, hardened containers, one published entry point, no dev-only services
and no setting name that the code does not know.
"""

from __future__ import annotations

import re
import stat
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

from bomagent_common.config import KNOWN_DEFAULT_SECRETS

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / "deploy" / "onprem"
COMPOSE_TEXT = (BUNDLE / "compose.yaml").read_text(encoding="utf-8")
COMPOSE: dict[str, Any] = yaml.safe_load(COMPOSE_TEXT)
SERVICES: dict[str, dict[str, Any]] = COMPOSE["services"]
APP_IMAGE_PREFIX = "bomagent-allinone:"
SECRET_NAME = re.compile(r"PASSWORD|KEY|SECRET|TOKEN")
VAULT_REF = re.compile(r"^\$\$\{vault\.[a-z0-9_]+\}$")  # Keycloak's own secret mechanism


def _app_services() -> dict[str, dict[str, Any]]:
    return {
        n: s for n, s in SERVICES.items() if str(s.get("image", "")).startswith(APP_IMAGE_PREFIX)
    }


def _environment(service: dict[str, Any]) -> dict[str, str]:
    env = service.get("environment") or {}
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env)
    return {str(k): str(v) for k, v in env.items()}


def test_the_bundle_has_the_expected_services_and_profiles() -> None:
    assert {"postgres", "migrate", "web", "worker", "proxy"} <= set(SERVICES)
    assert set(_app_services()) == {"migrate", "web", "worker"}
    profiles = {n: s.get("profiles") for n, s in SERVICES.items() if s.get("profiles")}
    assert profiles == {
        "clamav": ["clamd"],
        "ollama": ["ollama"],
        "vllm": ["vllm"],
        "keycloak": ["keycloak"],
    }
    assert _environment(SERVICES["web"])["BOMAGENT_ROLE"] == "web"
    assert _environment(SERVICES["worker"])["BOMAGENT_ROLE"] == "worker"


def test_no_default_secret_values() -> None:
    assert ":-" not in COMPOSE_TEXT, "no ${VAR:-default} fallback: a missing value must fail"
    env_example = (BUNDLE / ".env.example").read_text(encoding="utf-8")
    env_values = [(k, v) for s in SERVICES.values() for k, v in _environment(s).items()]
    for key, value in env_values:
        if SECRET_NAME.search(key) and not key.endswith("_FILE"):
            assert value not in KNOWN_DEFAULT_SECRETS, key
        if "://" in value:
            assert urlsplit(value).password not in KNOWN_DEFAULT_SECRETS, key
    for key, value in re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", env_example, re.MULTILINE):
        assert value not in KNOWN_DEFAULT_SECRETS, key


def test_every_app_service_is_hardened() -> None:
    for name, service in _app_services().items():
        assert service.get("read_only") is True, name
        assert service.get("cap_drop") == ["ALL"], name
        assert "no-new-privileges:true" in service.get("security_opt", []), name
        assert service.get("user") == "10001:10001", name
        assert service.get("mem_limit"), name
        assert "/tmp" in (service.get("tmpfs") or []), name
        if service.get("restart") != "no":  # the one-shot migrate job needs no probe
            assert service.get("healthcheck", {}).get("test"), name
    for name, service in SERVICES.items():
        assert "no-new-privileges:true" in service.get("security_opt", []), name
        assert service.get("mem_limit"), name
        logging = service.get("logging", {})
        assert logging.get("driver") == "json-file", name
        assert {"max-size", "max-file"} <= set(logging.get("options", {})), name


def test_secrets_come_from_files() -> None:
    declared = set(COMPOSE["secrets"])
    for secret in COMPOSE["secrets"].values():
        assert set(secret) == {"file"}
        assert secret["file"].startswith("./secrets/")
    for name, service in SERVICES.items():
        for key, value in _environment(service).items():
            if not SECRET_NAME.search(key):
                continue
            assert key.endswith("_FILE") or VAULT_REF.match(value), f"{name}: {key}"
            if key.endswith("_FILE"):
                assert value.startswith("/run/secrets/"), f"{name}: {key}"
                assert value.removeprefix("/run/secrets/") in declared
        for used in service.get("secrets", []):
            assert (used if isinstance(used, str) else used["source"]) in declared, name
        for value in _environment(service).values():  # no credentials inside a URL
            assert not re.search(r"://[^/\s:@$]+:[^/\s@$]+@", value), name
    assert "BOMAGENT_DATABASE_URL_FILE" in _environment(SERVICES["web"])
    assert "BOMAGENT_PLATFORM_DATABASE_URL_FILE" in _environment(SERVICES["worker"])


def test_only_the_proxy_publishes_ports() -> None:
    for name, service in SERVICES.items():
        assert not service.get("ports") or name == "proxy", name
        assert "network_mode" not in service, name
    published = [str(p) for p in SERVICES["proxy"]["ports"]]
    assert sorted(p.split(":")[-1].split("/")[0] for p in published) == ["443", "80"]
    # workers and the database never sit on the network that reaches the LAN
    for name in ("worker", "postgres", "migrate"):
        assert "edge" not in SERVICES[name]["networks"], name
    assert COMPOSE["networks"]["backend"]["internal"] is True
    assert COMPOSE["networks"]["db"]["internal"] is True


def test_the_application_settings_are_the_on_prem_ones() -> None:
    for name in ("web", "worker"):
        env = _environment(SERVICES[name])
        assert env["BOMAGENT_ENVIRONMENT"] == "prod"
        assert env["BOMAGENT_QUEUE_BACKEND"] == "postgres"
        assert env["BOMAGENT_EGRESS_POLICY"] == "local-only"
        assert env["BOMAGENT_AUTH_MODE"] == "oidc"
        assert env["BOMAGENT_OBJECT_STORE_DIR"] == "/var/lib/bomagent/objects"
        assert env["BOMAGENT_CLIENT_IP_HEADER"] == "X-Real-IP"
    assert _environment(SERVICES["web"])["BOMAGENT_AUDIT_ANCHOR_DIR"] == "/var/lib/bomagent/anchors"
    assert "X-Real-IP" in (BUNDLE / "Caddyfile").read_text(encoding="utf-8")


def test_no_aws_emulator_or_dev_only_services() -> None:
    forbidden = ("moto", "otel-lgtm", "langfuse", "clickhouse", "litellm", "localstack", "valkey")
    for name, service in SERVICES.items():
        for word in forbidden:
            assert word not in name, (name, word)
            assert word not in str(service.get("image", "")), (name, word)
    assert "AWS_ACCESS_KEY_ID" not in COMPOSE_TEXT


def test_images_have_explicit_tags() -> None:
    for name, service in SERVICES.items():
        image = str(service["image"])
        assert "@" in image or ":" in image.rsplit("/", 1)[-1], name
        tag = image.rsplit(":", 1)[-1]
        assert tag not in {"latest", "stable", "main", "edge"}, name
    assert "pin by digest at release" in COMPOSE_TEXT


def _without_comments(text: str) -> str:
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))


def _known_settings_source() -> str:
    parts = [
        p.read_text(encoding="utf-8", errors="replace")
        for pattern in ("packages/py/*/src", "services/*/src")
        for src in ROOT.glob(pattern)
        for p in src.rglob("*.py")
    ]
    return "\n".join(parts)


def test_every_bomagent_setting_exists_in_the_code() -> None:
    source = _known_settings_source()
    names = {k for s in SERVICES.values() for k in _environment(s) if k.startswith("BOMAGENT_")}
    # plus the variables the migrate wrapper exports (read from the environment by name)
    names |= set(re.findall(r"\bBOMAGENT_[A-Z0-9_]+\b", _without_comments(COMPOSE_TEXT)))
    names -= {"BOMAGENT_PUBLIC_HOSTNAME", "BOMAGENT_IDP_HOSTNAME"}  # compose-level, not settings
    unknown = []
    for name in sorted(names):
        base = name.removeprefix("BOMAGENT_").removesuffix("_FILE")
        field = re.search(rf"^\s+{base.lower()}\s*:", source, re.MULTILINE)
        literal = f"BOMAGENT_{base}" in source
        if not (field or literal):
            unknown.append(name)
    assert not unknown, f"settings the code does not know: {unknown}"


def test_env_example_and_compose_agree() -> None:
    example = (BUNDLE / ".env.example").read_text(encoding="utf-8")
    defined = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", example, re.MULTILINE))
    used = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)[^}]*\}", COMPOSE_TEXT))
    caddy = set(re.findall(r"\{\$([A-Z][A-Z0-9_]*)\}", (BUNDLE / "Caddyfile").read_text()))
    assert used <= defined, f"used but not in .env.example: {sorted(used - defined)}"
    assert defined <= used | caddy | {"COMPOSE_PROFILES"}, sorted(defined - used - caddy)
    assert "BOMAGENT_CA_BUNDLE" not in COMPOSE["services"]["web"].get("environment", {})


def test_generate_secrets_script_uses_a_csprng_and_mode_600() -> None:
    script = BUNDLE / "generate-secrets.sh"
    text = script.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in text
    assert "openssl rand" in text
    assert "$RANDOM" not in text
    assert "/dev/urandom" not in text
    assert "umask 077" in text
    assert "chmod 600" in text
    assert "--force" in text
    assert not re.search(r"\becho\b[^\n]*\$\{?(pw|password|secret|value)", text)
    assert script.stat().st_mode & stat.S_IXUSR
    for secret in COMPOSE["secrets"].values():
        assert Path(secret["file"]).name in text, secret["file"]


def test_the_readme_covers_the_operator_steps() -> None:
    readme = (BUNDLE / "README.md").read_text(encoding="utf-8")
    for needle in (
        "generate-secrets.sh",
        "airgap-check --strict",
        "bomagent-ops bundle",
        "docker compose logs",
        "first sign-in",
        "BOMAGENT_CA_BUNDLE",
    ):
        assert needle.lower() in readme.lower(), needle


@pytest.mark.parametrize("name", [".gitignore", "Caddyfile", ".env.example"])
def test_bundle_files_exist(name: str) -> None:
    assert (BUNDLE / name).is_file()
