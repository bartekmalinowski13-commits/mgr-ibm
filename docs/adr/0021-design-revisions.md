# ADR-0021: Design revisions: a run is pinned to a frozen set of design files

Status: Accepted · 2026-12-08

## Context
A **project** is one device under development ("Holter ECG"). Its **design files** (KiCad sheets,
EDIF netlist, PDF BOM table...) are almost always several files that together form one design:
the ECG sample alone is four files. The design changes over time: rev A, then rev B with a
different amplifier, then rev C. Medical-device customers must show which design a BOM came from
(design changes and configuration management, ISO 13485 §7.3; IEC 60601 risk file).

Today the data model has no layer between the project and its files (`projects.files.project_id`):

1. **A run does not record its input.** The agent worker reads "the project's parsed files" when
   it *executes* the run (`handler._params`: `WHERE project_id = :p AND status = 'parsed'`), not
   when the run is created. A rerun also takes the current files (`services/runs.py`:
   "the run's own file snapshot is not kept").
2. **Uploading a file with the same name replaces it** and deletes the old object
   (`services/projects.py`). After that, an earlier BOM points at a design nobody can retrieve.
3. **The A/B experiment is not guaranteed to see identical input.** "Both and compare" queues
   variant A and B as two runs; a file uploaded or deleted between them changes what one of them
   reads. For the thesis, A and B must be compared on byte-identical files.
4. **Users cannot say "the BOM of rev B" or compare version 1 with version 2**, the question they actually
   ask after a design change.

The knowledge base already solved the same problem for reference data: every run stores a KB
snapshot (ADR-0008, `runs.kb_snapshot_id`). Design files need the same guarantee.

## Decision
Introduce **design revisions** between the project and its files:

```
Project (device: Holter ECG)
 ├─ Revision "v1" (frozen) ── design files ── runs → BOM versions
 └─ Revision "v2" (draft)  ── design files
```

1. **Revision** (`projects.revisions`: `id`, `tenant_id`, `project_id`, `seq` (1, 2, ...),
   `label`, `note`, `status` `draft|frozen`, `created_by`, `created_at`, `frozen_at`). The label
   defaults to `v1`, `v2`, ... (the UI says "wersja 1" / "version 1") and can be renamed to match
   the customer's PLM ("rev C", "v1.2"); unique per project. RLS and tenant isolation as for every tenant table.
2. **Files belong to a revision** (`projects.files.revision_id NOT NULL`; `project_id` stays for
   RLS and listing). File names are unique per revision.
3. **Draft, then frozen.** A draft revision accepts uploads, replacements and deletions (files
   arrive one request at a time). It is **frozen when the first run is created on it** and is
   immutable from then on: uploads to it are refused with a problem+json
   (`.../problems/revision-frozen`) that tells the client to create a new revision. A project has
   at most one draft revision.
4. **A new revision starts as a copy of the previous one.** It references the same stored objects
   and reuses their parse results, so changing one sheet out of four means replacing one file, not
   re-uploading four. A stored object is deleted only when no file row of any revision refers to
   it (no more "replace deletes the old object").
5. **A run is pinned to a revision** (`runs.revision_id`), set when the run is created, together
   with a manifest of the files it will read (name, sha256). The worker reads exactly that
   revision's files. "Both and compare" pins A and B to the same revision. A rerun uses the
   original revision by default; "rerun on the latest revision" is an explicit option.
6. **A run needs a ready revision:** at least one parsed file and no file still pending. The
   new-run dialog defaults to the project's latest ready revision; an earlier one can be chosen.
7. **Traceability in the output.** The BOM sheet, the title block (ADR-0019 already has a
   revision cell) and every export carry "project · revision label" and the file manifest
   (names + sha256). The audit log records `revision.created`, `revision.frozen`,
   `revision.renamed` and file changes with their revision.
8. **Comparing revisions** reuses run comparison: "compare with the previous revision" opens the
   comparison of the latest completed runs of both revisions. A dedicated part-level diff
   (added / removed / changed lines) is a follow-up, not part of this decision.
9. **UX.** "New project" is one form: device name + design files; it creates the project and its
   draft `v1` in one step, so users do not meet the layer until they need it. In the project:
   "Upload a new version". The UI says "design files" ("pliki konstrukcyjne") instead of "files".
   Sample projects get one frozen `v1`.
10. **API** (REST, `/v1`, idempotency keys, cursor pagination as per ADR-0015):
    `GET|POST /v1/projects/{id}/revisions`, `GET|PATCH /v1/projects/{id}/revisions/{rid}`,
    `GET|POST /v1/projects/{id}/revisions/{rid}/files`, `DELETE .../files/{fid}`;
    `POST /v1/runs` accepts an optional `revision_id`; `Run` and `BomVersion` responses include
    `revision_id` and the revision label. The existing `/v1/projects/{id}/files` endpoints remain
    as aliases of the current draft (or the latest revision for reads) for one release.

### Migration
Every existing project gets `v1` holding all its current files. If the project has runs,
`v1` is frozen; otherwise it stays a draft. **Existing runs keep `revision_id = NULL`**: they
never recorded their input, so the UI shows "before revisions" rather than inventing a link.
New runs always have a revision (enforced by the service; a database CHECK applies from the
migration on via a `created_at` boundary).

## Consequences
- Every BOM can be traced to exact design files, and A/B runs of the experiment provably read
  byte-identical input. Thesis runs record the revision and manifest with their results.
- A design change is a new revision, not an overwrite, so history is never lost.
- More schema: a new table, a column on `files` and `runs`, a data migration and an extra level
  in the API and UI. Storage grows only with files that actually change (copies share objects).
- The ingest worker is unchanged (it parses one file at a time); the agent worker's file query
  changes from project to revision.
- Plan quotas count projects, not revisions; a storage quota may be needed later.

## Alternatives considered
- **Keep flat files, store a per-run file manifest only.** Cheaper and gives traceability, but
  objects are still overwritten (manifests would point at deleted data), users still cannot name or
  compare revisions, and nothing stops files changing between the A and B run of a pair.
- **One project per revision.** No schema change, but the device's history is split across
  unrelated projects and cannot be compared or listed together.
- **Per-file versioning (git-like).** Most flexible, but a design is the *set* of sheets at one
  moment; versioning files independently makes "which combination was the design" ambiguous
  again and is far more UI.
