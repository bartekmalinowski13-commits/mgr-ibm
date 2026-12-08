# Plan: design revisions (ADR-0021)

Goal: a run is pinned to a frozen set of design files. Projects hold revisions (`v1`, `v2`, ...),
revisions hold files; the first run on a draft revision freezes it.

## Database (migration 0017)
- `projects.revisions` (tenant table, forced RLS): `seq`, `label`, `note`, `status`
  `draft|frozen`, `frozen_at`; unique `(tenant_id, project_id, seq)` and `(..., label)`; at most
  one draft per project (partial unique index); a frozen revision never goes back to draft
  (trigger).
- `projects.files.revision_id NOT NULL` (FK to the revision, cascade), names unique per
  revision; a trigger refuses inserting or changing file content in a frozen revision.
- `runs.runs.revision_id` (NULL only for runs created before the migration: `pre_revisions`),
  `runs.runs.input_files` (manifest: name, sha256, size, object key).
- Backfill: every project gets `v1` with its files; frozen when it has runs or is a sample.
  Done with `NO FORCE ROW LEVEL SECURITY` for the owner inside the migration transaction.
- Downgrade is lossy (keeps each project's latest revision's files).

## API
- `GET|POST /v1/projects/{id}/revisions`, `GET|PATCH .../revisions/{rid}`,
  `GET|POST .../revisions/{rid}/files`, `DELETE .../revisions/{rid}/files/{fid}`.
- A new revision copies the latest one (same object keys, parse results kept).
- `409 revision-frozen` for uploads/deletes in a frozen revision; `409 draft-exists`.
- `/v1/projects/{id}/files` stays: reads the latest revision, uploads into the draft (a new
  draft is created when the latest revision is frozen), deletes in the draft.
- `POST /v1/runs` takes `revision_id` (default: latest ready revision); the run stores the
  manifest; creating it freezes the revision. Rerun uses the original revision.
- Stored objects are deleted only when no file row refers to them; storage quota counts each
  object once.
- Ingest parses one revision's file set (`revision_id` in the message).

## Workers
- Agent worker reads the run's manifest (legacy runs: the project's parsed files).

## Web
- New project = name + design files in one form; project screen lists versions, uploads go to
  the draft, "Wgraj nową wersję" when the latest is frozen; "Pliki konstrukcyjne".
- New-run dialog: version picker (default latest ready); variant B is pinned to A's revision.
- Run/BOM sheets and exports show "wersja N" or "sprzed wersji".
