"""``bomagent-ops check``: every check's OK / FAIL / SKIP path (ONP-18, T-37)."""

from __future__ import annotations

import os
import socket
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from typer.testing import CliRunner

from bomagent_cli import ops
from bomagent_cli.ops import app

runner = CliRunner()

PASSWORD = "SecretPw-7731xQ"
GATEWAY_KEY = "sk-gateway-Zr4410"
OVERRIDE = "disable_hosted: true\nenable:\n  - ollama-qwen3-8b\n"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("BOMAGENT_"):
            monkeypatch.delenv(name)


def _check(*args: str) -> tuple[int, dict[str, tuple[str, str]], str]:
    result = runner.invoke(app, ["check", *args])
    rows: dict[str, tuple[str, str]] = {}
    for line in result.output.splitlines():
        parts = line.split(None, 2)
        if parts and parts[0] in {"OK", "FAIL", "SKIP"}:
            rows[parts[1]] = (parts[0], parts[2] if len(parts) > 2 else "")
    return result.exit_code, rows, result.output


def _status(rows: dict[str, tuple[str, str]], name: str) -> str:
    return rows[name][0]


@pytest.fixture
def healthy(monkeypatch, tmp_path, db_urls):
    store = tmp_path / "objects"
    store.mkdir()
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", db_urls.app)
    monkeypatch.setenv("BOMAGENT_MIGRATOR_DATABASE_URL", db_urls.migrator)
    monkeypatch.setenv("BOMAGENT_OBJECT_STORE_DIR", str(store))
    return store


# ---------------------------------------------------------------- happy path


def test_healthy_install_passes_every_check(healthy):
    code, rows, output = _check()
    assert code == 0, output
    assert [_status(rows, n) for n in ("settings", "auth-config", "egress-policy")] == ["OK"] * 3
    assert _status(rows, "database") == "OK"
    assert _status(rows, "migrations") == "OK"
    assert _status(rows, "object-store") == "OK"
    assert _status(rows, "llm-endpoints") == "SKIP"  # policy eu: nothing to resolve
    assert _status(rows, "clamd") == "SKIP"  # not configured
    assert not any(healthy.rglob("*.probe"))  # the probe object is deleted again


def test_one_line_per_check_in_the_documented_format(healthy):
    _, rows, output = _check()
    lines = [ln for ln in output.splitlines() if ln.strip()]
    assert len(lines) == len(rows) == 8
    for line in lines:
        status, name, reason = line.split(None, 2)
        assert status in {"OK", "FAIL", "SKIP"}
        assert name
        assert reason


# ---------------------------------------------------------------- settings


def test_settings_refuse_a_known_default_secret_outside_local(monkeypatch):
    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "prod")
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD", "changeme")
    code, rows, output = _check()
    assert code == 1
    assert _status(rows, "settings") == "FAIL"
    assert "database_password" in rows["settings"][1]
    assert "changeme" not in output
    assert _status(rows, "auth-config") == "SKIP"  # needs loaded settings
    assert _status(rows, "egress-policy") == "SKIP"


def test_settings_read_secret_files(monkeypatch, tmp_path):
    secret = tmp_path / "db_password"
    secret.write_text("changeme\n")
    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "prod")
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD_FILE", str(secret))
    _, rows, _ = _check()
    assert _status(rows, "settings") == "FAIL"  # the default secret came in through the file
    secret.write_text(f"{PASSWORD}\n")
    monkeypatch.setenv("BOMAGENT_DATABASE_HOST", "127.0.0.1")
    monkeypatch.setenv("BOMAGENT_DATABASE_PORT", "1")
    _, rows, output = _check()
    assert _status(rows, "settings") == "OK"
    assert PASSWORD not in output


def test_settings_error_is_reported_without_the_value(monkeypatch):
    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "not-an-environment")
    code, rows, output = _check()
    assert code == 1
    assert _status(rows, "settings") == "FAIL"
    assert "not-an-environment" not in output


# ---------------------------------------------------------------- start-up policy


def test_auth_config_requires_issuer_and_jwks_outside_local(healthy, monkeypatch):
    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "dev")
    code, rows, _ = _check()
    assert code == 1
    assert _status(rows, "auth-config") == "FAIL"
    assert "BOMAGENT_OIDC_ISSUER" in rows["auth-config"][1]
    monkeypatch.setenv("BOMAGENT_OIDC_ISSUER", "https://idp.corp.internal/realms/x")
    monkeypatch.setenv("BOMAGENT_OIDC_JWKS_URL", "https://idp.corp.internal/certs")
    _, rows, _ = _check()
    assert _status(rows, "auth-config") == "OK"


def test_local_only_refuses_enabled_hosted_models_and_public_gateway(healthy, monkeypatch):
    monkeypatch.setenv("BOMAGENT_EGRESS_POLICY", "local-only")
    monkeypatch.setenv("BOMAGENT_QUEUE_BACKEND", "postgres")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_URL", "https://llm.example.com/v1")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_KEY", GATEWAY_KEY)
    code, rows, output = _check()
    assert code == 1
    assert _status(rows, "egress-policy") == "FAIL"
    assert "llm.example.com" in rows["llm-endpoints"][1]
    assert _status(rows, "llm-endpoints") == "FAIL"
    assert GATEWAY_KEY not in output
    assert "/v1" not in output  # host only, never the path


def test_local_only_passes_with_local_models_and_a_private_gateway(healthy, monkeypatch, tmp_path):
    override = tmp_path / "override.yaml"
    override.write_text(OVERRIDE)
    monkeypatch.setenv("BOMAGENT_CATALOG_OVERRIDE", str(override))
    monkeypatch.setenv("BOMAGENT_EGRESS_POLICY", "local-only")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_URL", "http://litellm:4000")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_KEY", GATEWAY_KEY)
    code, rows, output = _check()
    assert code == 0, output
    assert _status(rows, "egress-policy") == "OK"
    assert _status(rows, "llm-endpoints") == "OK"
    assert GATEWAY_KEY not in output


# ---------------------------------------------------------------- database / migrations


def test_database_unreachable_fails_without_leaking_the_url(monkeypatch):
    monkeypatch.setenv(
        "BOMAGENT_DATABASE_URL", f"postgresql+psycopg://bomagent_app:{PASSWORD}@127.0.0.1:1/x"
    )
    code, rows, output = _check()
    assert code == 1
    assert _status(rows, "database") == "FAIL"
    assert "OperationalError" in rows["database"][1]
    assert _status(rows, "migrations") == "SKIP"
    assert PASSWORD not in output
    assert "127.0.0.1" not in output  # nothing of the connection string


def test_database_not_configured_fails(monkeypatch):
    _, rows, _ = _check()
    assert _status(rows, "database") == "FAIL"
    assert "BOMAGENT_DATABASE_URL" in rows["database"][1]


def test_migrations_not_at_head_fail(healthy, monkeypatch):
    monkeypatch.setattr(ops, "_alembic_head", lambda: "ffffffffffff")
    code, rows, _ = _check()
    assert code == 1
    assert _status(rows, "database") == "OK"
    assert _status(rows, "migrations") == "FAIL"
    assert "ffffffffffff" in rows["migrations"][1]


def test_migrations_are_skipped_when_the_role_cannot_read_the_revision(healthy, monkeypatch):
    monkeypatch.delenv("BOMAGENT_MIGRATOR_DATABASE_URL")
    code, rows, _ = _check()
    assert code == 0  # SKIP is not a failure
    assert _status(rows, "database") == "OK"  # the app role connects
    assert _status(rows, "migrations") == "SKIP"
    assert "BOMAGENT_MIGRATOR_DATABASE_URL" in rows["migrations"][1]


def test_migrator_failure_does_not_leak_its_password(healthy, monkeypatch):
    monkeypatch.setenv("BOMAGENT_MIGRATOR_DATABASE_URL", f"postgresql://m:{PASSWORD}@127.0.0.1:1/x")
    _, rows, output = _check()
    assert _status(rows, "migrations") == "FAIL"
    assert PASSWORD not in output


# ---------------------------------------------------------------- object store


def test_object_store_unwritable_fails(healthy, monkeypatch, tmp_path):
    not_a_dir = tmp_path / "file"
    not_a_dir.write_text("x")
    monkeypatch.setenv("BOMAGENT_OBJECT_STORE_DIR", str(not_a_dir))
    code, rows, _ = _check()
    assert code == 1
    assert _status(rows, "object-store") == "FAIL"


def test_object_store_in_memory_and_s3_are_skipped(healthy, monkeypatch):
    monkeypatch.delenv("BOMAGENT_OBJECT_STORE_DIR")
    _, rows, _ = _check()
    assert _status(rows, "object-store") == "SKIP"
    assert "in-memory" in rows["object-store"][1]
    monkeypatch.setenv("BOMAGENT_S3_ENDPOINT_URL", "http://minio:9000")
    _, rows, output = _check()
    assert _status(rows, "object-store") == "SKIP"
    assert "S3" in rows["object-store"][1]
    assert "minio" not in output


# ---------------------------------------------------------------- clamd


@contextmanager
def _fake_clamd(reply: bytes) -> Iterator[int]:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    port = server.getsockname()[1]
    seen: list[bytes] = []

    def serve() -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                seen.append(conn.recv(32))
                conn.sendall(reply)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        server.close()
        thread.join(timeout=2)
    assert seen
    assert seen[0].rstrip(b"\0").endswith(b"PING")


def test_clamd_ping_ok(healthy, monkeypatch):
    with _fake_clamd(b"PONG\0") as port:
        monkeypatch.setenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", f"tcp://127.0.0.1:{port}")
        code, rows, output = _check()
    assert code == 0, output
    assert _status(rows, "clamd") == "OK"


def test_clamd_wrong_reply_fails(healthy, monkeypatch):
    with _fake_clamd(b"ERROR\0") as port:
        monkeypatch.setenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", f"tcp://127.0.0.1:{port}")
        code, rows, _ = _check()
    assert code == 1
    assert _status(rows, "clamd") == "FAIL"


def test_clamd_unreachable_and_bad_address_fail(healthy, monkeypatch):
    monkeypatch.setenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", "tcp://127.0.0.1:1")
    _, rows, _ = _check()
    assert _status(rows, "clamd") == "FAIL"
    monkeypatch.setenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", "clamav:3310")
    _, rows, _ = _check()
    assert _status(rows, "clamd") == "FAIL"
    assert "tcp://" in rows["clamd"][1]


def test_clamd_unix_socket_ok(healthy, monkeypatch):
    with tempfile.TemporaryDirectory(dir="/tmp") as short:  # AF_UNIX paths are short
        path = str(Path(short) / "c.sock")
        server = socket.socket(socket.AF_UNIX)
        server.bind(path)
        server.listen(1)

        def serve() -> None:
            conn, _ = server.accept()
            with conn:
                conn.recv(32)
                conn.sendall(b"PONG\0")

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        monkeypatch.setenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", f"unix://{path}")
        _, rows, _ = _check()
        server.close()
        thread.join(timeout=2)
    assert _status(rows, "clamd") == "OK"


# ---------------------------------------------------------------- no secrets, exit code


def test_no_secret_value_appears_in_any_output(healthy, monkeypatch, tmp_path):
    secret_file = tmp_path / "gateway_key"
    secret_file.write_text(f"{GATEWAY_KEY}\n")
    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "prod")  # several checks fail on purpose
    monkeypatch.setenv(
        "BOMAGENT_DATABASE_URL", f"postgresql+psycopg://bomagent_app:{PASSWORD}@127.0.0.1:1/x"
    )
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_KEY_FILE", str(secret_file))
    monkeypatch.setenv("BOMAGENT_SMTP_PASSWORD", PASSWORD)
    monkeypatch.setenv("BOMAGENT_OBJECT_STORE_DIR", str(secret_file))  # fails: not a directory
    code, rows, output = _check()
    assert code == 1
    assert "FAIL" in {status for status, _ in rows.values()}
    assert PASSWORD not in output
    assert GATEWAY_KEY not in output


def test_hide_secrets_masks_values_the_environment_holds(monkeypatch):
    monkeypatch.setenv("BOMAGENT_SMTP_PASSWORD", PASSWORD)
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_URL", f"https://u:{GATEWAY_KEY}@gw.example.com")
    hidden = ops._hide_secrets(f"boom {PASSWORD} and {GATEWAY_KEY}")
    assert PASSWORD not in hidden
    assert GATEWAY_KEY not in hidden
    assert ops._hide_secrets("plain text") == "plain text"


def test_exit_code_is_zero_without_failures_and_one_with(healthy, monkeypatch):
    assert runner.invoke(app, ["check"]).exit_code == 0
    monkeypatch.setenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", "tcp://127.0.0.1:1")
    assert runner.invoke(app, ["check"]).exit_code == 1
