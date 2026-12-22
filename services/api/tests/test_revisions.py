"""Design revisions (ADR-0021): versions of a project's design files and runs pinned to them.

Local mock IdP, in-memory object store and queues, real PostgreSQL and the real ingest worker.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text

from bomagent_api.app import Settings, create_app
from bomagent_api.maintenance import fail_stale_ingest
from bomagent_common.db import tenant_transaction
from bomagent_common.messaging import InMemoryQueue, process_one
from bomagent_common.storage import InMemoryObjectStore
from bomagent_ingest.handler import IngestWorker
from bomagent_testing.data import KICAD_FIXTURES
from bomagent_testing.kb import make_kb

pytestmark = pytest.mark.integration

ECG = sorted((KICAD_FIXTURES / "ecg-frontend").glob("*.kicad_*"))


class Env:
    def __init__(self, app_engine, platform_engine) -> None:
        self.store = InMemoryObjectStore(enforce_tenant=False)
        self.queues = {"ingest": InMemoryQueue(), "runs": InMemoryQueue()}
        self.engine = app_engine
        self.app = create_app(
            Settings(environment="test", auth_mode="local", seed_samples=False),
            engine=app_engine,
            platform_engine=platform_engine,
            store=self.store,
            queues=self.queues,
            kb=make_kb(),
        )
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://api"
        )

    async def org(self, name: str) -> dict[str, str]:
        s = uuid.uuid4().hex[:6]
        token = await self.client.post(
            "/v1/dev/token", json={"sub": f"{name}-{s}", "email": f"{name}-{s}@x.eu"}
        )
        auth = {"Authorization": f"Bearer {token.json()['access_token']}"}
        resp = await self.client.post(
            "/v1/organizations", headers=auth, json={"name": f"{name}-{s}", "slug": f"{name}-{s}"}
        )
        assert resp.status_code == 201, resp.text
        return auth | {"X-Org-Id": resp.json()["id"]}

    async def project(self, h: dict[str, str], files: list[Path] = ECG) -> str:
        pid = (await self.client.post("/v1/projects", headers=h, json={"name": "Holter"})).json()[
            "id"
        ]
        for path in files:
            await self.upload(h, f"/v1/projects/{pid}/files", path.name, path.read_bytes())
        await self.ingest()
        return pid

    async def upload(self, h: dict[str, str], url: str, name: str, data: bytes) -> httpx.Response:
        return await self.client.post(url, headers=h, files={"file": (name, data)})

    async def ingest(self) -> None:
        worker = IngestWorker(self.engine, self.store)
        queue = self.queues["ingest"]
        while items := await queue.receive(max_messages=50):
            for item in items:
                assert await process_one(queue, item, worker.handle)

    async def revisions(self, h: dict[str, str], pid: str) -> list[dict]:
        resp = await self.client.get(f"/v1/projects/{pid}/revisions", headers=h)
        assert resp.status_code == 200, resp.text
        return resp.json()["items"]

    async def run(self, h: dict[str, str], pid: str, **body: object) -> httpx.Response:
        """Starts a run and cancels it at once: the plan's concurrent-run limit stays free."""
        resp = await self.client.post(
            "/v1/runs", headers=h, json={"project_id": pid, "variant": "B"} | body
        )
        if resp.status_code == 202:
            cancel = await self.client.post(f"/v1/runs/{resp.json()['id']}/cancel", headers=h)
            assert cancel.status_code == 200, cancel.text
        return resp

    async def audit(self, h: dict[str, str]) -> list[str]:
        resp = await self.client.get("/v1/audit-events?limit=100", headers=h)
        return [e["action"] for e in resp.json()["items"]]


@pytest.fixture
async def env(app_engine, platform_engine):
    return Env(app_engine, platform_engine)


async def test_a_new_project_holds_a_draft_v1_that_its_first_run_freezes(env):
    h = await env.org("acme")
    pid = await env.project(h)
    (v1,) = await env.revisions(h, pid)
    assert (v1["seq"], v1["label"], v1["status"], v1["files"], v1["ready"]) == (
        1,
        "v1",
        "draft",
        len(ECG),
        True,
    )
    files = await env.client.get(f"/v1/projects/{pid}/revisions/{v1['id']}/files", headers=h)
    assert {f["revision_id"] for f in files.json()} == {v1["id"]}

    run = await env.run(h, pid)
    assert run.status_code == 202, run.text
    assert (run.json()["revision_id"], run.json()["revision_label"]) == (v1["id"], "v1")
    manifest = run.json()["input_files"]
    assert sorted(f["name"] for f in manifest) == sorted(p.name for p in ECG)
    assert all(len(f["sha256"]) == 64 and f["size_bytes"] > 0 for f in manifest)
    assert "object_key" not in manifest[0]  # storage layout stays internal

    (frozen,) = await env.revisions(h, pid)
    assert frozen["status"] == "frozen"
    assert frozen["frozen_at"]
    assert "revision.frozen" in await env.audit(h)


async def test_a_frozen_revision_refuses_changes_and_names_the_way_out(env):
    h = await env.org("acme")
    pid = await env.project(h)
    assert (await env.run(h, pid)).status_code == 202
    (v1,) = await env.revisions(h, pid)
    base = f"/v1/projects/{pid}/revisions/{v1['id']}/files"
    upload = await env.upload(h, base, ECG[0].name, b"changed")
    assert upload.status_code == 409
    assert upload.json()["type"].endswith("/revision-frozen")
    fid = (await env.client.get(base, headers=h)).json()[0]["id"]
    deleted = await env.client.delete(f"{base}/{fid}", headers=h)
    assert deleted.status_code == 409
    assert deleted.json()["type"].endswith("/revision-frozen")


async def test_a_new_revision_copies_the_previous_one_and_changes_only_what_is_replaced(env):
    h = await env.org("acme")
    pid = await env.project(h)
    run_v1 = (await env.run(h, pid)).json()
    v1 = (await env.revisions(h, pid))[0]

    created = await env.client.post(
        f"/v1/projects/{pid}/revisions",
        headers=h | {"Idempotency-Key": f"rev-{pid}"},
        json={"note": "new amplifier"},
    )
    assert created.status_code == 201, created.text
    v2 = created.json()
    assert (v2["seq"], v2["label"], v2["status"], v2["note"]) == (2, "v2", "draft", "new amplifier")
    # copied, already parsed: a run could start on it straight away
    assert (v2["files"], v2["ready"]) == (len(ECG), True)
    again = await env.client.post(
        f"/v1/projects/{pid}/revisions",
        headers=h | {"Idempotency-Key": f"rev-{pid}"},
        json={"note": "new amplifier"},
    )
    assert again.json()["id"] == v2["id"]
    second = await env.client.post(f"/v1/projects/{pid}/revisions", headers=h, json={})
    assert second.status_code == 409
    assert second.json()["type"].endswith("/draft-exists")

    # replace one sheet in v2: v1 and its stored object stay as they were
    sheet = ECG[0]
    url = f"/v1/projects/{pid}/revisions/{v2['id']}/files"
    v1_files = {
        f["name"]: f
        for f in (
            await env.client.get(f"/v1/projects/{pid}/revisions/{v1['id']}/files", headers=h)
        ).json()
    }
    replaced = await env.upload(h, url, sheet.name, sheet.read_bytes() + b"\n")
    assert replaced.status_code == 201, replaced.text
    assert replaced.json()["sha256"] != v1_files[sheet.name]["sha256"]
    after_v1 = {
        f["name"]: f
        for f in (
            await env.client.get(f"/v1/projects/{pid}/revisions/{v1['id']}/files", headers=h)
        ).json()
    }
    assert after_v1 == v1_files
    async with tenant_transaction(env.engine, uuid.UUID(h["X-Org-Id"])) as conn:
        keys = (
            await conn.execute(
                text("SELECT object_key FROM projects.files WHERE revision_id = :r"),
                {"r": v1["id"]},
            )
        ).scalars()
        for key in keys:
            assert await env.store.get(key)

    # until the replaced sheet is parsed, the latest ready revision is still v1
    pending = await env.run(h, pid)
    assert pending.json()["revision_label"] == "v1"
    await env.ingest()
    on_v2 = await env.run(h, pid)
    assert on_v2.status_code == 202, on_v2.text
    assert on_v2.json()["revision_label"] == "v2"

    # a rerun reads the revision of the original run, not the newest one
    rerun = await env.client.post(f"/v1/runs/{run_v1['id']}/rerun", headers=h)
    assert rerun.status_code == 202, rerun.text
    assert rerun.json()["revision_id"] == v1["id"]


async def test_both_variants_of_a_pair_read_the_same_revision(env):
    h = await env.org("acme")
    pid = await env.project(h)
    a = (await env.run(h, pid, variant="A")).json()
    # meanwhile someone starts v2 and changes a sheet
    v2 = (await env.client.post(f"/v1/projects/{pid}/revisions", headers=h, json={})).json()
    await env.upload(
        h,
        f"/v1/projects/{pid}/revisions/{v2['id']}/files",
        ECG[0].name,
        ECG[0].read_bytes() + b"\n",
    )
    await env.ingest()
    b = await env.run(h, pid, variant="B", revision_id=a["revision_id"])
    assert b.status_code == 202, b.text
    assert b.json()["revision_id"] == a["revision_id"]
    assert b.json()["input_files"] == a["input_files"]


async def test_runs_refuse_revisions_that_are_not_ready_or_not_theirs(env):
    h = await env.org("acme")
    pid = await env.project(h)
    other = await env.project(h)
    other_v1 = (await env.revisions(h, other))[0]
    wrong = await env.run(h, pid, revision_id=other_v1["id"])
    assert wrong.status_code == 404
    assert (await env.run(h, pid)).status_code == 202  # freezes v1
    v2 = (await env.client.post(f"/v1/projects/{pid}/revisions", headers=h, json={})).json()
    await env.upload(h, f"/v1/projects/{pid}/revisions/{v2['id']}/files", "extra.kicad_sch", b"x")
    not_ready = await env.run(h, pid, revision_id=v2["id"])
    assert not_ready.status_code == 409
    assert not_ready.json()["type"].endswith("/revision-not-ready")


async def test_uploading_into_a_project_after_a_run_starts_the_next_version(env):
    """The project-level upload (kept for one release) goes into the draft, creating it."""
    h = await env.org("acme")
    pid = await env.project(h)
    assert (await env.run(h, pid)).status_code == 202
    resp = await env.upload(
        h, f"/v1/projects/{pid}/files", ECG[0].name, ECG[0].read_bytes() + b"\n"
    )
    assert resp.status_code == 201, resp.text
    v1, v2 = sorted(await env.revisions(h, pid), key=lambda r: r["seq"])
    assert (v1["status"], v2["status"], v2["label"]) == ("frozen", "draft", "v2")
    assert resp.json()["revision_id"] == v2["id"]
    # the project-level list shows the latest revision
    listed = (await env.client.get(f"/v1/projects/{pid}/files", headers=h)).json()
    assert {f["revision_id"] for f in listed} == {v2["id"]}


async def test_a_stored_object_is_deleted_only_when_no_revision_uses_it(env):
    h = await env.org("acme")
    pid = await env.project(h)
    assert (await env.run(h, pid)).status_code == 202
    v2 = (await env.client.post(f"/v1/projects/{pid}/revisions", headers=h, json={})).json()
    url = f"/v1/projects/{pid}/revisions/{v2['id']}/files"
    shared = (await env.client.get(url, headers=h)).json()[0]
    async with tenant_transaction(env.engine, uuid.UUID(h["X-Org-Id"])) as conn:
        key = (
            await conn.execute(
                text("SELECT object_key FROM projects.files WHERE id = :f"), {"f": shared["id"]}
            )
        ).scalar_one()
    assert (await env.client.delete(f"{url}/{shared['id']}", headers=h)).status_code == 204
    assert await env.store.get(key)  # v1 still holds it

    own = (await env.upload(h, url, "notes.kicad_sch", b"only in v2")).json()
    async with tenant_transaction(env.engine, uuid.UUID(h["X-Org-Id"])) as conn:
        own_key = (
            await conn.execute(
                text("SELECT object_key FROM projects.files WHERE id = :f"), {"f": own["id"]}
            )
        ).scalar_one()
    assert (await env.client.delete(f"{url}/{own['id']}", headers=h)).status_code == 204
    with pytest.raises(FileNotFoundError):
        await env.store.get(own_key)


async def test_revisions_can_be_renamed_but_labels_stay_unique(env):
    h = await env.org("acme")
    pid = await env.project(h)
    assert (await env.run(h, pid)).status_code == 202
    v1 = (await env.revisions(h, pid))[0]
    renamed = await env.client.patch(
        f"/v1/projects/{pid}/revisions/{v1['id']}", headers=h, json={"label": "rev C"}
    )
    assert renamed.status_code == 200, renamed.text
    assert (renamed.json()["label"], renamed.json()["status"]) == ("rev C", "frozen")
    v2 = (await env.client.post(f"/v1/projects/{pid}/revisions", headers=h, json={})).json()
    clash = await env.client.patch(
        f"/v1/projects/{pid}/revisions/{v2['id']}", headers=h, json={"label": "rev C"}
    )
    assert clash.status_code == 409
    assert clash.json()["type"].endswith("/label-taken")
    assert "revision.renamed" in await env.audit(h)
    assert "revision.created" in await env.audit(h)


async def test_revisions_are_invisible_to_other_organisations(env):
    alice = await env.org("alice")
    bob = await env.org("bob")
    pid = await env.project(alice)
    v1 = (await env.revisions(alice, pid))[0]
    for url in (
        f"/v1/projects/{pid}/revisions",
        f"/v1/projects/{pid}/revisions/{v1['id']}",
        f"/v1/projects/{pid}/revisions/{v1['id']}/files",
    ):
        assert (await env.client.get(url, headers=bob)).status_code == 404
    assert (
        await env.client.post(f"/v1/projects/{pid}/revisions", headers=bob, json={})
    ).status_code == 404
    bob_pid = await env.project(bob)
    stolen = await env.run(bob, bob_pid, revision_id=v1["id"])
    assert stolen.status_code == 404


async def test_a_late_ingest_failure_never_unreadies_a_frozen_revision(env):
    """A redelivered or late ingest message for a frozen revision must not overwrite the verdict
    the run relied on (the revision would never be runnable again)."""
    from bomagent_common.messaging import Message
    from bomagent_common.tenancy import TenantContext, tenant_scope
    from bomagent_ingest.handler import IngestWorker
    from bomagent_ingest.scanner import ScanRejectedError

    class Broken:
        async def scan(self, name: str, data: bytes):
            raise ScanRejectedError("scanner down")

    h = await env.org("acme")
    pid = await env.project(h)
    run = await env.run(h, pid)
    assert run.status_code == 202
    v1 = run.json()["revision_id"]
    ctx = TenantContext(tenant_id=uuid.UUID(h["X-Org-Id"]), actor_id="u")
    with tenant_scope(ctx):
        late = Message.create("file.uploaded", ctx, {"project_id": pid, "revision_id": v1})
        await IngestWorker(env.engine, env.store, scanner=Broken()).handle(late)
    (frozen,) = await env.revisions(h, pid)
    assert (frozen["status"], frozen["ready"]) == ("frozen", True)
    assert (await env.run(h, pid, revision_id=v1)).status_code == 202


async def test_a_renamed_label_never_blocks_the_next_version(env):
    h = await env.org("acme")
    pid = await env.project(h)
    (v1,) = await env.revisions(h, pid)
    url = f"/v1/projects/{pid}/revisions/{v1['id']}"
    assert (await env.client.patch(url, headers=h, json={"label": "v2"})).status_code == 200
    assert (await env.run(h, pid)).status_code == 202
    resp = await env.upload(h, f"/v1/projects/{pid}/files", "extra.kicad_sch", b"x")
    assert resp.status_code == 201, resp.text
    labels = sorted(r["label"] for r in await env.revisions(h, pid))
    assert labels == ["v2", "v3"]


BROKEN_SHEET = b"(kicad_sch (version 2023"


async def _files(env, h, pid: str) -> list[dict]:
    return (await env.client.get(f"/v1/projects/{pid}/files", headers=h)).json()


async def test_deleting_the_bad_file_re_checks_the_remaining_ones(env):
    """B1: one broken sheet fails the whole set; removing it must not leave the rest failed."""
    h = await env.org("acme")
    pid = await env.project(h)
    await env.upload(h, f"/v1/projects/{pid}/files", "second_root.kicad_sch", BROKEN_SHEET)
    await env.ingest()
    files = await _files(env, h, pid)
    assert {f["status"] for f in files} == {"failed"}
    bad = next(f for f in files if f["name"] == "second_root.kicad_sch")

    deleted = await env.client.delete(f"/v1/projects/{pid}/files/{bad['id']}", headers=h)
    assert deleted.status_code == 204, deleted.text
    pending = await _files(env, h, pid)
    assert {(f["status"], f["detected_format"], str(f["summary"])) for f in pending} == {
        ("uploaded", None, "{}")
    }
    await env.ingest()
    assert {f["status"] for f in await _files(env, h, pid)} == {"parsed"}
    assert (await env.run(h, pid)).status_code == 202


async def test_a_re_checked_file_is_not_timed_out_by_its_old_upload_time(env):
    h = await env.org("acme")
    pid = await env.project(h)
    async with tenant_transaction(env.engine, uuid.UUID(h["X-Org-Id"])) as conn:
        await conn.execute(
            text("UPDATE projects.files SET created_at = now() - interval '30 days'")
        )
    first, *rest = await _files(env, h, pid)
    assert (
        await env.client.delete(f"/v1/projects/{pid}/files/{first['id']}", headers=h)
    ).status_code == 204
    assert await fail_stale_ingest(env.engine, uuid.UUID(h["X-Org-Id"])) == 0
    # the upload time stays what it was
    assert all(f["created_at"] == rest[0]["created_at"] for f in await _files(env, h, pid))
    # the wait for the re-check is bounded too
    assert await fail_stale_ingest(env.engine, uuid.UUID(h["X-Org-Id"]), 0) == len(rest)


async def test_deleting_the_last_file_queues_nothing(env):
    h = await env.org("acme")
    pid = await env.project(h, [ECG[0]])
    fid = (await _files(env, h, pid))[0]["id"]
    assert (
        await env.client.delete(f"/v1/projects/{pid}/files/{fid}", headers=h)
    ).status_code == 204
    assert len(env.queues["ingest"]) == 0


async def test_a_failing_cleanup_of_the_replaced_object_does_not_fail_the_upload(env, monkeypatch):
    """B7-M3: the upload is committed; the old object is only best-effort clean-up."""
    h = await env.org("acme")
    pid = await env.project(h, [ECG[0]])

    async def broken(key: str) -> None:
        raise ConnectionError("storage unavailable")

    monkeypatch.setattr(env.store, "delete", broken)
    replaced = await env.upload(
        h, f"/v1/projects/{pid}/files", ECG[0].name, ECG[0].read_bytes() + b"\n"
    )
    assert replaced.status_code == 201, replaced.text
    assert len(env.queues["ingest"]) == 1  # and its parse was still queued
