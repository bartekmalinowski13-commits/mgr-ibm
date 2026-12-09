"""``bomagent-ops check``: every check's OK / FAIL / SKIP path (ONP-18, T-37)."""

from __future__ import annotations

import os
import re
import socket
import tempfile
import threading
import uuid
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
    (store / "bomagent-local-files").mkdir(parents=True)  # the app creates it, check must not
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", db_urls.app)
    monkeypatch.setenv("BOMAGENT_MIGRATOR_DATABASE_URL", db_urls.migrator)
    monkeypatch.setenv("BOMAGENT_OBJECT_STORE_DIR", str(store))
    return store


# ---------------------------------------------------------------- happy path


def test_healthy_install_passes_every_check(healthy):
    code, rows, output = _check()
    assert code == 0, output
    assert _status(rows, "database") == "OK"
    assert _status(rows, "migrations") == "OK"
    assert _status(rows, "object-store") == "OK"
    assert _status(rows, "llm-endpoints") == "SKIP"  # policy eu: nothing to resolve
    assert _status(rows, "clamd") == "SKIP"  # not configured
    assert not any(healthy.rglob("*.probe"))  # the probe object is deleted again


def test_one_line_per_check_in_the_documented_format(healthy):
    _, rows, output = _check()
    lines = [ln for ln in output.splitlines() if ln.strip()]
    assert len(lines) == len(rows) >= 5
    for line in lines:
        status, name, reason = line.split(None, 2)
        assert status in {"OK", "FAIL", "SKIP"}
        assert name
        assert reason


# ---------------------------------------------------------------- llm endpoints


def test_llm_endpoints_refuse_enabled_hosted_models_and_a_public_gateway(healthy, monkeypatch):
    monkeypatch.setenv("BOMAGENT_EGRESS_POLICY", "local-only")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_URL", "https://llm.example.com/v1")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_KEY", GATEWAY_KEY)
    code, rows, output = _check()
    assert code == 1
    assert _status(rows, "llm-endpoints") == "FAIL"
    assert re.search(r"(?<![\w.-])llm\.example\.com(?![\w.-])", rows["llm-endpoints"][1])
    assert GATEWAY_KEY not in output
    assert "/v1" not in output  # host only, never the path


def test_llm_endpoints_pass_with_local_models_and_a_private_gateway(healthy, monkeypatch, tmp_path):
    override = tmp_path / "override.yaml"
    override.write_text(OVERRIDE)
    monkeypatch.setenv("BOMAGENT_CATALOG_OVERRIDE", str(override))
    monkeypatch.setenv("BOMAGENT_EGRESS_POLICY", "local-only")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_URL", "http://litellm:4000")
    _, rows, output = _check()
    assert _status(rows, "llm-endpoints") == "OK", output


# ---------------------------------------------------------------- service checks (plugins)


class _FakeEntryPoint:
    def __init__(self, name, target):
        self.name = name
        self._target = target

    def load(self):
        if isinstance(self._target, Exception):
            raise self._target
        return self._target


def _plugins(monkeypatch, *plugins):
    def fake(*, group):
        assert group == "bomagent.ops_checks"
        return list(plugins)

    monkeypatch.setattr(ops, "entry_points", fake)


def test_plugin_results_are_listed_in_name_order(healthy, monkeypatch):
    ok = lambda: [ops.CheckResult("OK", "alpha-check", "fine")]  # noqa: E731
    other = lambda: [ops.CheckResult("SKIP", "beta-check", "not here")]  # noqa: E731
    _plugins(monkeypatch, _FakeEntryPoint("zeta", other), _FakeEntryPoint("alpha", ok))
    code, rows, output = _check()
    assert code == 0, output
    assert list(rows)[-2:] == ["alpha-check", "beta-check"]
    assert rows["alpha-check"] == ("OK", "fine")
    assert "service-checks" not in rows


def test_a_failing_plugin_check_sets_the_exit_code(healthy, monkeypatch):
    bad = lambda: [ops.CheckResult("FAIL", "svc", "broken")]  # noqa: E731
    _plugins(monkeypatch, _FakeEntryPoint("svc", bad))
    code, rows, _ = _check()
    assert code == 1
    assert rows["svc"] == ("FAIL", "broken")


def test_a_plugin_that_raises_is_one_fail_line_without_its_message(healthy, monkeypatch):
    def boom():
        raise RuntimeError(f"connecting with {PASSWORD} failed")

    _plugins(monkeypatch, _FakeEntryPoint("svc", boom), _FakeEntryPoint("ld", ImportError("x")))
    code, rows, output = _check()
    assert code == 1
    assert rows["plugin:svc"] == ("FAIL", "check raised RuntimeError")
    assert rows["plugin:ld"] == ("FAIL", "check raised ImportError")
    assert PASSWORD not in output
    assert "connecting" not in output


def test_without_plugins_one_skip_line(healthy, monkeypatch):
    _plugins(monkeypatch)
    code, rows, _ = _check()
    assert code == 0
    assert rows["service-checks"] == ("SKIP", "no service package installed")


def test_the_installed_allinone_entry_point_is_discovered(healthy):
    from importlib.metadata import entry_points

    found = {ep.name: ep.value for ep in entry_points(group="bomagent.ops_checks")}
    assert found["allinone"] == "bomagent_allinone.ops_checks:ops_checks"
    _, rows, _ = _check()
    assert {"settings", "auth-config", "egress-policy"} <= set(rows)


def test_a_plugin_exiting_or_returning_garbage_is_isolated(healthy, monkeypatch):
    def leave():
        raise SystemExit(3)

    bad_status = lambda: [ops.CheckResult("MAYBE", "x", "y")]  # type: ignore[arg-type]  # noqa: E731
    not_a_list = lambda: None  # noqa: E731
    _plugins(
        monkeypatch,
        _FakeEntryPoint("a", leave),
        _FakeEntryPoint("b", bad_status),
        _FakeEntryPoint("c", not_a_list),
    )
    code, rows, _ = _check()
    assert code == 1
    assert rows["plugin:a"] == ("FAIL", "check raised SystemExit")
    assert rows["plugin:b"] == ("FAIL", "check raised TypeError")
    assert rows["plugin:c"] == ("FAIL", "check raised TypeError")


# ---------------------------------------------------------------- unexpected exceptions


def test_an_unexpected_exception_is_one_fail_line_and_the_rest_still_runs(healthy, monkeypatch):
    def boom():
        raise RuntimeError("secret-xyz")

    monkeypatch.setattr(ops, "_check_clamd", boom)
    code, rows, output = _check()
    assert code == 1
    assert rows["clamd"] == ("FAIL", "check raised RuntimeError")
    assert "secret-xyz" not in output
    assert _status(rows, "database") == "OK"  # the other checks are still reported
    assert _status(rows, "object-store") == "OK"


def test_a_broken_catalogue_override_fails_llm_endpoints_only(healthy, monkeypatch, tmp_path):
    bad = tmp_path / "override.yaml"
    bad.write_text("enable: [unclosed\n  - : :")
    monkeypatch.setenv("BOMAGENT_CATALOG_OVERRIDE", str(bad))
    monkeypatch.setenv("BOMAGENT_EGRESS_POLICY", "local-only")
    code, rows, _ = _check()
    assert code == 1
    assert _status(rows, "llm-endpoints") == "FAIL"
    assert _status(rows, "database") == "OK"


def test_the_typer_app_never_prints_frame_locals():
    assert ops.app.pretty_exceptions_show_locals is False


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


def test_a_never_migrated_database_fails(healthy, monkeypatch, db_urls):
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    name = f"ops_empty_{uuid.uuid4().hex[:8]}"
    admin = make_url(db_urls.admin)
    engine = create_engine(admin.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        monkeypatch.delenv("BOMAGENT_MIGRATOR_DATABASE_URL")
        monkeypatch.setenv(
            "BOMAGENT_DATABASE_URL", admin.set(database=name).render_as_string(hide_password=False)
        )
        code, rows, _ = _check()
        assert code == 1
        assert _status(rows, "migrations") == "FAIL"
        assert "never migrated" in rows["migrations"][1]
    finally:
        with engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        engine.dispose()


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


def test_object_store_fresh_volume_is_ok_and_nothing_is_created(healthy, monkeypatch, tmp_path):
    empty = tmp_path / "fresh-volume"
    empty.mkdir()
    monkeypatch.setenv("BOMAGENT_OBJECT_STORE_DIR", str(empty))
    code, rows, _ = _check()
    assert code == 0
    assert _status(rows, "object-store") == "OK"
    assert "not created yet" in rows["object-store"][1]
    assert str(tmp_path) not in rows["object-store"][1]
    assert list(empty.iterdir()) == []  # the check created nothing


def test_object_store_missing_nested_dir_with_writable_ancestor_is_ok(
    healthy, monkeypatch, tmp_path
):
    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.setenv("BOMAGENT_OBJECT_STORE_DIR", str(base / "a" / "b"))
    _, rows, _ = _check()
    assert _status(rows, "object-store") == "OK"
    assert list(base.iterdir()) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory modes")
def test_object_store_missing_dir_with_read_only_parent_fails(healthy, monkeypatch, tmp_path):
    parent = tmp_path / "ro"
    parent.mkdir()
    parent.chmod(0o500)
    try:
        monkeypatch.setenv("BOMAGENT_OBJECT_STORE_DIR", str(parent / "store"))
        code, rows, _ = _check()
        assert code == 1
        assert _status(rows, "object-store") == "FAIL"
        assert "not a writable directory" in rows["object-store"][1]
        assert list(parent.iterdir()) == []
    finally:
        parent.chmod(0o700)


def test_object_store_existing_dir_is_probed_and_cleaned(healthy, monkeypatch, tmp_path):
    monkeypatch.setenv("BOMAGENT_OBJECT_STORE_DIR", str(tmp_path))
    (tmp_path / "bomagent-local-files").mkdir()
    _, rows, _ = _check()
    assert _status(rows, "object-store") == "OK"
    assert "probe" in rows["object-store"][1]
    assert list((tmp_path / "bomagent-local-files").iterdir()) == []  # no ops-check/ left behind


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
    monkeypatch.setenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", "tcp://u:pw-Qq77@clamav:abc")
    _, rows, output = _check()
    assert rows["clamd"][0] == "FAIL"
    assert "pw-Qq77" not in output
    assert "invalid literal" not in output
    monkeypatch.setenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", "tcp://clamav:abc")
    _, rows, _ = _check()
    assert rows["clamd"] == ("FAIL", "BOMAGENT_MALWARE_SCAN_CLAMD_ADDR: port must be a number")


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


def test_hide_secrets_keeps_non_secret_words(monkeypatch):
    monkeypatch.setenv("BOMAGENT_AUTH_MODE", "oidc")
    monkeypatch.setenv("BOMAGENT_EGRESS_POLICY", "local-only")
    monkeypatch.setenv("BOMAGENT_SMTP_PASSWORD", PASSWORD)
    assert ops._hide_secrets("auth mode oidc, policy local-only") == (
        "auth mode oidc, policy local-only"
    )
    assert PASSWORD not in ops._hide_secrets(PASSWORD)


def test_exit_code_is_zero_without_failures_and_one_with(healthy, monkeypatch):
    assert runner.invoke(app, ["check"]).exit_code == 0
    monkeypatch.setenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", "tcp://127.0.0.1:1")
    assert runner.invoke(app, ["check"]).exit_code == 1
