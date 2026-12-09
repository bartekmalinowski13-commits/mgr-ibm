"""Queue depth for ``/metrics`` and ``bomagent ops`` (T-33), read with the platform role."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from bomagent_common.db import platform_transaction
from bomagent_common.messaging import Message, PostgresQueue
from bomagent_common.queue_stats import QUEUE_DEPTH_SQL, QueueDepth, read_queue_depth

pytestmark = pytest.mark.integration


def test_ready_is_what_is_not_dead_lettered():
    assert QueueDepth("runs", messages=5, dead=2, oldest_age_s=9).ready == 3
    assert "app.queue_messages" in QUEUE_DEPTH_SQL


async def test_read_queue_depth_counts_ready_and_dead(app_engine, platform_engine, make_tenant):
    tenant = await make_tenant()
    queue = PostgresQueue(
        f"qs-{uuid.uuid4().hex[:8]}", producer_engine=app_engine, consumer_engine=platform_engine
    )
    for _ in range(3):
        await queue.send(Message.create("x.y", tenant))
    async with platform_transaction(platform_engine) as conn:
        await conn.execute(
            text(
                "UPDATE app.queue_messages SET dead_at = now() WHERE id = ("
                " SELECT id FROM app.queue_messages WHERE queue = :q LIMIT 1)"
            ),
            {"q": queue.name},
        )
    async with platform_transaction(platform_engine) as conn:
        depths = {d.queue: d for d in await read_queue_depth(conn)}
    assert depths[queue.name].ready == 2
    assert depths[queue.name].dead == 1
    assert depths[queue.name].oldest_age_s is not None
