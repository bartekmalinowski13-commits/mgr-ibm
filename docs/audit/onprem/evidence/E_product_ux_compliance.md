# Evidence E: Product/UX for hardware designers (F) and Data/compliance (C)

Scope: read-only audit of branch `audit/onprem-2026-12-09` (HEAD 7bc1b12). Lens: a DE/PL/FR manufacturer's R&D department installing on-prem.
State labels: VERIFIED (code + named test), PRESENT-UNTESTED, MISSING. Paths are relative to the repo root.

## Summary

- The designer flow works end to end for KiCad schematics, IPC-2581, ODB++, EDIF, DXF, PDF and CSV BOMs. The product is unusually strong on per-field provenance (parser / rule / LLM agent / person) and on BOM version history and diff.
- It is a "BOM generator and checker", not yet a BOM management tool. The commercial layer purchasing and quality need is MISSING: internal part numbers, alternates, lifecycle, RoHS/REACH, cost and quantity roll-up, approval, ERP/PLM export, webhooks, EDA plugins. The `reviewer` role exists but gates nothing (`services/api/src/bomagent_api/authz.py:22`).
- Altium and OrCAD native files are rejected with an export hint (`packages/py/cad-parsers/src/bomagent_cad/registry.py:25-47`). For a mid-size manufacturer this is the largest adoption blocker after on-prem packaging itself.
- Export is CSV and XLSX of 11 fixed columns. Per-item evidence (model id, prompt version, rule pack, citations) is NOT in the export; only a coarse "Decided by" kind plus a KB snapshot id (`packages/py/bom-core/src/bomagent_bom/export.py:15-27`).
- Compliance: the org data export exists and is tested, but omits uploaded design files and KB document bodies (`services/kb-indexer/src/bomagent_kb_indexer/export.py:11-12`). Organisation deletion, user erasure and retention enforcement are MISSING in code although `docs/platform/SECURITY.md:12` promises them. The audit log keeps `source_ip` and `actor_id` forever.
- AI transparency is partly there (glyph per row, legend, "where each field came from" panel). There is no explicit AI-generated-content statement, no model/prompt version in exports, and no validation pack (tool validation is "future product", `docs/platform/SECURITY.md:6`).

## F1. Designer flow walkthrough

Click counts are estimates from reading the code, not measured.

| Step | Screen / file | Clicks / inputs | What blocks or slows | Missing to decide |
|---|---|---|---|---|
| 0 Sign in | `apps/web/src/screens/LoginScreen.tsx`, `SupabaseLogin.tsx`, `OnboardingScreen.tsx` | OIDC SSO or email/password; first time: org + domain | Onboarding assumes a self-service tenant; no air-gapped local-user bootstrap in the UI (auth covered by other audit areas) | - |
| 1 Start | `StartScreen.tsx`, `FirstBomChecklist.tsx` | 1 click on a template starts a sample run | Samples only; no "import my own project" shortcut | - |
| 2 Create project, upload | `ProjectsScreen.tsx`, `ProjectScreen.tsx:215-250` | New project (name), then drop files or "choose from disk": about 3-4 clicks. `multiple` is set; NO folder upload (no `webkitdirectory`) | KiCad needs every `.kicad_sch` sheet picked by hand. "Up to 64 MB per file" (`locales/en.json:198`). Altium/OrCAD/Allegro `.brd`/DWG/XLSX give a hint, not a parse (`registry.py:25-47`) | `ParsedDesign.confidence` and `limitations` exist (`bom-core/.../model.py`) but no screen uses `confidence` (`grep -ri confidence apps/web/src/screens` finds nothing outside tests) |
| 3 Design versions | `ProjectScreen.tsx` "new version", `lib/revisions.ts`, ADR-0021 | Freeze or new draft: 2 clicks, replace changed files | A frozen version cannot be edited; fixing a file means a new draft | Design-file diff between versions not in the UI |
| 4 Start run | `NewRunDialog.tsx` (350 lines) | Project, version, variant (A/B/both), model, device name, applied part, power source, defibrillation: 8 fields, 4-6 clicks minimum, then Submit | Designer must choose variant and LLM model. Variant is a thesis concept, not a designer concept; no "recommended" default | No cost or time estimate before start; whether data leaves the site shown only as a `closed`/open-weight badge (`NewRunDialog.tsx:280`) |
| 5 Watch progress | `RunScreen.tsx` (653 lines), SSE `GET /v1/runs/{id}/events` (`routers/runs.py:140-190`), trace polled every 3 s (`RunScreen.tsx:87`) | 0 (auto-advance to BOM or compare: `lib/autoAdvance.ts`) | SSE polls the run row; fine for on-prem. Cancel and rerun exist (`routers/runs.py:82,103`) | No ETA; no partial BOM while running |
| 6 Review BOM | `BomScreen.tsx`, `BomTable.tsx` (virtualised, 40 px rows), `lib/bomView.ts` | Filters All / With findings / LLM decisions; search; sort; column menu; "Copy CSV" (`BomTable.tsx:41,222-226`) | Mouse-driven: Enter/Space opens a row (`BomTable.tsx:367`), Esc closes the panel (`ItemPanel.tsx:122`). No next/prev shortcut, no "reviewed" mark, no multi-select | No price, stock, lifecycle, alternates, compliance flags; no per-item confidence |
| 7 Validation findings | "With findings" filter; `ItemPanel.tsx` "Rule results" | 1 filter click + 1 row click per line | 12 rules in `core_v1` (`packages/py/rules/src/bomagent_rules/core_v1.py:304-358`): 8 checks plus 4 IEC 60601 `review` flags. No grouping by rule, no waiver | Cannot accept a known false positive; it recurs every run |
| 8 Correct | `ItemPanel.tsx` edit form, 4 fields `mpn, manufacturer, value, footprint` (`:63`), reason; `PATCH /v1/runs/{id}/bom/items/{line}` (`routers/runs.py:288`) | Row click, "Correct this line", edit, reason, save: about 5 clicks per line | One line at a time; each save is a new BOM version, so 40 corrections = 40 versions. A changed MPN becomes tenant knowledge (`routers/runs.py:292`) | No bulk edit, find/replace, DNP toggle, quantity or description edit |
| 9 History / diff | `VersionHistory.tsx`, `GET /v1/runs/{id}/bom/diff` (`routers/runs.py:269`) | Pick two versions | Diff is within one run only | No diff across design revisions or runs (`CompareScreen.tsx` compares variants A vs B) |
| 10 Compare to reference | `ReferencePanel.tsx` (`accept=".csv"`), `POST /v1/runs/{id}/evaluation` | Upload golden BOM CSV | Thesis-metric oriented (line P/R/F1) | Would be useful as "diff vs my last released BOM", but no customer-column mapping |
| 11 Export | `BomScreen.tsx` actions; `GET /v1/runs/{id}/bom.csv` and `.xlsx` (`routers/runs.py:227-257`) | 1 click | 11 fixed columns (`export.py:15-27`), no template, file name `bom-<8 hex>.csv` | No ERP/PLM formats, no release marker |

## F2. Capability inventory

| Capability | State | Evidence |
|---|---|---|
| Upload design files | VERIFIED | `routers/projects.py:128`; `ProjectScreen.tsx:215-250`; tests `services/api/tests/test_lifecycle.py`, `apps/web/src/screens/ProjectScreen.test.tsx` |
| Formats parsed | PRESENT: KiCad `.kicad_sch`, IPC-2581, EDIF, ODB++, DXF, PDF, CSV | `registry.py:50-59`. Altium, OrCAD `.dsn`, Allegro `.brd`, DWG, XLSX rejected with hint (`registry.py:25-47`, `docs/platform/FORMATS.md:34`) |
| Customer internal part numbers / company library mapping | MISSING | `grep -rniE "internal.part\|ipn\|customer_pn"` over `packages services apps` finds nothing. `kb.parts.source` allows `'library'` (`packages/py/db-migrations/src/bomagent_migrations/versions/0002_knowledge_base.py:113`) but no code writes it |
| BOM revision comparison/diff | VERIFIED within a run | `routers/runs.py:269`, `VersionHistory.tsx`; tests `apps/web/src/screens/VersionHistory.test.tsx`, `packages/py/bom-core/tests/test_xlsx_diff.py`. Across design revisions: MISSING (ADR-0021 pins runs to a revision, `routers/projects.py:167-260`, no endpoint diffs two runs' BOMs) |
| BOM version history | VERIFIED | `bom.versions` (`versions/0003_platform_core.py:105-117`: `parent_id`, `reason`, `created_by`) |
| Design revisions (frozen versions) | VERIFIED | ADR-0021, `versions/0017_design_revisions.py`, `services/api/tests/test_revisions.py` |
| Alternates / second sources | MISSING | no field in `BomItem` (`packages/py/bom-core/src/bomagent_bom/model.py`); no UI |
| Lifecycle / obsolescence | MISSING | grep `lifecycle\|obsolet` over rules, kb, bom-core, agents, services, web finds only test-suite words |
| Distributor API / offline catalogue import | MISSING | no distributor client; KB accepts only `.pdf .md .txt` (`apps/web/src/screens/KbScreen.tsx:89`) |
| RoHS / REACH / SVHC | MISSING | no matches in rules or model; the 4 `iec60601.*` rules are the only regulatory rules (`core_v1.py:342-358`) |
| Cost / quantity roll-up for a series | MISSING | `BomItem.quantity` is per board; `Usage.cost_eur` is LLM cost, not part cost (`model.py`) |
| Approval workflow | MISSING | roles exist (`services/api/src/bomagent_api/schemas.py:249`, `authz.py:20-22`); `reviewer` only widens read/audit (`authz.py:36`); no status column on `bom.versions` |
| Export CSV / XLSX | VERIFIED | `export.py`, `routers/runs.py:227-257`; tests `packages/py/bom-core/tests/test_grouping_export_schema.py`, `test_xlsx_diff.py` |
| Per-customer export template | MISSING | `CSV_COLUMNS` constant (`export.py:15-27`); only clipboard "Copy CSV" honours visible columns (`BomTable.tsx:208`) |
| IPC-2581 export | MISSING (import only) | `packages/py/cad-parsers/src/bomagent_cad/ipc2581.py` is a parser |
| API / webhooks for ERP/PLM | PARTIAL | REST + API keys exist (`routers/api_keys.py`); webhooks MISSING (grep `webhook` over `services packages apps/web` finds nothing) |
| EDA plugin (Altium, KiCad, OrCAD) | MISSING | no plugin code; `docs/ROADMAP.md` M7 lists parsers and "Altium and OrCAD spikes" only |
| Per-item confidence + "show source" | PARTIAL | KB quote + datasheet page shown (`ItemPanel.tsx:230-240`) as text, not a link. Numeric per-item confidence MISSING. Source schematic file/sheet per line MISSING (C3) |
| Bulk edits | MISSING | single-line `PATCH`; no row selection in `BomTable.tsx` |
| Keyboard-driven review | PARTIAL | Enter/Space, Esc, drawer focus trap (`BomTable.tsx:367`, `ItemPanel.tsx:122,149-181`); a11y test `apps/web/src/a11y.test.ts`. No next/prev, accept, help |
| i18n | PL + EN only | `apps/web/src/locales/{en,pl}.json`, `lib/i18n.ts:11-22`; agent output `Literal["en","pl"]` (`model.py` Requirements). DE, FR MISSING |

## F3. Proposed features (ordered by value/cost)

Value 1-5. Cost S (days), M (1-2 weeks), L (a month), XL (a quarter). Offline = works air-gapped.

| ID | Feature | Value | Cost | Risk | On-prem dependence | Builds on | Acceptance (testable) |
|---|---|---|---|---|---|---|---|
| FEAT-01 | Export templates per customer (column picker/order/names, DNP split), saved per org | 5 | S | Low | Offline | `packages/py/bom-core/src/bomagent_bom/export.py`, `routers/runs.py:227`, `BomTable.tsx:208` | Saved template `[IPN, Qty, RefDes]` makes `GET /v1/runs/{id}/bom.csv?template=<id>` return exactly that header; test in `packages/py/bom-core/tests` |
| FEAT-13 | Evidence pack per BOM version: JSON with each line's provenance (model id, prompt version, rule pack version, citations, snapshot), input file hashes, run id | 5 | S | Low | Offline | `Provenance` in `model.py`, `runs.input_files`, `export.py`, `GET /v1/audit/verify` | ZIP contains `evidence.json`; every line has `model_id` or `rule_id`; schema test; its hash equals `bom.versions.content` hash |
| FEAT-02 | Keyboard review mode: J/K next/prev, A accept, F flag, E edit, `?` help | 4 | S | Low | Offline | `BomTable.tsx:367`, `ItemPanel.tsx:122` | Vitest: `j` three times selects line 4; `a` marks line reviewed (needs FEAT-04) |
| FEAT-14 | Parse report on upload: components found/ignored, sheets, limitations, confidence; block Run on missing sub-sheet | 4 | S | Low | Offline | `ParsedDesign` (`model.py`), `ProjectScreen.tsx` file list | Upload of a KiCad hierarchy missing a sub-sheet shows "sub-sheet X not found" and disables Run; Vitest + API test |
| FEAT-17 | Simple run dialog: org default model/variant, duration estimate, "stays on this network" badge | 3 | S | Low | Offline | `NewRunDialog.tsx`, `lib/queries.ts` (`useModelLabel`), `packages/py/llm/src/bomagent_llm/catalog` | With a default set, project + Submit starts a run in 2 clicks; Vitest |
| FEAT-15 | Folder/zip upload with automatic multi-sheet grouping | 3 | S | Low | Offline | `ProjectScreen.tsx:244`, `registry.detect` | Dropping a folder of 12 `.kicad_sch` creates 12 files in one action; Vitest |
| FEAT-05 | Customer part library import (CSV/XLSX: IPN, MPN, manufacturer, status) and IPN mapping as `rule` provenance | 5 | M | Medium (ambiguous matches) | Offline (file import) | `kb.parts` `source='library'` (`0002_knowledge_base.py:113`), `core_v1.py`, `export.py` | Library MPN X -> IPN 100-200; a BOM line with MPN X gets that IPN with provenance `rule`, present in CSV; unit + API test |
| FEAT-06 | Lifecycle and RoHS/REACH status from an imported offline catalogue; rule `lifecycle.nrnd_or_obsolete` | 5 | M | Medium (data freshness; show "as of") | Offline import; optional distributor API behind egress allowlist | New rule in `core_v1.py`, `kb.parts.attributes` (`0002...:109`), `ItemPanel.tsx` | Catalogue marks X `EOL`; a BOM containing X yields finding `lifecycle.eol` (warning) on that line; rules test |
| FEAT-04 | Per-line review state (unreviewed/accepted/flagged) with reviewer and time; filter and export column | 5 | M | Low | Offline | `Provenance`, `bom.versions.content`, `BomTable.tsx` filters | Export has "Reviewed by"; filter "Unreviewed" drops by 1 after accept; API test checks reviewer id = caller |
| FEAT-03 | Bulk edit and find/replace on selected lines saved as ONE new BOM version | 4 | M | Medium (audit: one event per line) | Offline | `patch_item` in `services/api/src/bomagent_api/services/runs.py`, `BomTable.tsx` | `PATCH /v1/runs/{id}/bom/items` with 30 lines yields version n+1 only, 30 `user` provenance entries; API test |
| FEAT-09 | BOM diff across design revisions and runs, with cause per line (file change vs model change) | 5 | M | Medium | Offline | `routers/runs.py:269`, `bom-core/.../diff.py`, ADR-0021, `CompareScreen.tsx` | `GET /v1/projects/{id}/bom/diff?from_revision=&to_revision=` lists added/removed/changed; fixture test with two KiCad revisions |
| FEAT-07 | Alternates: library lists approved alternates; panel shows them; one-click swap = user correction | 4 | M | Medium | Offline | FEAT-05, `ItemPanel.tsx` edit form, `patch_item` | Choosing alternate Y replaces X; new version has `provenance.mpn.kind=user` and reason "alternate of X"; API test |
| FEAT-08 | Series cost roll-up: build quantity, unit price from library, extended cost, MOQ/lead time, total in title block | 4 | M | Low | Offline (imported prices) | `BomItem.quantity`, `export.py`, `BomScreen.tsx` title block | Qty 10 at 0.50 for a build of 1000 shows 5000.00; XLSX has the column; unit test |
| FEAT-16 | Waivers: accept a finding with reason, persisted per project, shown on rerun | 4 | M | Low | Offline | `Finding` (`model.py`), `lib/findings.ts`, audit | After waiving `footprint.package_match` for R5, rerun shows "waived" with reason and author; API test |
| FEAT-11 | Webhooks and ERP/PLM push (`bom.released`, `run.completed`), HMAC-signed, retried via outbox; file-share drop | 4 | M | Medium (SSRF, egress allowlist) | Internal-network egress only | `packages/py/platform-common/src/bomagent_common/outbox.py`, `routers/api_keys.py` | Webhook to a test receiver gets a signed POST within 10 s of release; bad signature rejected |
| FEAT-18 | German and French UI plus agent output language | 4 | M | Low | Offline | `lib/i18n.ts:11-22`, `locales/`, `Requirements.output_language` | `de.json` keys equal `en.json` (CI parity test); `output_language="de"` accepted by the API |
| FEAT-10 | Approval and release: designer submits, engineer approves, purchasing gets an immutable released BOM with sign-off and hash | 5 | L | Medium (roles, audit chain) | Offline | `authz.py`, `bom.versions.parent_id/created_by`, `emit_audit`, `export.py` | A `released` version rejects `PATCH` with 409; release event in `audit.events` with approver; export footer has SHA-256 |
| FEAT-12 | Altium native import (`.SchDoc`, `.PrjPcb`), then OrCAD `.dsn`, in the sandboxed parser | 5 | XL | High (reverse-engineered formats, licensing: `FORMATS.md:10-11`) | Offline | `registry.py:25-47`, `cad-parsers/.../sandbox.py` | Fixture `.SchDoc` yields the same component count as Altium's own BOM export; parser test in `packages/py/cad-parsers/tests` |

## C1. GDPR: export, deletion, retention, personal data

Where personal data lives:

| Data | Place | Evidence |
|---|---|---|
| Name, email, user id | `tenancy.memberships(user_sub, email, display_name)` | `versions/0003_platform_core.py:38-50` |
| Invitee email, inviter | `tenancy.invitations(email, invited_by, accepted_by)` | `versions/0004_invitations.py:28-41` |
| Source IP, actor id, before/after JSON | `audit.events`, hash chain, append-only | `versions/0001_foundation.py:63-80`; `packages/py/platform-common/src/bomagent_common/audit.py:34,84`; DECISIONS_LOG 2026-11-16 SEC-04 calls it personal data, retention open |
| Author of runs, corrections, KB parts | `runs.runs.created_by`, `bom.versions.created_by`, `kb.parts.created_by` | `0003...:96,112`; `0002...:115` |
| Free text | `runs.requirements.notes` (<= 4000 chars), correction `reason` | `model.py` Requirements; `routers/runs.py:288` |
| Design files | object store `tenants/{tenant_id}/...` | `bomagent_common/storage.py` |

Export (Art. 15/20): VERIFIED for what it covers. `POST /v1/organizations/{id}/export` (async, owner/admin, 5 per day, 7-day TTL, signed 300 s link). Tests in `services/api/tests/test_org_export.py`: `test_export_end_to_end`, `test_only_owner_or_admin_may_export`, `test_export_is_tenant_isolated`, `test_export_is_rate_limited`, `test_idempotency_key_replays_the_same_job`. Gaps: the ZIP has projects (file metadata only), runs, BOM versions (JSON+CSV), KB document metadata, audit chain. Uploaded design files and KB document bodies are NOT included (`services/kb-indexer/src/bomagent_kb_indexer/export.py:11-12`). Members and emails are not listed, so a per-person access request cannot be answered from it.

Deletion:
- Project delete (cascade, objects removed after commit, refused while a run is active): VERIFIED, `routers/projects.py:79-90`, `services/api/tests/test_lifecycle.py`. File hard delete: `routers/projects.py:97`; the object goes when no revision references it.
- Organisation deletion: MISSING. The runbook step 5 says "through the application's organization deletion" but `grep -rniE "delete_organi|org\.delete|erase|anonymi"` over `services packages` (excluding tests) finds nothing. `docs/legal/DPA_CHECKLIST.md` A lists it as an open owner decision.
- User erasure/anonymisation: MISSING. Member removal (`routers/members.py:58`) deletes the membership but leaves `created_by` and audit `actor_id`/`source_ip`.
- Retention sweeps: MISSING for customer data. Only the outbox (`SENT_RETENTION_DAYS = 7`, `bomagent_common/outbox.py:31`) and export TTL (`bomagent_common/org_export.py:23`; the comment says removal of the file is a storage lifecycle decision). `SECURITY.md:12` promises per-organisation retention: no setting, column or UI exists (`grep -n retention apps/web/src/locales/en.json` is empty).
- Audit log is append-only by design (ADR-0011); a purged chain "reads as tamper" until a retire mechanism exists (runbook step 8). Conflicts with Art. 17 unless IPs are truncated/pseudonymised at write time.

Legal docs: `docs/legal/DPA_CHECKLIST.md` and `SUBPROCESSORS.md` are drafts ("nothing verified with vendors") written for the SaaS variants (Supabase, Fly.io, AWS). No on-prem variant exists there; on-prem the customer is controller and operator (ONP-C-05).

## C2. EU AI Act transparency and regulated-process fit

What the UI does today (PRESENT; tests `apps/web/src/screens/BomTable.test.tsx`, `ItemPanel.test.tsx`):
- Row glyph by shape (agent circle, rule square, parser diamond, person disc), legend (`apps/web/src/locales/en.json:406-411`), filter "LLM decisions".
- Panel "Where each field came from": rule id + pack version, agent stage + model label, parser, user (`ItemPanel.tsx:36-56`); "Why this part" with KB quotes and page (`:222-241`).
- The line glyph shows only the strongest actor (`lib/provenance.ts:9-14`); per-field detail needs the panel.

Missing:
- No explicit statement that content is AI-generated. The export keeps only `Decided by` kinds (`export.py:56`), so a BOM pasted into purchasing loses the AI marker. Art. 50 AI Act mainly targets generated content for the public; here it is a customer-QMS and good-practice item.
- Classification thoughts: likely not high-risk itself (not a safety component; `SECURITY.md:6` takes the same view for MDR). But the output feeds an ISO 13485 design process, so customers will treat it as QMS software needing validation (ISO 13485 §4.1.6), plus IEC 62304 expectations for development tools, and CSV/CSA style evidence for US sales.
- Evidence a customer would ask for that the repo does not have: intended-use statement, requirements trace, validation protocol and report per release, known-limitations list (parser `limitations` exists but is not surfaced), accuracy statement per format (thesis evals in `evals/` and `packages/py/eval` are not packaged as a customer document), change control per model/prompt/rule-pack version (identifiers exist in provenance), and a human-review-required record (FEAT-04/10).
- Reproducibility: `kb_snapshot_id`, `rule_pack_version`, `model_id`, `prompt_version` are stored, but an LLM decision is not replayable: no stored request/response; `runs.trace` holds step names, durations and call counts (`routers/runs.py:194`: "step details stay internal").

## C3. Evidence trail per BOM item

| Evidence | Stored? | Where | Shown in UI | In CSV/XLSX |
|---|---|---|---|---|
| Source file name + sha256 | run-level | `runs.input_files` (`services/agent-worker/src/bomagent_agent_worker/handler.py:127,205`), `SourceFile` (`model.py`) | run screen file list (PRESENT-UNTESTED) | NO (DECISIONS_LOG:171) |
| Source sheet/page per line | designators yes (`BomItem.refdes`); sheet only on `Component.sheet_path`, not copied to `BomItem` or `Provenance`; no schematic page/coordinates | `bom.versions.content` | designators only | designators only |
| Rule id + pack + version | per field | `Provenance.rule_id/rule_pack/rule_pack_version`; `BomVersion.rule_pack*`; `Finding.rule_pack*` | yes (`ItemPanel.tsx:36-38`) | NO |
| Model id | per field + run | `Provenance.model_id`; `runs.model_id` (`0003...:88`) | yes, friendly label | NO |
| Prompt id + version | per field | `Provenance.prompt_id/prompt_version` | NO (`ItemPanel.tsx` never reads it) | NO |
| KB fragments cited | per field | `Provenance.citations[]` (document, chunk, page, scope, quote <= 500) | yes (`ItemPanel.tsx:230-240`), no link | NO |
| `kb_snapshot_id` | run + version | `runs.kb_snapshot_id`; `kb.snapshots(document_ids, embedding_model)` (`0002...:122-131`) | not in panel | yes, column and `X-KB-Snapshot-Id` header (`export.py:30`, `routers/runs.py:208`) |
| Run id | yes | `bom.versions.run_id` | URL | file name only |
| Who/when changed | yes | `bom.versions.created_by/created_at/reason/parent_id` | `VersionHistory.tsx` | NO |
| Audit event per change | hash chain | `audit.events`, `GET /v1/audit/verify` (`routers/audit.py:38`) | `AuditScreen.tsx` | n/a |

Verdict: the data model is good (schema and export VERIFIED by `packages/py/bom-core/tests/test_grouping_export_schema.py`; display by `ItemPanel.test.tsx`), but evidence stops at the screen (FEAT-13).

## C4. Backup/restore and retention for on-prem

- `docs/platform/runbooks/backup-restore-dr.md` covers SaaS (Supabase PITR, Aurora, S3 sync). The nightly `pg_dump -Fc` and `tools/restore_drill.py` (VERIFIED by `tests/tools/test_restore_drill.py`) are reusable. A consistent backup of Postgres + object store + anchor bucket for a Compose install is not documented (`deploy/` has `compose docker gateway supabase`).
- Files live in the object store, rows in Postgres: backing up only one gives orphans. Audit anchors (`audit-anchors/<tenant>/<date>.json`) sit in their own bucket and are "not restored from backup" (runbook section 2).
- After a restore, deleted tenants must be re-deleted (runbook step 7); there is no tool and no deletion (C1).
- Retention knobs customers will ask for (design files, runs/traces, audit, export TTL 7 d constant at `org_export.py:23`, outbox 7 d at `outbox.py:31`, backup lifecycle suggested 35 d): none configurable per install or organisation.

## Findings

| ID | Severity | Finding | Evidence | Recommendation (files to change) |
|---|---|---|---|---|
| ONP-C-01 | High | No organisation deletion and no user erasure/anonymisation, although SECURITY.md and the offboarding runbook promise them. On-prem DPO and contract exit need a tested path | `docs/platform/SECURITY.md:12`; `tenant-offboarding.md` step 5; no code (grep in C1); `routers/members.py:58` | New `services/api/src/bomagent_api/routers/organizations.py` + service: `DELETE /v1/organizations/{id}` (owner, confirm-by-name, tenant-context cascade incl. object prefix, KB vectors); `pseudonymise_user` for `created_by` columns and audit `actor_id`; tests `services/api/tests/test_org_delete.py` |
| ONP-C-02 | High | Audit log keeps `source_ip` and `actor_id` with no retention or truncation path; clashes with Art. 17 and works-council expectations (DE/FR) | `versions/0001_foundation.py:73`; `audit.py:84`; DECISIONS_LOG SEC-04 open | Configurable IP mode (`off`, `truncated`, `full`) in `bomagent_common/audit.py` and `request_origin.py`, hashed value so the chain stays verifiable; document in `docs/platform/SECURITY.md` |
| ONP-C-03 | High | Org export omits uploaded design files, KB document bodies and the member list; not usable as full portability or exit package | `services/kb-indexer/src/bomagent_kb_indexer/export.py:11-12` | Extend that file to stream objects under `tenants/{id}/` with a sha256 manifest, add `members.json`; tests in `services/api/tests/test_org_export.py` |
| ONP-C-04 | High | No retention enforcement for customer data although "retention configurable per organization" is promised; on-prem IT will want purge of runs/files/traces and configurable audit retention | `SECURITY.md:12`; constants only in `outbox.py:31`, `org_export.py:23` | Migration after `0017` adding retention settings to `tenancy.tenants`; sweep in the maintenance loop (`bomagent_common/audit_anchor.py` already runs a "maintenance sweep"); UI in `SettingsScreen.tsx`; keys in `locales/*.json` |
| ONP-F-01 | High | Altium, OrCAD, Allegro native files rejected; these are the main EDA tools for the target customers, so users must export by hand | `registry.py:25-47`; `FORMATS.md:10-11,34` | FEAT-12 (Altium first); meanwhile per-EDA export how-tos linked from the unsupported hint in `ProjectScreen.tsx` and `locales/*.json` (`unsupported.altium`) |
| ONP-F-02 | High | No part-number mapping, alternates, lifecycle, RoHS/REACH or cost; output is a bare technical BOM that purchasing and quality cannot release | F2 table; `model.py` BomItem fields | FEAT-05/06/07/08 in `packages/py/bom-core/src/bomagent_bom/model.py`, `packages/py/rules/src/bomagent_rules/core_v1.py`, `kb.parts`, `ItemPanel.tsx`; offline catalogue import first |
| ONP-F-03 | High | Evidence does not leave the screen: exports carry no model/prompt/rule-pack versions, no source-file manifest, no reviewer. For ISO 13485 customers the BOM is the record | `export.py:15-27`; DECISIONS_LOG:171; C3 | FEAT-13: `export.py` + new `GET /v1/runs/{id}/evidence` in `routers/runs.py`; "Reviewed by" per FEAT-04 |
| ONP-F-04 | Medium | No approval or release state; `reviewer` role is cosmetic; a released BOM cannot be told from a draft | `authz.py:22,36`; no status column in `0003...:105-117` | FEAT-04/10: migration adding `status`, `released_by`, `released_at` to `bom.versions`; guard in `services/api/.../services/runs.py` `patch_item`; UI in `BomScreen.tsx` |
| ONP-F-05 | Medium | Review is slow: one line at a time, one new BOM version per save, no bulk edit, no reviewed mark, no next/prev shortcut | `routers/runs.py:288`; `BomTable.tsx` (no selection); `ItemPanel.tsx:63` (4 fields) | FEAT-02/03/04: batch endpoint in `routers/runs.py`; selection column in `BomTable.tsx` |
| ONP-F-06 | Medium | Export fixed to 11 columns, CSV/XLSX; no template, no webhook/ERP/PLM push, no IPC-2581 writer | `export.py:15-27`; webhook grep empty | FEAT-01, FEAT-11: `export.py`, new `routers/webhooks.py` using `outbox.py` |
| ONP-F-07 | Medium | UI is PL/EN only while the target is DE/PL/FR | `lib/i18n.ts:11-22`; two files in `locales/` | FEAT-18: add `de.json`, `fr.json`, key-parity test (new `apps/web/src/lib/i18n.test.ts`), widen `Requirements.output_language` in `model.py` and the API schema |
| ONP-F-08 | Medium | Run dialog exposes thesis concepts (variant A/B, model catalogue) to production designers; no cost/time estimate or egress indicator | `NewRunDialog.tsx:238-290` | FEAT-17: org default in settings, simple mode in `NewRunDialog.tsx`; "stays on this network" for local models via `packages/py/llm/src/bomagent_llm/catalog` |
| ONP-F-09 | Medium | Parse quality invisible before the run: `confidence` and `limitations` not shown, so a missing KiCad sub-sheet silently gives a partial BOM | `model.py` ParsedDesign; no UI use of `confidence` | FEAT-14 in `ProjectScreen.tsx` and file-list API (`routers/projects.py:228`) |
| ONP-C-05 | Medium | Legal pack is SaaS-only (Supabase, Fly, AWS; DPA unreviewed). On-prem needs: statement of roles (vendor not a processor, or under which support-access terms), data-flow diagram incl. optional LLM egress, TOM annex | `docs/legal/DPA_CHECKLIST.md`, `SUBPROCESSORS.md` | Add `docs/legal/ONPREM_DATA_FLOW.md` and an on-prem section in `SUBPROCESSORS.md`; lawyer review |
| ONP-C-06 | Medium | No explicit AI disclosure and no validation material for regulated customers; exports lose the AI marker | `export.py:56`; `SECURITY.md:6` ("future product") | AI-assisted notice in `BomScreen.tsx` title block and export footer; new `docs/platform/VALIDATION_PACK.md` (intended use, limitations, `evals/` evidence, model/prompt/rule change log; ISO 13485 §4.1.6 and IEC 62304 mapping) |
| ONP-C-07 | Medium | Backup/restore documented for SaaS only; on-prem needs one consistent DB + object store + anchor-bucket procedure and a re-deletion tool after restore | `backup-restore-dr.md` sections 2-3; `deploy/` has no backup job | `deploy/compose/backup.sh` (or Helm CronJob), on-prem section in `backup-restore-dr.md`, extend `tools/restore_drill.py` with object-prefix counts |
| ONP-F-10 | Low | No cross-revision BOM diff despite ADR-0021 | `routers/runs.py:269`; `routers/projects.py:167-260` | FEAT-09: endpoint in `routers/projects.py`, UI in `CompareScreen.tsx` |
| ONP-F-11 | Low | Citations are text; no link to open the datasheet page | `ItemPanel.tsx:230-240` | Authenticated document viewer route + download endpoint in `routers/kb.py`; link in `ItemPanel.tsx` |
| ONP-C-08 | Low | LLM request/response per decision not stored; an auditor cannot replay a decision beyond rationale (<= 2000 chars) and citations | `model.py` Provenance.rationale; `routers/runs.py:194` | Optional per-org "store LLM transcripts" flag writing to the tenant object prefix, with retention (ties to ONP-C-04) |
| ONP-C-09 | Low | No privacy-notice or imprint link in the app (SUBPROCESSORS.md "In-app link" says so) | `docs/legal/SUBPROCESSORS.md` | Operator-configurable legal links in `LoginScreen.tsx` and `SettingsScreen.tsx` |
