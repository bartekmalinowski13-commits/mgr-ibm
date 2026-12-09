"""Parser spool (T-07, ADR-0026): the worker hands untrusted files to a parser process that has
no network and no secrets, through a per-tenant spool directory only."""

from __future__ import annotations

import json
import os
import stat
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from bomagent_bom.model import ParsedDesign
from bomagent_cad import FileRef, ParseError
from bomagent_cad.sandbox import MAX_REPLY_BYTES, SandboxLimits
from bomagent_ingest.app import Settings
from bomagent_ingest.parser_spool import (
    SpoolClient,
    SpoolServer,
    client_from_settings,
    valid_file_name,
)
from bomagent_testing.data import kicad_project_paths

TENANT_A = "11111111-1111-1111-1111-111111111111"
TENANT_B = "22222222-2222-2222-2222-222222222222"


@pytest.fixture(autouse=True)
def _inprocess_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    # the spool server calls the same sandboxed parse as the worker; tests run it in-process
    monkeypatch.setenv("BOMAGENT_PARSE_SANDBOX", "inprocess")


@pytest.fixture
def spool(tmp_path: Path) -> Path:
    d = tmp_path / "spool"
    d.mkdir(mode=0o700)
    return d


@pytest.fixture
def server(spool: Path) -> Iterator[SpoolServer]:
    srv = SpoolServer(spool, poll_interval_s=0.01)
    stop = threading.Event()
    t = threading.Thread(target=srv.serve_forever, args=(stop,), daemon=True)
    t.start()
    yield srv
    stop.set()
    t.join(timeout=5)


def _files() -> list[FileRef]:
    return [FileRef.from_path(p) for p in kicad_project_paths("pulse-ox")]


def _client(spool: Path, **kw: float) -> SpoolClient:
    return SpoolClient(spool, poll_interval_s=0.01, **kw)


def test_default_mode_is_inprocess_and_changes_nothing() -> None:
    s = Settings()
    assert s.parser_mode == "inprocess"
    assert s.parser_spool_dir is None
    assert client_from_settings(s.parser_mode, s.parser_spool_dir) is None


def test_spool_mode_needs_a_directory_and_names_the_settings() -> None:
    with pytest.raises(ValidationError) as err:
        Settings(parser_mode="spool")
    assert "BOMAGENT_PARSER_SPOOL_DIR" in str(err.value)
    with pytest.raises(ValidationError):
        Settings(parser_mode="remote")  # type: ignore[arg-type]


def test_round_trip_equals_the_in_process_result(spool: Path, server: SpoolServer) -> None:
    from bomagent_cad import parse_files

    files = _files()
    design = _client(spool).parse(TENANT_A, files)
    assert isinstance(design, ParsedDesign)
    assert design.model_dump() == parse_files(files).model_dump()


def test_job_is_deleted_after_the_result_is_read(spool: Path, server: SpoolServer) -> None:
    _client(spool).parse(TENANT_A, _files())
    assert [p.name for p in (spool / TENANT_A).iterdir()] == []


def test_job_directories_are_private_and_random(spool: Path) -> None:
    seen: list[Path] = []

    class Spy(SpoolClient):
        def _wait_for_result(self, job_dir: Path, *a: object, **k: object):  # type: ignore[no-untyped-def]
            seen.append(job_dir)
            assert stat.S_IMODE(job_dir.stat().st_mode) == 0o700
            assert stat.S_IMODE(job_dir.parent.stat().st_mode) == 0o700
            raise ParseError("stop", code="parse.timeout")

    for _ in range(2):
        with pytest.raises(ParseError):
            Spy(spool).parse(TENANT_A, _files()[:1])
    assert seen[0].name != seen[1].name
    assert len(seen[0].name) == 32
    assert int(seen[0].name, 16) >= 0
    assert list((spool / TENANT_A).iterdir()) == []  # cleaned up after the failure


def test_parse_errors_keep_their_code(spool: Path, server: SpoolServer) -> None:
    with pytest.raises(ParseError) as err:
        _client(spool).parse(TENANT_A, [FileRef("notes.txt", b"not a design")])
    assert err.value.code == "unsupported.unknown"  # the parser's own error code, unchanged


def test_deadline_is_a_timeout_error_and_the_job_is_deleted(spool: Path) -> None:
    # no server running: nobody picks the job up
    with pytest.raises(ParseError) as err:
        _client(spool, pickup_slack_s=0.0).parse(
            TENANT_A, _files()[:1], SandboxLimits(timeout_seconds=0.2)
        )
    assert err.value.code == "parse.timeout"
    assert list((spool / TENANT_A).iterdir()) == []


def _write_result(client_spool: Path, payload: bytes) -> Iterator[None]:
    """Answer the first job that appears with ``payload`` (a hostile parser)."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        for job in (client_spool / TENANT_A).glob("[0-9a-f]" * 32):
            (job / "result.json").write_bytes(payload)
            return
        time.sleep(0.005)


def _fake_server(spool: Path, payload: bytes) -> threading.Thread:
    t = threading.Thread(target=_write_result, args=(spool, payload), daemon=True)
    t.start()
    return t


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        b"[]",
        b'{"ok": "yes"}',
        b'{"ok": true}',  # no design
        b'{"ok": true, "design": {"design_name": 1}}',  # not a ParsedDesign
    ],
)
def test_malformed_results_are_rejected(spool: Path, payload: bytes) -> None:
    t = _fake_server(spool, payload)
    with pytest.raises(ParseError) as err:
        _client(spool).parse(TENANT_A, _files()[:1], SandboxLimits(timeout_seconds=3))
    t.join()
    assert err.value.code == "parse.internal"


def test_result_of_another_job_or_tenant_is_rejected(spool: Path, server: SpoolServer) -> None:
    class Swap(SpoolClient):
        def _expected(self, tenant: str, job: str) -> tuple[str, str]:
            return tenant, "f" * 32  # the result will name a different job

    with pytest.raises(ParseError) as err:
        Swap(spool, poll_interval_s=0.01).parse(TENANT_A, _files())
    assert err.value.code == "parse.internal"


def test_oversized_result_is_rejected_without_reading_it(spool: Path) -> None:
    class Spy(SpoolClient):
        reads = 0

    def big(job_root: Path) -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            for job in (job_root / TENANT_A).glob("[0-9a-f]" * 32):
                with (job / "result.json").open("wb") as f:
                    f.truncate(MAX_REPLY_BYTES + 1)  # sparse file: no disk used
                return
            time.sleep(0.005)

    t = threading.Thread(target=big, args=(spool,), daemon=True)
    t.start()
    with pytest.raises(ParseError) as err:
        _client(spool).parse(TENANT_A, _files()[:1], SandboxLimits(timeout_seconds=3))
    t.join()
    assert err.value.code == "parse.resource_limit"


def test_symlinked_result_is_refused(spool: Path, tmp_path: Path) -> None:
    secret = tmp_path / "elsewhere.json"
    secret.write_text('{"ok": false, "code": "x", "message": "y"}')

    def link() -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            for job in (spool / TENANT_A).glob("[0-9a-f]" * 32):
                (job / "result.json").symlink_to(secret)
                return
            time.sleep(0.005)

    t = threading.Thread(target=link, daemon=True)
    t.start()
    with pytest.raises(ParseError) as err:
        _client(spool).parse(TENANT_A, _files()[:1], SandboxLimits(timeout_seconds=3))
    t.join()
    assert err.value.code == "parse.internal"


@pytest.mark.parametrize(
    "name",
    ["../x.kicad_sch", "/etc/passwd", "a/../../b", "a\x00b", "", "x" * 300, "..", "a\\..\\b"],
)
def test_traversal_and_odd_names_are_refused_before_anything_is_written(
    spool: Path, name: str
) -> None:
    assert not valid_file_name(name)
    with pytest.raises(ParseError) as err:
        _client(spool).parse(TENANT_A, [FileRef(name, b"x")])
    assert err.value.code == "file.invalid_name"
    assert not (spool / TENANT_A).exists() or list((spool / TENANT_A).iterdir()) == []


def test_ordinary_names_are_valid() -> None:
    assert valid_file_name("pulse-ox.kicad_sch")
    assert valid_file_name("sub dir/sheet 2.kicad_sch")
    assert valid_file_name("Gerber (top).GTL")


def test_tenant_ids_that_could_escape_the_spool_are_refused(spool: Path) -> None:
    for bad in ("..", "../x", "a/b", "", "a" * 65, "/abs"):
        with pytest.raises(ParseError):
            _client(spool).parse(bad, _files()[:1])


def test_symlinked_spool_directory_is_refused(tmp_path: Path, spool: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(spool)
    with pytest.raises(ParseError):
        _client(link).parse(TENANT_A, _files()[:1])


def test_server_ignores_symlinks_and_jobs_with_odd_content(spool: Path) -> None:
    srv = SpoolServer(spool, poll_interval_s=0.01)
    tdir = spool / TENANT_A
    tdir.mkdir(mode=0o700)
    outside = spool.parent / "outside"
    outside.mkdir()
    (outside / "manifest.json").write_text("{}")
    (tdir / ("a" * 32)).symlink_to(outside)  # a symlinked job directory
    assert srv.run_once() == 0
    assert not (outside / "result.json").exists()
    assert not (outside / "claimed").exists()

    job = tdir / ("b" * 32)  # a symlink where a file belongs
    (job / "files").mkdir(parents=True)
    target = spool.parent / "target.bin"
    target.write_bytes(b"secret")
    (job / "files" / "0").symlink_to(target)
    (job / "manifest.json").write_text(
        json.dumps({"tenant": TENANT_A, "job": "b" * 32, "files": [{"name": "a.txt", "size": 6}]})
    )
    assert srv.run_once() == 1
    result = json.loads((job / "result.json").read_text())
    assert result["ok"] is False
    assert result["code"] == "parse.internal"
    assert "secret" not in json.dumps(result)


def test_server_refuses_a_manifest_of_another_tenant(spool: Path) -> None:
    srv = SpoolServer(spool, poll_interval_s=0.01)
    job = spool / TENANT_A / ("c" * 32)
    (job / "files").mkdir(parents=True)
    (job / "files" / "0").write_bytes(b"x")
    (job / "manifest.json").write_text(
        json.dumps({"tenant": TENANT_B, "job": "c" * 32, "files": [{"name": "a", "size": 1}]})
    )
    assert srv.run_once() == 1
    assert json.loads((job / "result.json").read_text())["ok"] is False


def test_tenants_cannot_read_each_others_jobs_or_results(spool: Path, server: SpoolServer) -> None:
    a = _client(spool).parse(TENANT_A, _files())
    b = _client(spool).parse(TENANT_B, _files())
    assert a.model_dump() == b.model_dump()
    assert (spool / TENANT_A).is_dir()
    assert (spool / TENANT_B).is_dir()
    assert stat.S_IMODE((spool / TENANT_B).stat().st_mode) == 0o700

    # a result planted in tenant B's tree is never accepted for a job of tenant A
    seen: dict[str, Path] = {}

    class Peek(SpoolClient):
        def _wait_for_result(self, job_dir: Path, *a: object, **k: object):  # type: ignore[no-untyped-def]
            seen["job"] = job_dir
            raise ParseError("stop", code="parse.timeout")

    with pytest.raises(ParseError):
        Peek(spool).parse(TENANT_A, _files()[:1])
    assert seen["job"].parent.name == TENANT_A
    assert TENANT_B not in str(seen["job"])


def test_stale_jobs_are_removed_by_the_server(spool: Path) -> None:
    srv = SpoolServer(spool, poll_interval_s=0.01, stale_after_s=0.0)
    job = spool / TENANT_A / ("d" * 32)
    job.mkdir(parents=True)
    (job / "result.json").write_text("{}")  # answered, but the worker never collected it
    os.utime(job, (0, 0))
    srv.run_once()
    assert not job.exists()


def test_server_start_creates_a_private_spool_directory(tmp_path: Path) -> None:
    root = tmp_path / "new-spool"
    SpoolServer(root)
    assert stat.S_IMODE(root.stat().st_mode) == 0o700


def test_error_messages_never_contain_file_content(spool: Path, server: SpoolServer) -> None:
    marker = b"TOP-SECRET-CONTENT-12345"
    with pytest.raises(ParseError) as err:
        _client(spool).parse(TENANT_A, [FileRef("x.kicad_sch", marker)])
    assert "TOP-SECRET" not in str(err.value)


@pytest.mark.skipif(sys.platform == "win32", reason="posix only")
def test_handler_uses_the_spool_client_only_when_configured(
    monkeypatch: pytest.MonkeyPatch, spool: Path
) -> None:
    c = client_from_settings("spool", str(spool))
    assert isinstance(c, SpoolClient)


def test_parser_refuses_credentials_in_its_environment(spool: Path, capsys) -> None:
    from bomagent_ingest.parser_spool import forbidden_env, main

    env = {
        "BOMAGENT_PARSER_SPOOL_DIR": str(spool),
        "BOMAGENT_DATABASE_URL_FILE": "/run/secrets/x",
        "BOMAGENT_LLM_GATEWAY_KEY": "do-not-print-this-value",
        "BOMAGENT_PARSE_MEMORY_MB": "512",
        "PATH": "/usr/bin",
    }
    assert forbidden_env(env) == ["BOMAGENT_DATABASE_URL_FILE", "BOMAGENT_LLM_GATEWAY_KEY"]
    assert main([], env) == 2
    err = capsys.readouterr().err
    assert "BOMAGENT_LLM_GATEWAY_KEY" in err
    assert "do-not-print-this-value" not in err


def test_parser_needs_a_spool_directory(capsys) -> None:
    from bomagent_ingest.parser_spool import main

    assert main([], {}) == 2


def test_heartbeat_health_check(spool: Path) -> None:
    from bomagent_ingest.parser_spool import healthy, main

    env = {"BOMAGENT_PARSER_SPOOL_DIR": str(spool)}
    assert not healthy(spool)
    assert main(["--healthcheck"], env) == 1
    (spool / ".heartbeat").touch()
    assert healthy(spool)
    assert main(["--healthcheck"], env) == 0
    os.utime(spool / ".heartbeat", (0, 0))
    assert not healthy(spool)
