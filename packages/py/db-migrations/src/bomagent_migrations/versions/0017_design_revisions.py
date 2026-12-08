"""Design revisions (ADR-0021): a run is pinned to a frozen set of design files.

* ``projects.revisions``: the versions of a project's design (``v1``, ``v2``, ...). A draft
  takes uploads; the first run on it freezes it, and a frozen revision never changes again
  (triggers below). A project has at most one draft.
* ``projects.files.revision_id``: every file belongs to one revision; names are unique per
  revision. A new revision copies the rows of the previous one, sharing the stored objects.
* ``runs.runs.revision_id`` + ``input_files``: the revision a run read and the manifest of
  its files (name, sha256, size, object key). Runs created before this migration never
  recorded their input: they keep ``revision_id`` NULL and are marked ``pre_revisions``;
  every later run must name a revision.

Backfill: every project gets ``v1`` holding its current files, frozen when it already has runs
or is a sample. The tables force RLS on their owner too, so the backfill lifts ``FORCE`` for the
migrator inside this transaction and restores it before the commit.

Rollback: ``alembic downgrade 0016`` is lossy: each project keeps the files of its latest
revision (their names are unique again); older revisions and run manifests are dropped. Stored
objects of the dropped files are not deleted (a sweep can collect them).

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-08
"""

from alembic import op

from bomagent_migrations.rls import tenant_table_rls

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

_BACKFILL_TABLES = ("projects.projects", "projects.files", "projects.revisions", "runs.runs")


def _force(on: bool) -> list[str]:
    verb = "FORCE" if on else "NO FORCE"
    return [f"ALTER TABLE {t} {verb} ROW LEVEL SECURITY" for t in _BACKFILL_TABLES]


UPGRADE = [
    """
    CREATE TABLE projects.revisions (
        id          uuid PRIMARY KEY,
        tenant_id   uuid NOT NULL,
        project_id  uuid NOT NULL,
        seq         integer NOT NULL CHECK (seq >= 1),
        label       text NOT NULL CHECK (length(label) BETWEEN 1 AND 40),
        note        text NOT NULL DEFAULT '' CHECK (length(note) <= 2000),
        status      text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'frozen')),
        created_by  text NOT NULL,
        created_at  timestamptz NOT NULL DEFAULT now(),
        frozen_at   timestamptz,
        CONSTRAINT revisions_frozen_at CHECK ((status = 'frozen') = (frozen_at IS NOT NULL)),
        CONSTRAINT revisions_tenant_id UNIQUE (tenant_id, id),
        -- files and runs reference a revision of their own project
        CONSTRAINT revisions_project_id UNIQUE (tenant_id, project_id, id),
        CONSTRAINT revisions_project_seq UNIQUE (tenant_id, project_id, seq),
        CONSTRAINT revisions_project_label UNIQUE (tenant_id, project_id, label),
        CONSTRAINT revisions_project_fk FOREIGN KEY (tenant_id, project_id)
            REFERENCES projects.projects (tenant_id, id) ON DELETE CASCADE
    )
    """,
    """CREATE UNIQUE INDEX revisions_one_draft ON projects.revisions (tenant_id, project_id)
         WHERE status = 'draft'""",
    "GRANT SELECT, INSERT, UPDATE ON projects.revisions TO bomagent_app",
    *tenant_table_rls("projects.revisions"),
    # a frozen revision stays frozen and belongs to its project for good
    """
    CREATE FUNCTION projects.revision_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.project_id <> OLD.project_id OR NEW.seq <> OLD.seq THEN
            RAISE EXCEPTION 'a revision keeps its project and number'
                USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.status = 'frozen' AND (NEW.status <> 'frozen' OR NEW.frozen_at <> OLD.frozen_at)
        THEN
            RAISE EXCEPTION 'revision % is frozen', OLD.id USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$
    """,
    """CREATE TRIGGER revisions_guard BEFORE UPDATE ON projects.revisions
         FOR EACH ROW EXECUTE FUNCTION projects.revision_guard()""",
    # files
    "ALTER TABLE projects.files ADD COLUMN revision_id uuid",
    # runs: the revision and the manifest of the files the run reads
    "ALTER TABLE runs.runs ADD COLUMN revision_id uuid",
    "ALTER TABLE runs.runs ADD COLUMN input_files jsonb NOT NULL DEFAULT '[]'::jsonb",
    # existing runs are marked by the default; new rows get false
    "ALTER TABLE runs.runs ADD COLUMN pre_revisions boolean NOT NULL DEFAULT true",
    "ALTER TABLE runs.runs ALTER COLUMN pre_revisions SET DEFAULT false",
    # backfill: v1 per project, past RLS (owner, FORCE lifted in this transaction only)
    *_force(False),
    """
    INSERT INTO projects.revisions
        (id, tenant_id, project_id, seq, label, status, created_by, created_at, frozen_at)
    SELECT gen_random_uuid(), p.tenant_id, p.id, 1, 'v1',
           CASE WHEN p.sample_key IS NOT NULL OR r.first_run IS NOT NULL
                THEN 'frozen' ELSE 'draft' END,
           p.created_by, p.created_at,
           CASE WHEN p.sample_key IS NOT NULL OR r.first_run IS NOT NULL
                THEN COALESCE(r.first_run, now()) END
      FROM projects.projects p
      LEFT JOIN (SELECT tenant_id, project_id, min(created_at) AS first_run
                   FROM runs.runs GROUP BY tenant_id, project_id) r
             ON r.tenant_id = p.tenant_id AND r.project_id = p.id
    """,
    """
    UPDATE projects.files f SET revision_id = v.id
      FROM projects.revisions v
     WHERE v.tenant_id = f.tenant_id AND v.project_id = f.project_id
    """,
    *_force(True),
    "ALTER TABLE projects.files ALTER COLUMN revision_id SET NOT NULL",
    """ALTER TABLE projects.files ADD CONSTRAINT files_revision_fk FOREIGN KEY
         (tenant_id, project_id, revision_id)
         REFERENCES projects.revisions (tenant_id, project_id, id) ON DELETE CASCADE""",
    "ALTER TABLE projects.files DROP CONSTRAINT files_project_name",
    """ALTER TABLE projects.files ADD CONSTRAINT files_revision_name
         UNIQUE (tenant_id, revision_id, name)""",
    # a stored object may be shared by several revisions: deletes look it up
    "CREATE INDEX files_object_key ON projects.files (tenant_id, object_key)",
    """
    CREATE FUNCTION projects.file_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        -- a file never leaves a frozen revision and never joins one; deleting the whole
        -- project (its row is already gone when the cascade reaches the files) is allowed
        IF TG_OP IN ('UPDATE', 'DELETE') AND EXISTS (
            SELECT 1 FROM projects.revisions WHERE id = OLD.revision_id AND status = 'frozen'
        ) AND EXISTS (SELECT 1 FROM projects.projects WHERE id = OLD.project_id) THEN
            RAISE EXCEPTION 'revision % is frozen; create a new revision', OLD.revision_id
                USING ERRCODE = 'check_violation';
        END IF;
        IF TG_OP IN ('INSERT', 'UPDATE') AND EXISTS (
            SELECT 1 FROM projects.revisions WHERE id = NEW.revision_id AND status = 'frozen'
        ) THEN
            RAISE EXCEPTION 'revision % is frozen; create a new revision', NEW.revision_id
                USING ERRCODE = 'check_violation';
        END IF;
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END $$
    """,
    # the ingest verdict (status, format, summary) may still be written into a frozen revision
    """CREATE TRIGGER files_guard
         BEFORE INSERT OR DELETE OR UPDATE OF revision_id, name, object_key, sha256, size_bytes
         ON projects.files FOR EACH ROW EXECUTE FUNCTION projects.file_guard()""",
    """ALTER TABLE runs.runs ADD CONSTRAINT runs_revision_fk FOREIGN KEY
         (tenant_id, project_id, revision_id)
         REFERENCES projects.revisions (tenant_id, project_id, id)""",
    """ALTER TABLE runs.runs ADD CONSTRAINT runs_revision_required
         CHECK (revision_id IS NOT NULL OR pre_revisions)""",
    "CREATE INDEX runs_revision ON runs.runs (tenant_id, revision_id)",
]

DOWNGRADE = [
    "DROP INDEX runs.runs_revision",
    "ALTER TABLE runs.runs DROP CONSTRAINT runs_revision_required",
    "ALTER TABLE runs.runs DROP CONSTRAINT runs_revision_fk",
    "DROP TRIGGER files_guard ON projects.files",
    "DROP FUNCTION projects.file_guard()",
    "DROP INDEX projects.files_object_key",
    *_force(False),
    # lossy: only the files of each project's latest revision survive
    """
    DELETE FROM projects.files f
     WHERE f.revision_id <> (SELECT v.id FROM projects.revisions v
                              WHERE v.tenant_id = f.tenant_id AND v.project_id = f.project_id
                              ORDER BY v.seq DESC LIMIT 1)
    """,
    *_force(True),
    "ALTER TABLE projects.files DROP CONSTRAINT files_revision_name",
    """ALTER TABLE projects.files ADD CONSTRAINT files_project_name
         UNIQUE (tenant_id, project_id, name)""",
    "ALTER TABLE projects.files DROP CONSTRAINT files_revision_fk",
    "ALTER TABLE projects.files DROP COLUMN revision_id",
    "ALTER TABLE runs.runs DROP COLUMN pre_revisions",
    "ALTER TABLE runs.runs DROP COLUMN input_files",
    "ALTER TABLE runs.runs DROP COLUMN revision_id",
    "DROP TRIGGER revisions_guard ON projects.revisions",
    "DROP FUNCTION projects.revision_guard()",
    "DROP TABLE projects.revisions",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
