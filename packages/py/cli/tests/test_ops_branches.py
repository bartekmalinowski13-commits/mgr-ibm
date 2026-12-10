"""Error paths and edge cases of ``bomagent-ops`` helpers and ``audit-export`` options."""

from __future__ import annotations

import asyncio
import io
import os
import urllib.error
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from bomagent_cli import audit_export, ops
from bomagent_cli.ops import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("BOMAGENT_"):
            monkeypatch.delenv(name)


# ------------------------------------------------------------ scrubbing


@pytest.mark.parametrize("value", ["http://[::1", "http://host:99999/x", "://host/path"])
def test_scrub_value_redacts_urls_it_cannot_parse_into_an_origin(value):
    assert ops.scrub_value("BOMAGENT_SOMETHING", value) == ops.REDACTED


def test_scrub_value_keeps_only_the_origin_of_a_url():
    shown = ops.scrub_value("BOMAGENT_SOMETHING", "https://user:pw@[::1]:8443/a?b=c#d")
    assert shown == "https://[::1]:8443"


def test_scrub_json_walks_lists_and_redacts_unknown_types():
    scrubbed = ops._scrub_json(["ok", "sk-secret", 3, None, True, b"raw", {"k": ["Down", "x"]}])
    assert scrubbed == [
        "ok",
        ops.REDACTED,
        3,
        None,
        True,
        ops.REDACTED,
        {"k": ["Down", ops.REDACTED]},
    ]


# ------------------------------------------------------------ readyz


def test_readyz_without_url_is_not_requested():
    assert ops._readyz(None) == {"status": "not-requested"}


def test_readyz_refuses_a_non_http_scheme():
    assert ops._readyz("ftp://example.invalid") == {
        "status": "error",
        "error": "unsupported URL scheme",
    }


class _Response:
    def __init__(self, status: int, body: bytes) -> None:
        self.status, self._body = status, body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, n: int = -1) -> bytes:
        return self._body[:n]


def test_readyz_reports_an_http_error_body_scrubbed(monkeypatch):
    def fake(url: str, timeout: float) -> Any:
        assert url == "http://api.test/readyz"
        raise urllib.error.HTTPError(
            url,
            503,
            "down",
            None,
            io.BytesIO(b'{"db": "down", "dsn": "pw"}'),  # type: ignore[arg-type]
        )

    monkeypatch.setattr(ops.urllib.request, "urlopen", fake)
    assert ops._readyz("http://api.test/") == {
        "status": "ok",
        "http_status": 503,
        "body": {"db": "down", "dsn": ops.REDACTED},
    }


def test_readyz_names_only_the_exception_type_when_unreachable(monkeypatch):
    def fake(url: str, timeout: float) -> Any:
        raise ConnectionRefusedError("postgres://u:topsecret@h/db")

    monkeypatch.setattr(ops.urllib.request, "urlopen", fake)
    result = ops._readyz("http://api.test")
    assert result == {"status": "error", "error": "ConnectionRefusedError"}


def test_readyz_with_a_non_json_body_has_no_body(monkeypatch):
    monkeypatch.setattr(
        ops.urllib.request, "urlopen", lambda url, timeout: _Response(200, b"<html>not json")
    )
    assert ops._readyz("https://api.test") == {"status": "ok", "http_status": 200, "body": None}


# ------------------------------------------------------------ env helpers


def test_env_value_reads_the_first_line_of_the_file_variable(monkeypatch, tmp_path):
    secret_file = tmp_path / "gw"
    secret_file.write_text("  http://gateway.internal:4000  \nsecond line\n")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_URL_FILE", str(secret_file))
    assert ops._env_value("BOMAGENT_LLM_GATEWAY_URL") == "http://gateway.internal:4000"


def test_env_value_is_none_for_an_empty_or_missing_file(monkeypatch, tmp_path):
    empty = tmp_path / "empty"
    empty.write_text("")
    monkeypatch.setenv("BOMAGENT_A_FILE", str(empty))
    monkeypatch.setenv("BOMAGENT_B_FILE", str(tmp_path / "absent"))
    assert ops._env_value("BOMAGENT_A") is None
    assert ops._env_value("BOMAGENT_B") is None
    assert ops._env_value("BOMAGENT_C") is None


def test_classify_destination_unix_socket_is_private_and_unset_is_dash():
    assert ops.classify_destination("unix:///run/clamd.sock", "tcp://", []) == (
        "private",
        "unix:///run/clamd.sock",
    )
    assert ops.classify_destination(None, "tcp://", []) == ("unset", "-")


def test_secret_values_ignore_an_unparseable_url_and_still_collect_the_rest(monkeypatch):
    monkeypatch.setenv("BOMAGENT_ODD_URL", "pg://user:p4ss@[bad")
    monkeypatch.setenv("BOMAGENT_GOOD_URL", "pg://user:Hunter-22@db.internal/x")
    assert "Hunter-22" in ops._secret_values()
    assert "p4ss" not in ops._secret_values()  # unparseable: nothing is guessed


def test_base_settings_is_none_when_they_do_not_load(monkeypatch):
    def boom() -> Any:
        raise ValueError("bad settings")

    monkeypatch.setattr(ops, "ServiceSettings", boom)
    assert ops._base_settings() is None


# ------------------------------------------------------------ checks without settings


def test_database_and_object_store_checks_skip_when_settings_did_not_load():
    db = ops._check_database(None)
    assert [(r.status, r.name) for r in db] == [("SKIP", "database"), ("SKIP", "migrations")]
    store = ops._check_object_store(None)
    assert (store.status, store.name) == ("SKIP", "object-store")


def test_check_head_fails_when_no_revision_is_applied(monkeypatch):
    monkeypatch.setattr(ops, "_alembic_head", lambda: "abc123")
    result = ops._check_head(None)
    assert result.status == "FAIL"
    assert "no migration applied" in result.reason
    assert "abc123" in result.reason


# ------------------------------------------------------------ object store probe


class _Store:
    def __init__(self, stored: bytes | None = None, *, put_error: Exception | None = None):
        self.stored, self.put_error, self.deleted = stored, put_error, False

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        if self.put_error:
            raise self.put_error

    async def get(self, key: str) -> bytes:
        return self.stored or b""

    async def delete(self, key: str) -> None:
        self.deleted = True


def test_probe_store_detects_a_different_read_back_and_still_deletes():
    store = _Store(b"something else")
    with pytest.raises(OSError, match="read back differently"):
        asyncio.run(ops._probe_store(store, "ops-check/x.probe"))
    assert store.deleted


def _object_store_settings(monkeypatch, tmp_path: Path) -> Any:
    (tmp_path / "bomagent-local-files").mkdir()
    monkeypatch.setenv("BOMAGENT_OBJECT_STORE_DIR", str(tmp_path))
    settings = ops._base_settings()
    assert settings is not None
    return settings


def test_object_store_check_reports_os_errors_by_type_and_reason(monkeypatch, tmp_path):
    settings = _object_store_settings(monkeypatch, tmp_path)
    error = PermissionError(13, "Permission denied")
    monkeypatch.setattr(ops, "make_object_store", lambda *a, **k: _Store(put_error=error))
    result = ops._check_object_store(settings)
    assert result.status == "FAIL"
    assert "PermissionError" in result.reason
    assert "Permission denied" in result.reason


def test_object_store_check_names_only_the_type_of_other_errors(monkeypatch, tmp_path):
    settings = _object_store_settings(monkeypatch, tmp_path)
    monkeypatch.setattr(
        ops,
        "make_object_store",
        lambda *a, **k: _Store(put_error=RuntimeError("s3://key:topsecret@bucket")),
    )
    result = ops._check_object_store(settings)
    assert result.status == "FAIL"
    assert "RuntimeError" in result.reason
    assert "topsecret" not in result.reason


# ------------------------------------------------------------ clamd ping


class _ChattySocket:
    """A socket that sends a partial reply and then closes the connection."""

    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks, self.sent = chunks, b""

    def __enter__(self) -> _ChattySocket:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def recv(self, n: int) -> bytes:
        return self.chunks.pop(0) if self.chunks else b""


def test_ping_stops_when_the_peer_closes_before_the_terminator():
    sock = _ChattySocket([b"PO", b"NG"])
    assert ops._ping(sock) == "PONG"  # type: ignore[arg-type]
    assert sock.sent == b"zPING\0"


def test_ping_decodes_a_null_terminated_reply():
    assert ops._ping(_ChattySocket([b"PONG\0"])) == "PONG"  # type: ignore[arg-type]


# ------------------------------------------------------------ audit-export


def test_audit_export_treats_a_naive_since_as_utc(monkeypatch, tmp_path):
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", "postgresql+psycopg://a:b@127.0.0.1:1/x")
    monkeypatch.setenv("BOMAGENT_PLATFORM_DATABASE_URL", "postgresql+psycopg://a:b@127.0.0.1:1/x")
    seen: dict[str, Any] = {}

    async def fake_run(*args: Any) -> int:
        seen["since"], seen["orgs"] = args[5], args[6]
        return 0

    monkeypatch.setattr(audit_export, "_run", fake_run)
    org = str(uuid.uuid4())
    result = runner.invoke(
        app,
        [
            "audit-export",
            "--state",
            str(tmp_path / "s.json"),
            "--since",
            "2026-12-01T08:30:00",
            "--org",
            org,
        ],
    )
    assert result.exit_code == 0, result.output
    assert seen["since"] == datetime(2026, 12, 1, 8, 30, tzinfo=UTC)
    assert seen["orgs"] == [uuid.UUID(org)]


def test_audit_export_reports_unloadable_settings_by_type_only(monkeypatch, tmp_path):
    def boom() -> Any:
        raise ValueError("postgresql://u:topsecret@h/db is invalid")

    monkeypatch.setattr(audit_export, "ServiceSettings", boom)
    result = runner.invoke(app, ["audit-export", "--state", str(tmp_path / "s.json")])
    assert result.exit_code == 1
    assert "ValueError" in result.output
    assert "topsecret" not in result.output


def test_audit_export_needs_the_platform_url_unless_orgs_are_given(monkeypatch, tmp_path):
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", "postgresql+psycopg://a:b@127.0.0.1:1/x")
    result = runner.invoke(app, ["audit-export", "--state", str(tmp_path / "s.json")])
    assert result.exit_code == 2
    assert "BOMAGENT_PLATFORM_DATABASE_URL" in result.output


def test_db_source_without_a_platform_database_cannot_list_tenants():
    async def scenario() -> None:
        source = audit_export.DbSource("postgresql+psycopg://a:b@127.0.0.1:1/x", None)
        try:
            with pytest.raises(RuntimeError, match="platform database not configured"):
                await source.tenants()
        finally:
            await source.close()

    asyncio.run(scenario())
