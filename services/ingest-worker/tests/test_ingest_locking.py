"""B6: the ingest write-back takes locks in the same order as uploads and deletes
(revision before files), so the two cannot deadlock."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text

from bomagent_common.db import tenant_transaction
from bomagent_ingest.handler import _write_back

pytestmark = pytest.mark.integration
SHA = "a" * 64


async def test_write_back_waits_for_the_revision_without_holding_file_locks(
    app_engine, make_tenant
):
    tenant = await make_tenant()
    pid, rid, fid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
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
                "INSERT INTO projects.revisions (id, tenant_id, project_id, seq, label,"
                " created_by) VALUES (:r, :t, :p, 1, 'v1', 'u')"
            ),
            {"r": rid, "t": tenant.tenant_id, "p": pid},
        )
        await conn.execute(
            text(
                "INSERT INTO projects.files (id, tenant_id, project_id, revision_id, name,"
                " object_key, sha256, size_bytes, created_by)"
                " VALUES (:f, :t, :p, :r, 'a.csv', 'k', :h, 1, 'u')"
            ),
            {"f": fid, "t": tenant.tenant_id, "p": pid, "r": rid, "h": SHA},
        )

    async def write_back() -> int:
        async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
            return await _write_back(conn, rid, {fid: ("k", SHA)}, "parsed", "csv-bom", {})

    # what an upload or delete does: the revision first, then the file
    async with tenant_transaction(app_engine, tenant.tenant_id) as conn:
        await conn.execute(
            text("SELECT 1 FROM projects.revisions WHERE id = :r FOR UPDATE"), {"r": rid}
        )
        task = asyncio.create_task(write_back())
        await asyncio.sleep(0.5)  # the write-back is now blocked on a lock
        assert not task.done()
        # NOWAIT: with the old order the file is already locked and this would deadlock
        await conn.execute(
            text("SELECT 1 FROM projects.files WHERE id = :f FOR UPDATE NOWAIT"), {"f": fid}
        )
    assert await task == 1
