"""Outbox (queue messages committed with their rows) and the stuck-run reaper."""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import text

from bomagent_api import maintenance
from bomagent_api.app import Settings, create_app
from bomagent_api.maintenance import MAINTENANCE_LOCK_KEY, sweep
from bomagent_common.db import tenant_transaction
from bomagent_common.messaging import InMemoryQueue, Message
from bomagent_common.storage import InMemoryObjectStore
from bomagent_testing.api import mark_files_parsed
from bomagent_testing.kb import make_kb

pytestmark = pytest.mark.integration


class BrokenQueue(InMemoryQueue):
    def __init__(self) -> None:
        super().__init__()
        self.down = True

    async def send(self, message: Message) -> None:
        if self.down:
            raise ConnectionError("queue unavailable")
        await super().send(message)


async def test_queue_outage_is_bridged_by_the_outbox(app_engine, platform_engine):
    queues = {"ingest": BrokenQueue(), "runs": BrokenQueue()}
    app = create_app(
        Settings(environment="test", auth_mode="local"),
        engine=app_engine,
        platform_engine=platform_engine,
        store=InMemoryObjectStore(enforce_tenant=False),
        queues=queues,
        kb=make_kb(),
    )
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://a")
    s = uuid.uuid4().hex[:6]
    tok = (await c.post("/v1/dev/token", json={"sub": f"o-{s}", "email": f"o-{s}@x.eu"})).json()
    auth = {"Authorization": f"Bearer {tok['access_token']}"}
    org = await c.post("/v1/organizations", headers=auth, json={"name": s, "slug": f"ob-{s}"})
    owner = auth | {"X-Org-Id": org.json()["id"]}
    pid = (await c.post("/v1/projects", headers=owner, json={"name": "p"})).json()["id"]
    up = await c.post(
        f"/v1/projects/{pid}/files", headers=owner, files={"file": ("a.kicad_sch", b"x")}
    )
    assert up.status_code == 201  # committed although the queue is down
    await mark_files_parsed(app_engine, owner["X-Org-Id"])
    run = await c.post("/v1/runs", headers=owner, json={"project_id": pid, "variant": "B"})
    assert run.status_code == 202
    assert len(queues["ingest"]) == len(queues["runs"]) == 0

    for q in queues.values():
        q.down = False
    sent = await sweep(app_engine, platform_engine, queues, run_timeout_s=3600, outbox_grace_s=0)
    assert sent["sent"] >= 2
    assert len(queues["ingest"]) == 1
    assert len(queues["runs"]) == 1
    (item,) = await queues["runs"].receive()
    assert item.message.payload["run_id"] == run.json()["id"]
    again = await sweep(app_engine, platform_engine, queues, run_timeout_s=3600, outbox_grace_s=0)
    assert len(queues["runs"]) + again["sent"] <= 1  # nothing is sent twice


async def test_stuck_runs_are_reaped(app_engine, platform_engine, make_tenant):
    tenant = await make_tenant()
    pid, stuck, fresh = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        await conn.execute(
            text(
                "INSERT INTO projects.projects (id, tenant_id, name, created_by)"
                " VALUES (:i, :t, 'p', 'u')"
            ),
            {"i": pid, "t": tenant.tenant_id},
        )
        for rid, age in ((stuck, "2 hours"), (fresh, "1 minute")):
            await conn.execute(
                text(
                    "INSERT INTO runs.runs (pre_revisions, id, tenant_id, project_id, variant,"
                    " runtime,"
                    " model_id, created_by, status, started_at) VALUES (true, :r, :t, :p, 'B',"
                    " 'langgraph_b', 'fake-closed', 'u', 'running',"
                    " now() - CAST(:age AS interval))"
                ),
                {"r": rid, "t": tenant.tenant_id, "p": pid, "age": age},
            )
    from bomagent_common.config import ServiceSettings
    from bomagent_common.telemetry import configure_telemetry, metric_reader

    configure_telemetry(ServiceSettings(service_name="test", environment="test"))

    def failed_b() -> float:
        data = metric_reader().get_metrics_data()
        return sum(
            float(dp.value)
            for rm in (data.resource_metrics if data else [])
            for sm in rm.scope_metrics
            for m in sm.metrics
            if m.name == "bomagent_runs_total"
            for dp in m.data.data_points
            if dict(dp.attributes) == {"status": "failed", "variant": "B"}
        )

    before = failed_b()
    result = await sweep(app_engine, platform_engine, {}, run_timeout_s=3600)
    assert result["reaped"] >= 1
    assert failed_b() - before >= 1  # a reaped run is a failed run in the metrics too
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        states = {
            r.id: r.status for r in await conn.execute(text("SELECT id, status FROM runs.runs"))
        }
        actions = (await conn.execute(text("SELECT action FROM audit.events"))).scalars().all()
    assert states == {stuck: "failed", fresh: "running"}
    assert actions == ["run.failed"]


async def test_a_running_run_with_a_recent_checkpoint_is_not_reaped(
    app_engine, platform_engine, make_tenant
):
    """The reaper must not race the resume of an interrupted run: a run counts as stuck when
    it has been idle (no start, takeover or checkpoint) for ``run_timeout_s``, so takeover
    (after ``resume_stale_after_s`` idle) always comes first."""
    tenant = await make_tenant()
    pid, busy, idle = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        await conn.execute(
            text(
                "INSERT INTO projects.projects (id, tenant_id, name, created_by)"
                " VALUES (:i, :t, 'p', 'u')"
            ),
            {"i": pid, "t": tenant.tenant_id},
        )
        for rid in (busy, idle):
            await conn.execute(
                text(
                    "INSERT INTO runs.runs (pre_revisions, id, tenant_id, project_id, variant,"
                    " runtime,"
                    " model_id, created_by, status, started_at) VALUES (true, :r, :t, :p, 'A',"
                    " 'langgraph_a', 'fake-closed', 'u', 'running', now() - interval '2 hours')"
                ),
                {"r": rid, "t": tenant.tenant_id, "p": pid},
            )
        for rid, age in ((busy, "1 minute"), (idle, "90 minutes")):
            await conn.execute(
                text(
                    "INSERT INTO runs.graph_checkpoints (tenant_id, run_id, checkpoint_id,"
                    " checkpoint_type, checkpoint, metadata_type, metadata, created_at)"
                    " VALUES (:t, :r, 'c1', 'json', '\\x00', 'json', '\\x00',"
                    " now() - CAST(:age AS interval))"
                ),
                {"t": tenant.tenant_id, "r": rid, "age": age},
            )
    await sweep(app_engine, platform_engine, {}, run_timeout_s=3600)
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        states = {
            r.id: r.status for r in await conn.execute(text("SELECT id, status FROM runs.runs"))
        }
    assert states == {busy: "running", idle: "failed"}


async def test_a_hard_killed_run_is_left_to_its_redelivery_before_it_is_reaped(
    app_engine, platform_engine, make_tenant
):
    """Worker killed without a hand-back: the message comes back after the queue's visibility
    timeout and is taken over once the run is stale. The reaper must not fail the run inside
    visibility timeout + resume threshold of its start (they would fall due together)."""
    from bomagent_api.maintenance import RUNNING_REAP_GRACE_S
    from bomagent_common.messaging import QUEUE_VISIBILITY_S, RUN_RESUME_STALE_S

    assert QUEUE_VISIBILITY_S["runs"] + RUN_RESUME_STALE_S <= RUNNING_REAP_GRACE_S
    tenant = await make_tenant()
    pid, killed, long_dead = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        await conn.execute(
            text(
                "INSERT INTO projects.projects (id, tenant_id, name, created_by)"
                " VALUES (:i, :t, 'p', 'u')"
            ),
            {"i": pid, "t": tenant.tenant_id},
        )
        for rid, age_s in ((killed, 3900), (long_dead, RUNNING_REAP_GRACE_S + 60)):
            await conn.execute(
                text(
                    "INSERT INTO runs.runs (pre_revisions, id, tenant_id, project_id, variant,"
                    " runtime,"
                    " model_id, created_by, status, started_at) VALUES (true, :r, :t, :p, 'A',"
                    " 'langgraph_a', 'fake-closed', 'u', 'running',"
                    " now() - make_interval(secs => :age))"
                ),
                {"r": rid, "t": tenant.tenant_id, "p": pid, "age": age_s},
            )
    await sweep(app_engine, platform_engine, {}, run_timeout_s=3600)
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        states = {
            r.id: r.status for r in await conn.execute(text("SELECT id, status FROM runs.runs"))
        }
    assert states == {killed: "running", long_dead: "failed"}


async def test_stale_queued_runs_are_reaped(app_engine, platform_engine, make_tenant):
    tenant = await make_tenant()
    pid, rid = uuid.uuid4(), uuid.uuid4()
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        await conn.execute(
            text(
                "INSERT INTO projects.projects (id, tenant_id, name, created_by)"
                " VALUES (:i, :t, 'p', 'u')"
            ),
            {"i": pid, "t": tenant.tenant_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs.runs (pre_revisions, id, tenant_id, project_id, variant,"
                " runtime, model_id,"
                " created_by, created_at) VALUES (true, :r, :t, :p, 'B', 'langgraph_b',"
                " 'fake-closed', 'u', now() - interval '3 days')"
            ),
            {"r": rid, "t": tenant.tenant_id, "p": pid},
        )
    await sweep(app_engine, platform_engine, {}, run_timeout_s=3600)
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        status = (
            await conn.execute(text("SELECT status FROM runs.runs WHERE id = :i"), {"i": rid})
        ).scalar()
    assert status == "failed"


async def test_files_and_documents_left_by_a_dead_letter_are_failed(
    app_engine, platform_engine, make_tenant
):
    """Ingest review I5: a message that dead-lettered leaves its files ``uploaded`` and its
    KB document ``pending`` for good - the sweep fails them with a reason and an audit event."""
    from bomagent_common.db import platform_transaction
    from bomagent_common.tenancy import tenant_scope
    from bomagent_kb import DocumentMeta, Scope

    tenant = await make_tenant()
    kb = make_kb()
    pid, stale, fresh = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        await conn.execute(
            text(
                "INSERT INTO projects.projects (id, tenant_id, name, created_by)"
                " VALUES (:i, :t, 'p', 'u')"
            ),
            {"i": pid, "t": tenant.tenant_id},
        )
        rev = uuid.uuid4()
        await conn.execute(
            text(
                "INSERT INTO projects.revisions (id, tenant_id, project_id, seq, label,"
                " created_by) VALUES (:r, :t, :p, 1, 'v1', 'u')"
            ),
            {"r": rev, "t": tenant.tenant_id, "p": pid},
        )
        for fid, name, age in (
            (stale, "a.kicad_sch", "10 hours"),
            (fresh, "b.kicad_sch", "1 minute"),
        ):
            await conn.execute(
                text(
                    "INSERT INTO projects.files (id, tenant_id, project_id, revision_id, name,"
                    " object_key, sha256, size_bytes, created_by, created_at) VALUES (:f, :t,"
                    " :p, :v, :n, :k,"
                    " repeat('a', 64), 1, 'u', now() - CAST(:age AS interval))"
                ),
                {
                    "f": fid,
                    "t": tenant.tenant_id,
                    "p": pid,
                    "v": rev,
                    "n": name,
                    "k": f"x/{name}",
                    "age": age,
                },
            )
    docs = {}
    with tenant_scope(tenant):
        async with tenant_transaction(app_engine) as conn:
            for label in ("stale", "fresh"):
                docs[label] = await kb.add_document(
                    conn,
                    DocumentMeta(
                        title=label,
                        mime_type="text/plain",
                        sha256=uuid.uuid4().hex * 2,
                        size_bytes=1,
                    ),
                    scope=Scope.TENANT,
                    created_by="u",
                )
            await conn.execute(
                text("UPDATE kb.documents SET created_at = now() - interval '1 day' WHERE id = :i"),
                {"i": docs["stale"]},
            )
    async with platform_transaction(platform_engine) as conn:
        global_doc = await kb.add_document(
            conn,
            DocumentMeta(
                title="g", mime_type="text/plain", sha256=uuid.uuid4().hex * 2, size_bytes=1
            ),
            scope=Scope.GLOBAL,
            created_by="pipeline",
        )
        await conn.execute(
            text("UPDATE kb.documents SET created_at = now() - interval '1 day' WHERE id = :i"),
            {"i": global_doc},
        )

    result = await sweep(app_engine, platform_engine, {}, run_timeout_s=3600)
    assert result["stale_files"] >= 1
    assert result["stale_documents"] >= 2

    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        files = {
            r.id: r
            for r in await conn.execute(text("SELECT id, status, summary FROM projects.files"))
        }
        documents = {
            r.id: r
            for r in await conn.execute(
                text("SELECT id, status, error FROM kb.documents WHERE scope = 'tenant'")
            )
        }
        actions = (await conn.execute(text("SELECT action FROM audit.events"))).scalars().all()
    assert files[stale].status == "failed"
    assert files[stale].summary["error"] == "ingest.timeout"
    assert files[stale].summary["message"]  # a reason the UI can show
    assert files[fresh].status == "uploaded"
    assert documents[docs["stale"]].status == "failed"
    assert "did not finish" in documents[docs["stale"]].error
    assert documents[docs["fresh"]].status == "pending"
    assert "project.files_failed" in actions
    assert "kb.document.failed" in actions
    async with platform_transaction(platform_engine) as conn:
        status = (
            await conn.execute(
                text("SELECT status FROM kb.documents WHERE id = :i"), {"i": global_doc}
            )
        ).scalar()
    assert status == "failed"


async def test_sweep_exports_one_anchor_per_tenant_and_day_and_verify_uses_it(
    app_engine, platform_engine, make_tenant, tmp_path
):
    """The head of the audit chain is exported once a day to write-once storage; a stored
    anchor that no longer matches the chain marks it broken (rewritten history)."""
    from bomagent_common.audit import ChainAnchor, chain_head, verify_chain
    from bomagent_common.audit_anchor import FileAnchorSink, load_anchors

    tenant = await make_tenant()
    sink = FileAnchorSink(tmp_path)
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        await conn.execute(
            text(
                "INSERT INTO projects.projects (id, tenant_id, name, created_by)"
                " VALUES (:i, :t, 'p', 'u')"
            ),
            {"i": uuid.uuid4(), "t": tenant.tenant_id},
        )
        from bomagent_common.audit import AuditEvent, emit_audit

        await emit_audit(
            conn,
            AuditEvent(action="project.created", object_type="p", object_id="1"),
            tenant,
        )
        head = await chain_head(conn, tenant.tenant_id)
    assert head is not None

    for _ in range(2):  # a second sweep the same day must not write again
        await sweep(app_engine, platform_engine, {}, run_timeout_s=3600, anchor_sink=sink)
    anchors = await load_anchors(sink, tenant.tenant_id)
    assert anchors == [head]
    assert len(await sink.list(f"audit-anchors/{tenant.tenant_id}/")) == 1
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        assert (await verify_chain(conn, tenant.tenant_id, anchors)).ok
        forged = [ChainAnchor(head.seq, "0" * 64)]
        assert (await verify_chain(conn, tenant.tenant_id, forged)).first_broken_seq == head.seq


async def test_sweep_expires_idempotency_keys_after_a_day(app_engine, platform_engine, make_tenant):
    """SEC-17: stored idempotency responses live 24 h, not for ever (own tenant only)."""
    tenant, other = await make_tenant(), await make_tenant()

    async def put(tenant_id: uuid.UUID, key: str, age: str) -> None:
        async with tenant_transaction(app_engine, tenant_id) as conn:
            await conn.execute(
                text(
                    "INSERT INTO app.idempotency_keys (tenant_id, key, request_hash,"
                    " status_code, response, created_at) VALUES (:t, :k, 'h', 201,"
                    " CAST('{}' AS jsonb), now() - CAST(:a AS interval))"
                ),
                {"t": tenant_id, "k": key, "a": age},
            )

    async def keys(tenant_id: uuid.UUID) -> set[str]:
        async with tenant_transaction(app_engine, tenant_id) as conn:
            rows = await conn.execute(text("SELECT key FROM app.idempotency_keys"))
            return set(rows.scalars().all())

    await put(tenant.tenant_id, "old-key-12345", "2 days")
    await put(tenant.tenant_id, "fresh-key-12345", "1 hour")
    await put(other.tenant_id, "other-old-12345", "5 days")
    result = await sweep(app_engine, platform_engine, {}, run_timeout_s=3600)
    assert result["expired_keys"] >= 2
    assert await keys(tenant.tenant_id) == {"fresh-key-12345"}
    assert await keys(other.tenant_id) == set()


async def test_sweep_expires_old_rate_windows_of_every_tenant(
    app_engine, platform_engine, make_tenant
):
    """DATA-01: windows of subjects that never return are removed after an hour."""
    tenant, other = await make_tenant(), await make_tenant()

    async def put(tenant_id: uuid.UUID, subject: str, age: str) -> None:
        async with tenant_transaction(app_engine, tenant_id) as conn:
            await conn.execute(
                text(
                    "INSERT INTO app.rate_windows (tenant_id, subject, window_start, hits)"
                    " VALUES (:t, :s, now() - CAST(:a AS interval), 3)"
                ),
                {"t": tenant_id, "s": subject, "a": age},
            )

    async def subjects(tenant_id: uuid.UUID) -> set[str]:
        async with tenant_transaction(app_engine, tenant_id) as conn:
            return set((await conn.execute(text("SELECT subject FROM app.rate_windows"))).scalars())

    await put(tenant.tenant_id, "gone-user", "3 hours")
    await put(tenant.tenant_id, "active-user", "10 seconds")
    await put(other.tenant_id, "other-gone", "2 days")
    result = await sweep(app_engine, platform_engine, {}, run_timeout_s=3600)
    assert result["expired_windows"] >= 2
    assert await subjects(tenant.tenant_id) == {"active-user"}
    assert await subjects(other.tenant_id) == set()


async def _lock_is_held(platform_engine) -> bool:
    """True when another session holds the maintenance lock (probe, releases at once)."""
    async with platform_engine.connect() as conn:
        got = (
            await conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": MAINTENANCE_LOCK_KEY})
        ).scalar_one()
        if got:
            await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": MAINTENANCE_LOCK_KEY})
        await conn.rollback()
    return not got


async def test_second_replica_skips_while_the_first_holds_the_lock(
    app_engine, platform_engine, make_tenant
):
    tenant = await make_tenant()
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        await conn.execute(
            text(
                "INSERT INTO app.idempotency_keys (tenant_id, key, request_hash, status_code,"
                " response, created_at) VALUES (:t, 'leader-old-12345', 'h', 201,"
                " CAST('{}' AS jsonb), now() - interval '3 days')"
            ),
            {"t": tenant.tenant_id},
        )

    async def old_keys() -> int:
        async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
            return int(
                (await conn.execute(text("SELECT count(*) FROM app.idempotency_keys"))).scalar_one()
            )

    # the "first replica": a separate database session holding the lock
    async with platform_engine.connect() as leader:
        await leader.execute(text("SELECT pg_advisory_lock(:k)"), {"k": MAINTENANCE_LOCK_KEY})
        try:
            skipped = await sweep(app_engine, platform_engine, {}, run_timeout_s=3600)
            assert skipped == dict.fromkeys(skipped, 0)
            assert await old_keys() == 1  # nothing was swept
        finally:
            await leader.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": MAINTENANCE_LOCK_KEY})
            await leader.rollback()

    done = await sweep(app_engine, platform_engine, {}, run_timeout_s=3600)
    assert done["expired_keys"] >= 1
    assert await old_keys() == 0


async def test_lock_is_released_after_the_sweep(app_engine, platform_engine, monkeypatch):
    await sweep(app_engine, platform_engine, {}, run_timeout_s=3600)
    assert not await _lock_is_held(platform_engine)

    async def boom(*_a, **_k):
        raise RuntimeError("sweep failed")

    monkeypatch.setattr(maintenance, "_sweep", boom)
    with pytest.raises(RuntimeError, match="sweep failed"):
        await sweep(app_engine, platform_engine, {}, run_timeout_s=3600)
    assert not await _lock_is_held(platform_engine)  # released although the sweep raised


async def test_sweep_publishes_the_queue_depth_gauge(app_engine, platform_engine):
    from bomagent_common.config import ServiceSettings
    from bomagent_common.telemetry import configure_telemetry, prometheus_reader

    configure_telemetry(ServiceSettings(service_name="test", environment="test"))
    await maintenance.publish_queue_depth(platform_engine, {"never-used-queue": InMemoryQueue()})
    text = prometheus_reader().render()
    # a known queue without rows reports zero rather than being absent
    assert 'bomagent_queue_messages{queue="never-used-queue",state="ready"} 0' in text
    assert 'bomagent_queue_messages{queue="never-used-queue",state="dead"} 0' in text


async def test_queue_gauge_is_cleared_without_leadership_and_on_a_failed_read(
    app_engine, platform_engine, monkeypatch
):
    from bomagent_common import metrics
    from bomagent_common.config import ServiceSettings
    from bomagent_common.telemetry import configure_telemetry, prometheus_reader

    configure_telemetry(ServiceSettings(service_name="test", environment="test"))
    queues = {"gauge-queue": InMemoryQueue()}

    def present() -> bool:
        return "bomagent_queue_messages" in prometheus_reader().render()

    # leader: fresh values are present
    await sweep(app_engine, platform_engine, queues, run_timeout_s=3600, interval_s=30)
    assert present()
    # lost leadership (another session holds the lock): this process exports nothing
    async with platform_engine.connect() as leader:
        await leader.execute(text("SELECT pg_advisory_lock(:k)"), {"k": MAINTENANCE_LOCK_KEY})
        try:
            await sweep(app_engine, platform_engine, queues, run_timeout_s=3600, interval_s=30)
            assert not present()
        finally:
            await leader.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": MAINTENANCE_LOCK_KEY})
            await leader.rollback()
    # a failed read clears values that were fresh a moment ago
    await maintenance.publish_queue_depth(platform_engine, queues)
    assert present()

    async def broken(_conn):
        raise ConnectionError("db down")

    monkeypatch.setattr(maintenance, "read_queue_depth", broken)
    await maintenance.publish_queue_depth(platform_engine, queues)
    assert not present()
    metrics.clear_queue_depth()
