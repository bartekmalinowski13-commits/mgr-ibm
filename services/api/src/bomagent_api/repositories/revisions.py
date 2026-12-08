"""SQL of design revisions (``projects.revisions``, ADR-0021) and their files."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ColumnElement, and_, func, insert, literal, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from bomagent_api.repositories.tables import files, revisions

_FILES = (
    select(func.count())
    .where(files.c.revision_id == revisions.c.id)
    .correlate(revisions)
    .scalar_subquery()
)
_PENDING = (
    select(func.count())
    .where(files.c.revision_id == revisions.c.id, files.c.status != "parsed")
    .correlate(revisions)
    .scalar_subquery()
)
_COLS = (
    revisions.c.id,
    revisions.c.project_id,
    revisions.c.seq,
    revisions.c.label,
    revisions.c.note,
    revisions.c.status,
    revisions.c.created_by,
    revisions.c.created_at,
    revisions.c.frozen_at,
    _FILES.label("files"),
    and_(_FILES > 0, _PENDING == 0).label("ready"),
)


async def list_page(
    conn: AsyncConnection,
    project_id: uuid.UUID,
    *,
    after: ColumnElement[bool] | None,
    limit: int,
) -> list[dict[str, Any]]:
    """Newest first; ``after`` is the keyset predicate from ``pagination.page_filter``."""
    stmt = select(*_COLS).where(revisions.c.project_id == project_id)
    if after is not None:
        stmt = stmt.where(after)
    stmt = stmt.order_by(revisions.c.created_at.desc(), revisions.c.id.desc()).limit(limit)
    return [dict(r._mapping) for r in await conn.execute(stmt)]


async def get(
    conn: AsyncConnection, project_id: uuid.UUID, revision_id: uuid.UUID
) -> dict[str, Any] | None:
    row = (
        await conn.execute(
            select(*_COLS).where(
                revisions.c.project_id == project_id, revisions.c.id == revision_id
            )
        )
    ).first()
    return dict(row._mapping) if row is not None else None


async def lock(conn: AsyncConnection, project_id: uuid.UUID, revision_id: uuid.UUID) -> Any | None:
    """Row lock (``FOR UPDATE``) of one revision of the project: serialises its uploads,
    deletes and the run that freezes it."""
    return (
        await conn.execute(
            select(revisions.c.id, revisions.c.seq, revisions.c.label, revisions.c.status)
            .where(revisions.c.project_id == project_id, revisions.c.id == revision_id)
            .with_for_update()
        )
    ).first()


async def latest(conn: AsyncConnection, project_id: uuid.UUID) -> dict[str, Any] | None:
    row = (
        await conn.execute(
            select(*_COLS)
            .where(revisions.c.project_id == project_id)
            .order_by(revisions.c.seq.desc())
            .limit(1)
        )
    ).first()
    return dict(row._mapping) if row is not None else None


async def latest_ready(conn: AsyncConnection, project_id: uuid.UUID) -> dict[str, Any] | None:
    """The newest revision a run can start on (files present, all parsed)."""
    row = (
        await conn.execute(
            select(*_COLS)
            .where(revisions.c.project_id == project_id, _FILES > 0, _PENDING == 0)
            .order_by(revisions.c.seq.desc())
            .limit(1)
        )
    ).first()
    return dict(row._mapping) if row is not None else None


async def draft(conn: AsyncConnection, project_id: uuid.UUID) -> dict[str, Any] | None:
    row = (
        await conn.execute(
            select(*_COLS).where(
                revisions.c.project_id == project_id, revisions.c.status == "draft"
            )
        )
    ).first()
    return dict(row._mapping) if row is not None else None


async def label_taken(
    conn: AsyncConnection, project_id: uuid.UUID, label: str, *, other_than: uuid.UUID | None
) -> bool:
    stmt = select(1).where(revisions.c.project_id == project_id, revisions.c.label == label)
    if other_than is not None:
        stmt = stmt.where(revisions.c.id != other_than)
    return (await conn.execute(stmt.limit(1))).first() is not None


async def insert_revision(
    conn: AsyncConnection,
    *,
    revision_id: uuid.UUID,
    project_id: uuid.UUID,
    seq: int,
    label: str,
    note: str,
    created_by: str,
) -> None:
    await conn.execute(
        insert(revisions).values(
            id=revision_id,
            tenant_id=func.app.current_tenant_id(),
            project_id=project_id,
            seq=seq,
            label=label,
            note=note,
            created_by=created_by,
        )
    )


async def copy_files(conn: AsyncConnection, source: uuid.UUID, target: uuid.UUID) -> int:
    """Copy the file rows of ``source`` into ``target``: the same stored objects, hashes and
    parse results (nothing is uploaded or parsed again). Returns the number of files."""
    cols = (
        "tenant_id",
        "project_id",
        "name",
        "object_key",
        "sha256",
        "size_bytes",
        "status",
        "detected_format",
        "summary",
        "created_by",
        "created_at",
    )
    source_rows = select(
        func.gen_random_uuid(),
        literal(target, files.c.revision_id.type),
        *(files.c[c] for c in cols),
    ).where(files.c.revision_id == source)
    result = await conn.execute(
        insert(files).from_select(["id", "revision_id", *cols], source_rows)
    )
    return int(result.rowcount or 0)


async def freeze(conn: AsyncConnection, revision_id: uuid.UUID) -> None:
    await conn.execute(
        update(revisions)
        .where(revisions.c.id == revision_id, revisions.c.status == "draft")
        .values(status="frozen", frozen_at=func.now())
    )


async def update_revision(
    conn: AsyncConnection, revision_id: uuid.UUID, *, label: str | None, note: str | None
) -> None:
    """Only the fields that are not None change."""
    await conn.execute(
        update(revisions)
        .where(revisions.c.id == revision_id)
        .values(
            label=func.coalesce(label, revisions.c.label),
            note=func.coalesce(note, revisions.c.note),
        )
    )


async def manifest(conn: AsyncConnection, revision_id: uuid.UUID) -> list[dict[str, Any]]:
    """The files a run on this revision reads, in name order."""
    rows = await conn.execute(
        select(files.c.name, files.c.sha256, files.c.size_bytes, files.c.object_key)
        .where(files.c.revision_id == revision_id)
        .order_by(files.c.name)
    )
    return [dict(r._mapping) for r in rows]


async def object_in_use(
    conn: AsyncConnection, object_key: str, *, other_than: uuid.UUID | None = None
) -> bool:
    """Whether any file row of the organisation (any revision; not ``other_than``) refers to
    the stored object."""
    stmt = select(1).where(files.c.object_key == object_key)
    if other_than is not None:
        stmt = stmt.where(files.c.id != other_than)
    row = (await conn.execute(stmt.limit(1))).first()
    return row is not None


async def shared_elsewhere(conn: AsyncConnection, file_row: Any) -> bool:
    """Whether a file row's stored object is also used by another file row (another
    revision)."""
    stored = file_row.object_key
    return await object_in_use(conn, stored, other_than=file_row.id)
