"""Depth of the PostgreSQL queues (``app.queue_messages``): ``bomagent ops`` and ``/metrics``.

Read with the platform role (the only one that sees every tenant's rows); the numbers are
platform-wide counts, never per tenant.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

QUEUE_DEPTH_SQL = (
    "SELECT queue, count(*) AS messages,"
    " count(*) FILTER (WHERE dead_at IS NOT NULL) AS dead,"
    " floor(extract(epoch FROM now() - min(enqueued_at)))::bigint AS oldest_age_s"
    " FROM app.queue_messages GROUP BY queue ORDER BY queue"
)


@dataclass(frozen=True)
class QueueDepth:
    queue: str
    messages: int  #: every row, dead-lettered ones included
    dead: int
    oldest_age_s: int | None

    @property
    def ready(self) -> int:
        """Waiting or in flight (not dead-lettered)."""
        return self.messages - self.dead


async def read_queue_depth(conn: AsyncConnection) -> list[QueueDepth]:
    rows = (await conn.execute(text(QUEUE_DEPTH_SQL))).all()
    return [QueueDepth(r.queue, int(r.messages), int(r.dead), r.oldest_age_s) for r in rows]
