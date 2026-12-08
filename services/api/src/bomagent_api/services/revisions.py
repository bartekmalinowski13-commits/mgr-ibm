"""Design revisions (ADR-0021): versions of a project's design files.

A project has at most one draft revision, which takes uploads. The first run on a revision
freezes it; a frozen revision never changes again, so every run can be traced to exactly the
files it read. A new revision starts as a copy of the latest one (same stored objects and parse
results), so a design change means replacing the files that changed.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from bomagent_api import idempotency
from bomagent_api.pagination import clamp, encode_cursor, page_filter
from bomagent_api.repositories import projects as projects_repo
from bomagent_api.repositories import revisions as repo
from bomagent_api.repositories.tables import revisions as revisions_table
from bomagent_api.schemas import FileInfo, Page, Revision, RevisionCreate, RevisionUpdate
from bomagent_common.audit import AuditEvent, emit_audit
from bomagent_common.db import tenant_transaction
from bomagent_common.problems import ProblemError
from bomagent_common.telemetry import get_tracer
from bomagent_common.tenancy import TenantContext

tracer = get_tracer(__name__)


def not_found() -> ProblemError:
    return ProblemError(404, "Not Found", "revision not found", slug="not-found")


def frozen(label: str) -> ProblemError:
    return ProblemError(
        409,
        "Conflict",
        f"version {label} was used by a run and is frozen; create a new version to change files",
        slug="revision-frozen",
    )


async def _lock_project(conn: AsyncConnection, project_id: uuid.UUID) -> Any:
    row = await projects_repo.lock(conn, project_id)
    if row is None:  # other tenants' projects are invisible (RLS) -> 404, never 403
        raise ProblemError(404, "Not Found", "project not found", slug="not-found")
    return row


def _refuse_sample(project: Any) -> None:
    if project.sample_key is not None:
        raise ProblemError(
            409,
            "Conflict",
            "sample projects are read-only; create your own project to change files",
            slug="sample-read-only",
        )


async def get_revision(
    conn: AsyncConnection, project_id: uuid.UUID, revision_id: uuid.UUID
) -> dict[str, Any]:
    row = await repo.get(conn, project_id, revision_id)
    if row is None:
        raise not_found()
    return row


async def create_first(
    conn: AsyncConnection, ctx: TenantContext, project_id: uuid.UUID
) -> uuid.UUID:
    """The draft ``v1`` of a new project (same transaction as the project)."""
    rid = uuid.uuid4()
    await repo.insert_revision(
        conn,
        revision_id=rid,
        project_id=project_id,
        seq=1,
        label="v1",
        note="",
        created_by=ctx.actor_id,
    )
    return rid


async def _create_next(
    conn: AsyncConnection,
    ctx: TenantContext,
    project_id: uuid.UUID,
    *,
    label: str | None,
    note: str,
) -> uuid.UUID:
    """A new draft copying the latest revision. The caller holds the project row lock."""
    if await repo.draft(conn, project_id) is not None:
        raise ProblemError(
            409,
            "Conflict",
            "this project already has a draft version; upload into it or start a run on it",
            slug="draft-exists",
        )
    latest = await repo.latest(conn, project_id)
    seq = (latest["seq"] if latest else 0) + 1
    if label is None:
        # the default "v<seq>", or the next free number when a renamed version took it
        n = seq
        while await repo.label_taken(conn, project_id, f"v{n}", other_than=None):
            n += 1
        label = f"v{n}"
    chosen = label
    if await repo.label_taken(conn, project_id, chosen, other_than=None):
        raise ProblemError(409, "Conflict", f"label {chosen} is taken", slug="label-taken")
    rid = uuid.uuid4()
    await repo.insert_revision(
        conn,
        revision_id=rid,
        project_id=project_id,
        seq=seq,
        label=chosen,
        note=note,
        created_by=ctx.actor_id,
    )
    copied = await repo.copy_files(conn, latest["id"], rid) if latest else 0
    await emit_audit(
        conn,
        AuditEvent(
            action="revision.created",
            object_type="revision",
            object_id=str(rid),
            after={
                "project_id": str(project_id),
                "label": chosen,
                "seq": seq,
                "copied_from": str(latest["id"]) if latest else None,
                "files": copied,
            },
        ),
    )
    return rid


async def draft_for_upload(
    conn: AsyncConnection, ctx: TenantContext, project_id: uuid.UUID
) -> uuid.UUID:
    """The draft that project-level uploads go into, created (as a copy of the latest
    revision) when every revision is frozen."""
    project = await _lock_project(conn, project_id)
    _refuse_sample(project)
    current = await repo.draft(conn, project_id)
    if current is not None:
        return uuid.UUID(str(current["id"]))
    return await _create_next(conn, ctx, project_id, label=None, note="")


async def lock_writable(
    conn: AsyncConnection, project_id: uuid.UUID, revision_id: uuid.UUID
) -> Any:
    """Lock a revision for an upload or delete: 404 when not the project's, 409 when frozen."""
    row = await repo.lock(conn, project_id, revision_id)
    if row is None:
        raise not_found()
    if row.status == "frozen":
        raise frozen(row.label)
    return row


async def pin_for_run(
    conn: AsyncConnection,
    project_id: uuid.UUID,
    revision_id: uuid.UUID | None,
    *,
    run_id: uuid.UUID,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The revision a new run reads and its file manifest; a draft is frozen here.

    Without ``revision_id`` the project's latest ready revision is used. The revision row is
    locked, so an upload into the draft cannot slip in between the check and the freeze."""
    with tracer.start_as_current_span("revisions.pin_for_run"):
        if revision_id is None:
            chosen = await repo.latest_ready(conn, project_id)
            if chosen is None:
                raise ProblemError(
                    409,
                    "Conflict",
                    "upload design files and wait until they are checked before starting a run",
                    slug="no-files",
                )
            revision_id = uuid.UUID(str(chosen["id"]))
        if await repo.lock(conn, project_id, revision_id) is None:
            raise not_found()
        revision = await get_revision(conn, project_id, revision_id)
        if not revision["ready"]:
            raise ProblemError(
                409,
                "Conflict",
                f"version {revision['label']} has files that are not checked yet",
                slug="revision-not-ready",
            )
        if revision["status"] == "draft":
            await repo.freeze(conn, revision_id)
            await emit_audit(
                conn,
                AuditEvent(
                    action="revision.frozen",
                    object_type="revision",
                    object_id=str(revision_id),
                    after={"label": revision["label"], "run_id": str(run_id)},
                ),
            )
        return revision, await repo.manifest(conn, revision_id)


# ----------------------------------------------------------------------------- use cases
async def list_revisions(
    engine: AsyncEngine, project_id: uuid.UUID, *, cursor: str | None, limit: int
) -> Page[Revision]:
    after = page_filter(cursor, revisions_table.c.created_at, revisions_table.c.id)
    async with tenant_transaction(engine) as conn:
        if await projects_repo.get(conn, project_id) is None:
            raise ProblemError(404, "Not Found", "project not found", slug="not-found")
        rows = await repo.list_page(conn, project_id, after=after, limit=clamp(limit) + 1)
    more = len(rows) > clamp(limit)
    rows = rows[: clamp(limit)]
    nxt = encode_cursor(rows[-1]["created_at"], rows[-1]["id"]) if more else None
    return Page[Revision](items=[Revision(**r) for r in rows], next_cursor=nxt)


async def read_revision(
    engine: AsyncEngine, project_id: uuid.UUID, revision_id: uuid.UUID
) -> Revision:
    async with tenant_transaction(engine) as conn:
        return Revision(**await get_revision(conn, project_id, revision_id))


async def list_revision_files(
    engine: AsyncEngine, project_id: uuid.UUID, revision_id: uuid.UUID
) -> list[FileInfo]:
    async with tenant_transaction(engine) as conn:
        await get_revision(conn, project_id, revision_id)
        return [FileInfo(**r) for r in await projects_repo.list_files(conn, revision_id)]


async def create_revision(
    engine: AsyncEngine,
    ctx: TenantContext,
    project_id: uuid.UUID,
    body: RevisionCreate,
    *,
    idempotency_key: str | None,
    route: str,
) -> Revision:
    payload = body.model_dump() | {"project_id": str(project_id)}
    async with tenant_transaction(engine) as conn:
        stored = await idempotency.replay(conn, idempotency_key, payload, route=route)
        if stored is not None:
            return Revision(**stored)
        _refuse_sample(await _lock_project(conn, project_id))
        rid = await _create_next(conn, ctx, project_id, label=body.label, note=body.note)
        revision = Revision(**await get_revision(conn, project_id, rid))
        await idempotency.store(
            conn, idempotency_key, payload, 201, revision.model_dump(mode="json"), route=route
        )
    return revision


async def update_revision(
    engine: AsyncEngine, project_id: uuid.UUID, revision_id: uuid.UUID, body: RevisionUpdate
) -> Revision:
    """Label and note may change even on a frozen revision; its files never do."""
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise ProblemError(422, "Unprocessable Entity", "nothing to change", slug="empty-patch")
    async with tenant_transaction(engine) as conn:
        _refuse_sample(await _lock_project(conn, project_id))
        before = await get_revision(conn, project_id, revision_id)
        label = changes.get("label")
        if label is not None and await repo.label_taken(
            conn, project_id, label, other_than=revision_id
        ):
            raise ProblemError(409, "Conflict", f"label {label} is taken", slug="label-taken")
        await repo.update_revision(conn, revision_id, label=label, note=changes.get("note"))
        await emit_audit(
            conn,
            AuditEvent(
                action="revision.renamed",
                object_type="revision",
                object_id=str(revision_id),
                before={k: before[k] for k in changes},
                after=changes,
            ),
        )
        return Revision(**await get_revision(conn, project_id, revision_id))
