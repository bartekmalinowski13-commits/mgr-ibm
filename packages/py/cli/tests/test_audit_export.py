"""``bomagent-ops audit-export`` (ONP-14): JSON lines / RFC 5424 syslog for a SIEM."""
# ruff: noqa: PT011, PT018, ASYNC240

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from bomagent_cli.audit_export import (
    SYSLOG_PREFIX,
    StateFileError,
    export_events,
    format_jsonl,
    format_syslog,
)
from bomagent_cli.ops import app
from bomagent_common.audit import AuditEvent, emit_audit
from bomagent_common.db import tenant_transaction

runner = CliRunner()
T1 = uuid.UUID("11111111-1111-1111-1111-111111111111")
T2 = uuid.UUID("22222222-2222-2222-2222-222222222222")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("BOMAGENT_"):
            monkeypatch.delenv(name)


def _event(tenant: uuid.UUID, seq: int, **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": str(uuid.UUID(int=seq + tenant.int % 1000)),
        "tenant_id": str(tenant),
        "seq": seq,
        "occurred_at": datetime(2026, 12, 1, 10, seq, tzinfo=UTC).isoformat(),
        "actor_type": "user",
        "actor_id": "user-1",
        "action": "project.created",
        "object_type": "project",
        "object_id": f"p{seq}",
        "source_ip": "10.0.0.7",
        "request_id": f"r{seq}",
        "trace_id": None,
        "prev_hash": f"h{seq - 1}",
        "hash": f"h{seq}",
    }
    base.update(kw)
    return base


class FakeSource:
    def __init__(self, events: dict[uuid.UUID, list[dict[str, Any]]]) -> None:
        self.data = events
        self.calls: list[tuple[uuid.UUID, int | None, datetime | None]] = []

    async def tenants(self) -> list[uuid.UUID]:
        return sorted(self.data)

    async def events(
        self, tenant: uuid.UUID, after_seq: int | None, since: datetime | None, limit: int
    ) -> list[dict[str, Any]]:
        self.calls.append((tenant, after_seq, since))
        rows = [e for e in self.data[tenant] if after_seq is None or e["seq"] > after_seq]
        if after_seq is None and since is not None:
            rows = [e for e in rows if datetime.fromisoformat(e["occurred_at"]) >= since]
        return sorted(rows, key=lambda e: e["seq"])[:limit]


async def test_jsonl_export_from_state(tmp_path: Path):
    source = FakeSource(
        {T1: [_event(T1, s) for s in (1, 2, 3)], T2: [_event(T2, 1), _event(T2, 2)]}
    )
    state = tmp_path / "state.json"
    state.write_text(json.dumps({str(T1): 2}))
    out = io.StringIO()
    await export_events(source, state, out, fmt="jsonl", since=None, orgs=None)
    rows = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [(r["tenant_id"], r["seq"]) for r in rows] == [(str(T1), 3), (str(T2), 1), (str(T2), 2)]
    assert set(rows[0]) == {
        "id", "tenant_id", "seq", "occurred_at", "actor_type", "actor_id", "action",
        "object_type", "object_id", "source_ip", "request_id", "trace_id", "prev_hash", "hash",
    }  # fmt: skip
    assert json.loads(state.read_text()) == {str(T1): 3, str(T2): 2}
    # a second run exports nothing new
    again = io.StringIO()
    await export_events(source, state, again, fmt="jsonl", since=None, orgs=None)
    assert again.getvalue() == ""


async def test_since_applies_only_to_tenants_without_state(tmp_path: Path):
    source = FakeSource(
        {T1: [_event(T1, s) for s in (1, 2, 3)], T2: [_event(T2, s) for s in (1, 2, 3)]}
    )
    state = tmp_path / "state.json"
    state.write_text(json.dumps({str(T1): 1}))
    out = io.StringIO()
    since = datetime(2026, 12, 1, 10, 3, tzinfo=UTC)
    await export_events(source, state, out, fmt="jsonl", since=since, orgs=None)
    got = [(json.loads(x)["tenant_id"], json.loads(x)["seq"]) for x in out.getvalue().splitlines()]
    assert got == [(str(T1), 2), (str(T1), 3), (str(T2), 3)]


async def test_orgs_filter(tmp_path: Path):
    source = FakeSource({T1: [_event(T1, 1)], T2: [_event(T2, 1)]})
    out = io.StringIO()
    await export_events(source, tmp_path / "s.json", out, fmt="jsonl", since=None, orgs=[T2])
    assert [json.loads(x)["tenant_id"] for x in out.getvalue().splitlines()] == [str(T2)]


class _FailingStream(io.StringIO):
    def flush(self) -> None:
        raise OSError("disk full")


async def test_state_advances_only_after_write(tmp_path: Path):
    source = FakeSource({T1: [_event(T1, 1), _event(T1, 2)]})
    state = tmp_path / "state.json"
    state.write_text(json.dumps({str(T1): 0}))
    with pytest.raises(OSError):
        await export_events(source, state, _FailingStream(), fmt="jsonl", since=None, orgs=None)
    assert json.loads(state.read_text()) == {str(T1): 0}
    assert not list(tmp_path.glob("*.tmp"))  # no leftover temporary file
    # a missing state file is created only after a good write
    fresh = tmp_path / "fresh.json"
    with pytest.raises(OSError):
        await export_events(source, fresh, _FailingStream(), fmt="jsonl", since=None, orgs=None)
    assert not fresh.exists()
    await export_events(source, fresh, io.StringIO(), fmt="jsonl", since=None, orgs=None)
    assert json.loads(fresh.read_text()) == {str(T1): 2}


def test_syslog_rfc5424_and_escaping():
    event = _event(T1, 7, action='a"b\\c]d', object_id="x\ny")
    line = format_syslog(event, hostname="host-1")
    assert line.startswith(SYSLOG_PREFIX) and SYSLOG_PREFIX == "<110>1 "
    header = re.match(
        r"^<110>1 (\S+) host-1 bomagent - audit "
        r'\[bomagent@32473 tenant="([^"]*)" seq="(\d+)" action="((?:[^"\\\]]|\\["\\\]])*)"\] (.*)$',
        line,
    )
    assert header, line
    assert datetime.fromisoformat(header.group(1).replace("Z", "+00:00")).tzinfo is not None
    assert header.group(2) == str(T1) and header.group(3) == "7"
    assert header.group(4) == 'a\\"b\\\\c\\]d'
    assert json.loads(header.group(5)) == event  # MSG is the JSON record
    assert "\n" not in line


def test_jsonl_is_one_line_per_event():
    assert "\n" not in format_jsonl(_event(T1, 1, object_id="a\nb"))


# ------------------------------------------------------------------ CLI and database


def test_cli_reports_error_type_only_and_no_secret(tmp_path, monkeypatch):
    secret = "pw-Xz91-secret"
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", f"postgresql+psycopg://app:{secret}@127.0.0.1:1/x")
    monkeypatch.setenv(
        "BOMAGENT_PLATFORM_DATABASE_URL", f"postgresql+psycopg://plat:{secret}@127.0.0.1:1/x"
    )
    state = tmp_path / "state.json"
    result = runner.invoke(app, ["audit-export", "--state", str(state), "--output", "-"])
    assert result.exit_code == 1
    assert secret not in result.output
    assert not state.exists()


def test_cli_requires_database_settings(tmp_path):
    result = runner.invoke(app, ["audit-export", "--state", str(tmp_path / "s.json")])
    assert result.exit_code == 2
    assert "BOMAGENT_DATABASE_URL" in result.output


def test_cli_rejects_bad_arguments(tmp_path, monkeypatch):
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", "postgresql+psycopg://a:b@127.0.0.1:1/x")
    monkeypatch.setenv("BOMAGENT_PLATFORM_DATABASE_URL", "postgresql+psycopg://a:b@127.0.0.1:1/x")
    base = ["audit-export", "--state", str(tmp_path / "s.json")]
    assert runner.invoke(app, [*base, "--since", "yesterday"]).exit_code == 2
    assert runner.invoke(app, [*base, "--format", "xml"]).exit_code == 2
    assert runner.invoke(app, [*base, "--org", "not-a-uuid"]).exit_code == 2


async def _seed(app_engine, tenant, n: int, label: str) -> None:
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        for i in range(n):
            await emit_audit(
                conn,
                AuditEvent(
                    action="project.created",
                    object_type="project",
                    object_id=f"{label}-{i}",
                    after={"customer_secret": "must-not-be-exported"},
                    source_ip="192.0.2.9",
                ),
                tenant,
            )


async def test_export_reads_each_tenant_under_rls(
    tmp_path, monkeypatch, db_urls, make_tenant, app_engine
):
    t1, t2 = await make_tenant(), await make_tenant()
    await _seed(app_engine, t1, 3, "alpha")
    await _seed(app_engine, t2, 2, "beta")
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", db_urls.app)
    monkeypatch.setenv("BOMAGENT_PLATFORM_DATABASE_URL", db_urls.platform)
    state, out = tmp_path / "state.json", tmp_path / "audit.jsonl"
    args = ["audit-export", "--state", str(state), "--output", str(out)]
    result = await asyncio.to_thread(runner.invoke, app, args)
    assert result.exit_code == 0, result.output
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    mine = {str(t1.tenant_id): "alpha", str(t2.tenant_id): "beta"}
    for tid, label in mine.items():
        own = [r for r in rows if r["tenant_id"] == tid]
        assert [r["seq"] for r in own] == list(range(1, len(own) + 1))
        assert own and all(r["object_id"].startswith(label) for r in own)
        assert all(r["source_ip"] == "192.0.2.9" and r["hash"] for r in own)
    assert "must-not-be-exported" not in out.read_text()  # before/after are not exported
    saved = json.loads(state.read_text())
    assert saved[str(t1.tenant_id)] == 3 and saved[str(t2.tenant_id)] == 2
    # --org restricts the export; new events only after the saved state
    await _seed(app_engine, t1, 1, "alpha-new")
    out2 = tmp_path / "again.jsonl"
    args2 = [
        "audit-export",
        "--state",
        str(state),
        "--output",
        str(out2),
        "--org",
        str(t1.tenant_id),
    ]
    result = await asyncio.to_thread(runner.invoke, app, args2)
    assert result.exit_code == 0, result.output
    new = [json.loads(x) for x in out2.read_text().splitlines()]
    assert [(r["tenant_id"], r["seq"]) for r in new] == [(str(t1.tenant_id), 4)]


async def test_no_secret_in_output(tmp_path, monkeypatch, db_urls, make_tenant, app_engine):
    secret = "pw-leak-check-77"
    t1 = await make_tenant()
    await _seed(app_engine, t1, 1, "gamma")
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", db_urls.app)
    monkeypatch.setenv("BOMAGENT_PLATFORM_DATABASE_URL", db_urls.platform)
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD", secret)
    monkeypatch.setenv("BOMAGENT_API_KEY_PEPPER", secret)
    out = tmp_path / "audit.log"
    args = ["audit-export", "--state", str(tmp_path / "s.json"), "--format", "syslog"]
    result = await asyncio.to_thread(runner.invoke, app, [*args, "--output", str(out)])
    assert result.exit_code == 0, result.output
    text = out.read_text()
    assert text.startswith("<110>1 ")
    for value in (secret, db_urls.app, db_urls.platform):
        assert value not in text and value not in result.output
    assert "password" not in text.lower()


# ------------------------------------------------------------------ review follow-ups


async def test_state_file_is_private(tmp_path: Path):
    source = FakeSource({T1: [_event(T1, 1)]})
    state = tmp_path / "state.json"
    state.write_text("{}")
    state.chmod(0o644)
    await export_events(source, state, io.StringIO(), fmt="jsonl", since=None, orgs=None)
    assert state.stat().st_mode & 0o777 == 0o600
    fresh = tmp_path / "fresh.json"
    await export_events(source, fresh, io.StringIO(), fmt="jsonl", since=None, orgs=None)
    assert fresh.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "content",
    ["not json", "[1, 2]", '{"a": true}', '{"a": -1}', '{"a": "3"}', '{"a": 1.5}'],
)
async def test_corrupt_state_is_rejected(tmp_path: Path, content: str):
    state = tmp_path / "state.json"
    state.write_text(content)
    source = FakeSource({T1: [_event(T1, 1)]})
    out = io.StringIO()
    with pytest.raises(StateFileError):
        await export_events(source, state, out, fmt="jsonl", since=None, orgs=None)
    assert out.getvalue() == "" and state.read_text() == content


def test_cli_corrupt_state_gives_clear_message(tmp_path, monkeypatch):
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", "postgresql+psycopg://a:b@127.0.0.1:1/x")
    monkeypatch.setenv("BOMAGENT_PLATFORM_DATABASE_URL", "postgresql+psycopg://a:b@127.0.0.1:1/x")
    state = tmp_path / "state.json"
    state.write_text('{"a": -1}')
    result = runner.invoke(app, ["audit-export", "--state", str(state)])
    assert result.exit_code == 1
    assert "state file" in result.output


async def test_batches_and_resume_after_crash(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("bomagent_cli.audit_export._BATCH", 2)
    source = FakeSource({T1: [_event(T1, s) for s in range(1, 6)]})
    state = tmp_path / "state.json"

    class CrashOnSecondFlush(io.StringIO):
        flushes = 0

        def flush(self) -> None:
            type(self).flushes += 1
            if type(self).flushes == 2:
                raise OSError("crash")

    first = CrashOnSecondFlush()
    with pytest.raises(OSError):
        await export_events(source, state, first, fmt="jsonl", since=None, orgs=None)
    # batch 1 (seq 1-2) was flushed and recorded; batch 2 (3-4) was written but not flushed
    assert json.loads(state.read_text()) == {str(T1): 2}
    resumed = io.StringIO()
    count = await export_events(source, state, resumed, fmt="jsonl", since=None, orgs=None)
    seqs = [json.loads(x)["seq"] for x in resumed.getvalue().splitlines()]
    assert seqs == [3, 4, 5] and count == 3
    assert json.loads(state.read_text()) == {str(T1): 5}
    assert all(c[1] is not None for c in source.calls[2:])


def test_events_query_filters_on_tenant():
    from bomagent_cli.audit_export import _SELECT

    assert ":tenant" in str(_SELECT)
