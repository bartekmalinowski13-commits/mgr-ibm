"""Static checks of the on-prem compose bundle (``deploy/onprem``).

Pure YAML/text checks: ``docker compose config`` needs images, which CI of this test does not
pull. They keep the properties a customer's security review looks at from regressing:
secrets only from files, hardened containers, one published entry point, no dev-only services
and no setting name that the code does not know.
"""

from __future__ import annotations

import os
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
    assert set(_app_services()) == {"migrate", "web", "worker", "parser"}
    profiles = {n: s.get("profiles") for n, s in SERVICES.items() if s.get("profiles")}
    assert profiles == {  # clamav is part of the default stack: scanning is required
        "ollama": ["ollama"],
        "vllm": ["vllm"],
        "keycloak": ["keycloak"],
    }
    assert _environment(SERVICES["web"])["BOMAGENT_ROLE"] == "web"
    assert _environment(SERVICES["worker"])["BOMAGENT_ROLE"] == "worker"
    assert _environment(SERVICES["parser"])["BOMAGENT_ROLE"] == "parser"


def test_a_real_malware_scanner_is_required_and_part_of_the_default_stack() -> None:
    assert not SERVICES["clamav"].get("profiles")
    for name in ("web", "worker"):
        assert _environment(SERVICES[name])["BOMAGENT_MALWARE_SCAN_REQUIRED"] == "true", name
    # only the worker scans uploads; the web role consumes no queue
    assert SERVICES["worker"]["depends_on"]["clamav"] == {"condition": "service_healthy"}
    assert "clamav" not in SERVICES["web"]["depends_on"]
    assert (
        _environment(SERVICES["worker"])["BOMAGENT_MALWARE_SCAN_CLAMD_ADDR"]
        == "${BOMAGENT_MALWARE_SCAN_CLAMD_ADDR-tcp://clamav:3310}"
    )
    assert (
        _environment(SERVICES["clamav"])["CLAMAV_NO_FRESHCLAMD"] == "${CLAMAV_NO_FRESHCLAMD-false}"
    )
    example = (BUNDLE / ".env.example").read_text(encoding="utf-8")
    assert "BOMAGENT_MALWARE_SCAN_CLAMD_ADDR=tcp://clamav:3310" in example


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


def test_log_rotation_options_are_pinned() -> None:
    assert COMPOSE["x-logging"] == {
        "driver": "json-file",
        "options": {"max-size": "10m", "max-file": "5"},
    }


def test_secrets_come_from_files() -> None:
    declared = set(COMPOSE["secrets"])
    for secret in COMPOSE["secrets"].values():
        assert set(secret) == {"file"}
        assert secret["file"].startswith("./secrets/")
    for name, service in SERVICES.items():
        for key, value in _environment(service).items():
            if not SECRET_NAME.search(key) or key.endswith("_DAYS"):
                continue
            assert key.endswith("_FILE") or VAULT_REF.match(value), f"{name}: {key}"
            if key.endswith("_FILE"):
                assert value.startswith("/run/secrets/"), f"{name}: {key}"
                assert value.removeprefix("/run/secrets/") in declared
        for used in service.get("secrets", []):
            assert (used if isinstance(used, str) else used["source"]) in declared, name
        for value in _environment(service).values():  # no credentials inside a URL
            assert not re.search(r"://[^/\s:@]+:[^/\s@]+@", value), name
    assert "BOMAGENT_DATABASE_URL_FILE" in _environment(SERVICES["web"])
    assert "BOMAGENT_PLATFORM_DATABASE_URL_FILE" in _environment(SERVICES["worker"])


def test_only_the_proxy_publishes_ports() -> None:
    for name, service in SERVICES.items():
        assert not service.get("ports") or name == "proxy", name
        assert "network_mode" not in service or name == "parser", name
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
        assert env["BOMAGENT_QUEUE_NOTIFY"] == "true"
        assert env["BOMAGENT_EGRESS_POLICY"] == "local-only"
        assert env["BOMAGENT_AUTH_MODE"] == "oidc"
        assert env["BOMAGENT_OBJECT_STORE_DIR"] == "/var/lib/bomagent/objects"
        assert env["BOMAGENT_CLIENT_IP_HEADER"] == "X-Real-IP"
    # the on-prem UI offers no A/B variant choice (the thesis experiment is not a product feature)
    assert _environment(SERVICES["web"])["BOMAGENT_RESEARCH_MODE"] == "false"
    assert _environment(SERVICES["web"])["BOMAGENT_AUDIT_ANCHOR_DIR"] == "/var/lib/bomagent/anchors"
    caddyfile = (BUNDLE / "Caddyfile").read_text(encoding="utf-8")
    assert "header_up X-Real-IP {client_ip}" in caddyfile
    assert "{remote_host}" not in caddyfile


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
        if src.parent.name != "cli"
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


# --------------------------------------------------------------------- "would it start"
DOCKERFILE = (ROOT / "deploy" / "docker" / "allinone.Dockerfile").read_text(encoding="utf-8")
PLACEHOLDER = re.compile(r"\$\{([A-Z][A-Z0-9_]*)(?::\?[^}]*|-[^}]*)?\}")


def _env_file_values() -> dict[str, str]:
    text = (BUNDLE / ".env.example").read_text(encoding="utf-8")
    return dict(re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", text, re.MULTILINE))


def _resolved_environment(
    service: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    """The environment of a service as the container would see it: ``${VAR}`` filled from
    .env.example, ``*_FILE`` secrets pointing at temporary files with plausible content, the
    shipped catalogue override mapped from its mount to the host file."""
    values = _env_file_values()
    mounts = {
        v.split(":")[1]: v.split(":")[0] for v in SERVICES[service].get("volumes", []) if "./" in v
    }
    out: dict[str, str] = {}
    for key, raw in _environment(SERVICES[service]).items():
        value = PLACEHOLDER.sub(lambda m: values.get(m.group(1), ""), raw)
        if key.endswith("_FILE"):
            path = tmp_path / key
            kind = "postgresql+psycopg://u:3f9a@postgres:5432/bomagent" if "URL" in key else "3f9a"
            path.write_text(kind + "\n", encoding="utf-8")
            value = str(path)
        elif value in mounts:
            value = str((BUNDLE / mounts[value]).resolve())
        out[key] = value
    for name in [n for n in os.environ if n.startswith("BOMAGENT_")]:
        monkeypatch.delenv(name)
    for key, value in out.items():
        monkeypatch.setenv(key, value)
    return out


@pytest.mark.parametrize("service", ["web", "worker"])
def test_the_settings_of_the_bundle_pass_the_startup_checks(
    service: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bomagent_allinone.app import Settings, effective_settings
    from bomagent_api.app import enforce_egress_policy
    from bomagent_llm.catalog import load_catalog

    env = _resolved_environment(service, tmp_path, monkeypatch)
    settings = effective_settings(Settings())  # validators: oidc, https, known default secrets
    assert settings.environment == "prod"
    # create_app (api): oidc outside local/test needs both of these
    assert settings.oidc_issuer
    assert settings.oidc_jwks_url, "BOMAGENT_OIDC_JWKS_URL is required for oidc in prod"
    assert settings.oidc_client_id
    assert settings.oidc_redirect_uri
    # create_app (all-in-one): the egress check with the catalogue the container loads
    catalog = load_catalog()
    enforce_egress_policy(settings, catalog, own_store=True)
    assert env["BOMAGENT_CATALOG_OVERRIDE"]
    assert not [m.id for m in catalog.models if m.enabled and m.residency != "local"]
    assert [m.id for m in catalog.models if m.enabled and m.residency == "local"]
    assert settings.allow_organization_creation is False
    assert settings.api_key_max_days == 365
    assert settings.object_store_dir == "/var/lib/bomagent/objects"
    if service == "worker":
        assert settings.malware_scan_required is True
        assert settings.malware_scan_clamd_addr == "tcp://clamav:3310"


def test_the_catalogue_override_is_shipped_and_mounted_read_only() -> None:
    override = yaml.safe_load((BUNDLE / "catalog-override.yaml").read_text(encoding="utf-8"))
    assert override["disable_hosted"] is True
    assert override["enable"], "at least one local model must be enabled"
    for name in ("web", "worker"):
        mount = "./catalog-override.yaml:/etc/bomagent/catalog-override.yaml:ro"
        assert mount in SERVICES[name]["volumes"], name
    assert (
        _environment(SERVICES["web"])["BOMAGENT_CATALOG_OVERRIDE"]
        == "/etc/bomagent/catalog-override.yaml"
    )


def test_the_image_prepares_the_data_directories_for_the_app_user() -> None:
    for path in (
        "/var/lib/bomagent/objects",
        "/var/lib/bomagent/anchors",
        "/var/lib/bomagent/spool",
    ):
        assert re.search(rf"install -d[^\n]*-o 10001[^\n]*{re.escape(path)}", DOCKERFILE), path


def test_the_readme_does_not_pull_models_on_the_internal_network() -> None:
    readme = (BUNDLE / "README.md").read_text(encoding="utf-8")
    assert "exec ollama ollama pull" not in readme
    for needle in ("offline", "connected machine", "one-time", "BOMAGENT_CATALOG_OVERRIDE"):
        assert needle.lower() in readme.lower(), needle


# ------------------------------------------------------------ parser service (T-07, ADR-0026)
SECCOMP = BUNDLE / "seccomp" / "parser.json"


def test_the_parser_service_has_no_network_secrets_or_privileges() -> None:
    parser = SERVICES["parser"]
    assert parser["network_mode"] == "none"
    assert not parser.get("networks")
    assert not parser.get("secrets")
    assert not parser.get("ports")
    assert parser["read_only"] is True
    assert parser["cap_drop"] == ["ALL"]
    assert not parser.get("cap_add")
    assert "no-new-privileges:true" in parser["security_opt"]
    assert "seccomp=./seccomp/parser.json" in parser["security_opt"]
    assert parser["pids_limit"] <= 512
    assert parser["mem_limit"]
    assert "/tmp" in parser["tmpfs"]
    # nothing but the spool volume: no objects, no catalogue, no certificates
    assert parser["volumes"] == ["spool:/var/lib/bomagent/spool"]
    env = _environment(parser)
    assert set(env) <= {
        "BOMAGENT_ROLE",
        "BOMAGENT_PARSER_SPOOL_DIR",
        "BOMAGENT_PARSE_MEMORY_MB",
        "BOMAGENT_PARSE_CPU_SECONDS",
        "BOMAGENT_PARSE_TIMEOUT_SECONDS",
    }
    assert env["BOMAGENT_PARSER_SPOOL_DIR"] == "/var/lib/bomagent/spool"


def test_the_worker_parses_through_the_parser_service() -> None:
    env = _environment(SERVICES["worker"])
    assert env["BOMAGENT_PARSER_MODE"] == "spool"
    assert env["BOMAGENT_PARSER_SPOOL_DIR"] == "/var/lib/bomagent/spool"
    assert "spool:/var/lib/bomagent/spool" in SERVICES["worker"]["volumes"]
    assert SERVICES["worker"]["depends_on"]["parser"] == {"condition": "service_healthy"}
    assert "spool" in COMPOSE["volumes"]
    for name, service in SERVICES.items():  # only these two ever see the spool
        mounted = [v for v in service.get("volumes", []) if str(v).startswith("spool:")]
        assert bool(mounted) == (name in {"worker", "parser"}), name
    assert _environment(SERVICES["web"]).get("BOMAGENT_PARSER_MODE") in (None, "inprocess")


def test_the_seccomp_path_resolves_relative_to_the_compose_file() -> None:
    opts = [o for o in SERVICES["parser"]["security_opt"] if o.startswith("seccomp=")]
    assert len(opts) == 1
    path = opts[0].removeprefix("seccomp=")
    assert path.startswith("./")
    assert (BUNDLE / path).resolve() == SECCOMP.resolve()
    assert SECCOMP.is_file()


def test_the_seccomp_profile_is_an_allow_list_derived_from_dockers_default() -> None:
    import json

    profile = json.loads(SECCOMP.read_text(encoding="utf-8"))
    assert profile["defaultAction"] == "SCMP_ACT_ERRNO"  # allow list, not a deny list
    source = profile["_source"]
    assert "github.com/moby/moby/blob/v27.3.1/profiles/seccomp/default.json" in source
    assert "47833ee43da0ea62ff07fcd8eb5568bd9ed29f6c" in source
    allowed: set[str] = set()
    for rule in profile["syscalls"]:
        assert not rule.get("includes", {}).get("caps"), "capability-gated blocks are removed"
        if rule["action"] == "SCMP_ACT_ALLOW":
            allowed |= set(rule["names"])
    for syscall in (
        "ptrace", "mount", "umount", "umount2", "pivot_root", "chroot", "setns", "unshare", "bpf",
        "io_uring_setup", "io_uring_enter", "kexec_load", "perf_event_open", "userfaultfd",
        "keyctl", "add_key", "request_key", "process_vm_readv", "process_vm_writev", "reboot",
        "init_module", "finit_module", "open_by_handle_at", "swapon", "clone3",
    ):  # fmt: skip
        assert syscall not in allowed, syscall
    # clone only without namespace flags (CLONE_NEWUSER etc.); clone3 answers ENOSYS
    clone_rules = [r for r in profile["syscalls"] if "clone" in r["names"]]
    assert clone_rules
    for rule in clone_rules:
        assert rule["args"][0]["op"] == "SCMP_CMP_MASKED_EQ"
        assert rule["args"][0]["value"] == 2114060288
        assert rule["args"][0].get("valueTwo", 0) == 0
    clone3 = [r for r in profile["syscalls"] if "clone3" in r["names"]]
    assert [r["action"] for r in clone3] == ["SCMP_ACT_ERRNO"]
    assert clone3[0]["errnoRet"] == 38
    # sockets: AF_UNIX only; no unconditional socket allowance
    socket_rules = [r for r in profile["syscalls"] if "socket" in r["names"]]
    assert len(socket_rules) == 1
    assert socket_rules[0]["args"] == [{"index": 0, "value": 1, "op": "SCMP_CMP_EQ"}]


def test_the_spool_volume_is_a_size_limited_tmpfs_owned_by_the_app_user() -> None:
    spool = COMPOSE["volumes"]["spool"]
    opts = spool["driver_opts"]
    assert opts["type"] == "tmpfs"
    assert re.search(r"size=\d+[mg]", opts["o"])
    assert "uid=10001" in opts["o"]
    assert "mode=0700" in opts["o"]
    readme = (BUNDLE / "README.md").read_text(encoding="utf-8")
    assert "BOMAGENT_PARSER_SPOOL" in readme or "spool volume" in readme


def test_the_ci_stack_waits_for_the_parser_and_the_smoke_script_proves_it_has_no_network() -> None:
    up = (BUNDLE / "ci" / "up.sh").read_text(encoding="utf-8")
    assert "parser:" in up
    smoke = (BUNDLE / "ci" / "smoke.sh").read_text(encoding="utf-8")
    assert "exec -T parser" in smoke
    assert "/sys/class/net" in smoke


def test_the_parser_is_documented() -> None:
    readme = (BUNDLE / "README.md").read_text(encoding="utf-8")
    assert "`parser`" in readme
    assert "network_mode: none" in readme


def test_standard_oidc_claims_for_any_identity_provider() -> None:
    """The all-in-one image defaults to Supabase's ``user_metadata.*`` claims; the bundle ships
    Keycloak (or any OIDC provider), whose tokens carry the standard ``email_verified``. Without
    this, nobody can create an organisation or accept an invitation (403 email-not-verified)."""
    import json

    for name in ("web", "worker"):
        env = COMPOSE["services"][name]["environment"]
        assert env["BOMAGENT_OIDC_EMAIL_VERIFIED_CLAIM"] == "email_verified"
        assert json.loads(env["BOMAGENT_OIDC_NAME_CLAIMS"]) == ["name", "preferred_username"]
