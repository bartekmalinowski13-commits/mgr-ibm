"""Migration 0017 (design revisions, ADR-0021) on a database that already holds data.

A scratch database is migrated to 0016, filled with projects, files and runs (as the
administrator, past RLS), migrated to head and checked: every project got ``v1`` holding its
files, frozen when it has runs or is a sample; old runs are marked ``pre_revisions``. The
database then enforces the rules the API relies on, and the downgrade keeps the files of each
project's latest revision.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from bomagent_migrations import downgrade, prepare_database, upgrade
from bomagent_testing.fixtures import DbUrls

pytestmark = pytest.mark.integration

SHA = "a" * 64


def _url(base: str, **parts: str) -> str:
    return make_url(base).set(**parts).render_as_string(hide_password=False)


@pytest.fixture
def scratch(db_urls: DbUrls) -> Iterator[tuple[str, str]]:
    """(admin URL, migrator URL) of a prepared, unmigrated database."""
    root = _url(db_urls.admin, database="postgres")
    db = f"test_revisions_{secrets.token_hex(4)}"
    eng = create_engine(root, isolation_level="AUTOCOMMIT")
    with eng.connect() as conn:
        conn.execute(text(f"CREATE DATABASE {db}"))
    eng.dispose()
    admin, migrator = _url(db_urls.admin, database=db), _url(db_urls.migrator, database=db)
    try:
        prepare_database(admin)
        yield admin, migrator
    finally:
        eng = create_engine(root, isolation_level="AUTOCOMMIT")
        with eng.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)"))
        eng.dispose()


def _seed(conn: Connection) -> dict[str, uuid.UUID]:
    tenant, used, idle, sample = (uuid.uuid4() for _ in range(4))
    conn.execute(
        text("INSERT INTO tenancy.tenants (id, slug, name) VALUES (:t, :s, 'Acme')"),
        {"t": tenant, "s": f"acme-{secrets.token_hex(3)}"},
    )
    for pid, key in ((used, None), (idle, None), (sample, "ecg-frontend")):
        conn.execute(
            text(
                "INSERT INTO projects.projects (id, tenant_id, name, created_by, sample_key)"
                " VALUES (:p, :t, :n, 'u', :k)"
            ),
            {"p": pid, "t": tenant, "n": f"p-{pid.hex[:6]}", "k": key},
        )
        for name in ("a.kicad_sch", "b.kicad_sch"):
            conn.execute(
                text(
                    "INSERT INTO projects.files (id, tenant_id, project_id, name, object_key,"
                    " sha256, size_bytes, status, created_by)"
                    " VALUES (:i, :t, :p, :n, :k, :h, 10, 'parsed', 'u')"
                ),
                {
                    "i": uuid.uuid4(),
                    "t": tenant,
                    "p": pid,
                    "n": name,
                    "k": f"k/{pid}/{name}",
                    "h": SHA,
                },
            )
    run = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO runs.runs (id, tenant_id, project_id, variant, runtime, model_id,"
            " created_by) VALUES (:r, :t, :p, 'B', 'langgraph_b', 'm', 'u')"
        ),
        {"r": run, "t": tenant, "p": used},
    )
    return {"tenant": tenant, "used": used, "idle": idle, "sample": sample, "run": run}


def _revision(conn: Connection, project: uuid.UUID) -> dict[str, object]:
    row = conn.execute(
        text(
            "SELECT id, seq, label, status, frozen_at IS NOT NULL AS has_frozen_at,"
            " (SELECT count(*) FROM projects.files f WHERE f.revision_id = r.id) AS files"
            " FROM projects.revisions r WHERE project_id = :p"
        ),
        {"p": project},
    ).one()
    return dict(row._mapping)


def test_existing_projects_get_v1_and_old_runs_stay_unpinned(scratch: tuple[str, str]) -> None:
    admin, migrator = scratch
    upgrade(migrator, "0016")
    eng = create_engine(admin)
    with eng.begin() as conn:
        ids = _seed(conn)
    upgrade(migrator)
    with eng.connect() as conn:
        used, idle, sample = (_revision(conn, ids[k]) for k in ("used", "idle", "sample"))
        run = conn.execute(
            text("SELECT revision_id, pre_revisions, input_files FROM runs.runs WHERE id = :r"),
            {"r": ids["run"]},
        ).one()
    eng.dispose()

    for rev in (used, idle, sample):
        assert (rev["seq"], rev["label"], rev["files"]) == (1, "v1", 2)
    assert (used["status"], used["has_frozen_at"]) == ("frozen", True)  # it has a run
    assert (idle["status"], idle["has_frozen_at"]) == ("draft", False)
    assert sample["status"] == "frozen"  # samples are read-only
    # the old run never recorded its input: no invented link to v1
    assert (run.revision_id, run.pre_revisions, run.input_files) == (None, True, [])


def test_the_database_enforces_revision_rules(scratch: tuple[str, str]) -> None:
    admin, migrator = scratch
    upgrade(migrator, "0016")
    eng = create_engine(admin)
    with eng.begin() as conn:
        ids = _seed(conn)
    upgrade(migrator)

    def refused(sql: str, **params: object) -> bool:
        try:
            with eng.begin() as conn:
                conn.execute(text(sql), params)
        except DBAPIError:
            return True
        return False

    with eng.connect() as conn:
        frozen = conn.execute(
            text("SELECT id FROM projects.revisions WHERE project_id = :p"), {"p": ids["used"]}
        ).scalar_one()
        draft = conn.execute(
            text("SELECT id FROM projects.revisions WHERE project_id = :p"), {"p": ids["idle"]}
        ).scalar_one()
    file_sql = (
        "INSERT INTO projects.files (id, tenant_id, project_id, revision_id, name, object_key,"
        " sha256, size_bytes, created_by) VALUES (gen_random_uuid(), :t, :p, :r, :n, 'k', :h,"
        " 1, 'u')"
    )
    # a frozen revision takes no new files and never goes back to draft
    assert refused(file_sql, t=ids["tenant"], p=ids["used"], r=frozen, n="c.sch", h=SHA)
    assert refused(
        "UPDATE projects.files SET sha256 = :h WHERE revision_id = :r", h="b" * 64, r=frozen
    )
    assert refused(
        "UPDATE projects.revisions SET status = 'draft', frozen_at = NULL WHERE id = :r",
        r=frozen,
    )
    assert refused("DELETE FROM projects.files WHERE revision_id = :r", r=frozen)
    # a file of another project's revision (same tenant) is refused
    assert refused(file_sql, t=ids["tenant"], p=ids["used"], r=draft, n="x.sch", h=SHA)
    # the ingest verdict may still be written, and labels may be renamed
    assert not refused(
        "UPDATE projects.files SET status = 'parsed' WHERE revision_id = :r", r=frozen
    )
    assert not refused("UPDATE projects.revisions SET label = 'rev C' WHERE id = :r", r=frozen)
    # a draft takes files, but not two of one name, and a project has one draft at most
    assert not refused(file_sql, t=ids["tenant"], p=ids["idle"], r=draft, n="c.sch", h=SHA)
    assert refused(file_sql, t=ids["tenant"], p=ids["idle"], r=draft, n="c.sch", h=SHA)
    assert refused(
        "INSERT INTO projects.revisions (id, tenant_id, project_id, seq, label, created_by)"
        " VALUES (gen_random_uuid(), :t, :p, 2, 'v2', 'u')",
        t=ids["tenant"],
        p=ids["idle"],
    )
    # new runs must be pinned to a revision
    assert refused(
        "INSERT INTO runs.runs (id, tenant_id, project_id, variant, runtime, model_id,"
        " created_by) VALUES (gen_random_uuid(), :t, :p, 'A', 'langgraph_a', 'm', 'u')",
        t=ids["tenant"],
        p=ids["idle"],
    )
    eng.dispose()


def test_downgrade_keeps_the_latest_revision_of_each_project(scratch: tuple[str, str]) -> None:
    admin, migrator = scratch
    upgrade(migrator, "0016")
    eng = create_engine(admin)
    with eng.begin() as conn:
        ids = _seed(conn)
    upgrade(migrator)
    with eng.begin() as conn:  # v2 of the used project replaces one sheet
        v2 = uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO projects.revisions (id, tenant_id, project_id, seq, label,"
                " created_by) VALUES (:r, :t, :p, 2, 'v2', 'u')"
            ),
            {"r": v2, "t": ids["tenant"], "p": ids["used"]},
        )
        conn.execute(
            text(
                "INSERT INTO projects.files (id, tenant_id, project_id, revision_id, name,"
                " object_key, sha256, size_bytes, created_by) VALUES (gen_random_uuid(), :t,"
                " :p, :r, 'a.kicad_sch', 'k/v2/a', :h, 1, 'u')"
            ),
            {"t": ids["tenant"], "p": ids["used"], "r": v2, "h": "c" * 64},
        )
    downgrade(migrator, "0016")
    with eng.connect() as conn:
        files = conn.execute(
            text("SELECT name, object_key FROM projects.files WHERE project_id = :p"),
            {"p": ids["used"]},
        ).all()
        has_table = conn.execute(text("SELECT to_regclass('projects.revisions')")).scalar()
    eng.dispose()
    assert has_table is None
    assert [(f.name, f.object_key) for f in files] == [("a.kicad_sch", "k/v2/a")]
