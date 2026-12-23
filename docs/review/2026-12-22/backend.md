# Backend audit (main 7bc1b12)

No Critical finding. Tenant isolation, RLS and authorisation of the new revision routes hold up.

Repro script: `backend/test_audit_repro.py` (run from the repo root):
`BOMAGENT_SEED_SAMPLES=false BOMAGENT_TEST_DATABASE_URL=... PYTHONPATH=services/api/tests PYTHONDONTWRITEBYTECODE=1 uv run --no-sync pytest -s -p no:cacheprovider -p bomagent_testing.fixtures -c pyproject.toml <script>`
(both tests only print the behaviour; they pass while the bugs exist).

## Findings

### B1 - Important - Deleting the bad file leaves every other file "failed" for good
- Where: `services/api/src/bomagent_api/services/projects.py:233-285` (`delete_file` queues no ingest).
- Trigger -> result: a draft holds a good design; one broken or conflicting sheet is uploaded. The ingest parses the whole revision, so ALL files become `failed`. The user deletes the bad file: the rest stay `failed`, the version is never `ready`, no run can be started on it. Only re-uploading each remaining file helps. In a "new version" this also hits the copied, previously good files; `latest_ready` then silently falls back to the old version when no `revision_id` is sent.
- Mirror case (by reading): deleting a required sheet leaves the others `parsed`, the version "ready", and the run fails later with `ParseError: run failed`.
- Evidence: reproduced (`test_delete_bad_file_leaves_others_failed`): after DELETE 204 the ingest queue has 0 messages and 4 ECG files remain `failed`. Not changed on origin/audit/onprem-2026-12-09 (its `delete_file` only removes queued outbox rows).
- Fix: in `delete_file`, when files remain, set them to `uploaded` and enqueue `file.uploaded {project_id, revision_id}` in the same transaction, then `deliver_now`. Test first.
- Owner: no. Size S.

### B2 - Important - Cancel does not stop the run: it keeps calling the LLM and blocks everyone else's runs
- Where: `services/agent-worker/src/bomagent_agent_worker/handler.py:305-319` (`_progress` ignores that 0 rows matched), `services/api/src/bomagent_api/services/runs.py:315-338` (docstring says only the current step finishes - not true); single consumer: `services/all-in-one/src/bomagent_allinone/app.py:338-354` (`max_messages=1`, one task per queue).
- Trigger -> result: user cancels a slow or wrong run. The worker runs the whole pipeline to the end, pays for every call, discards the result. Until then no other run of ANY organisation starts. The cancelled run no longer counts against the concurrency quota, so more can be queued behind it.
- Evidence: reproduced (`test_cancelled_run_keeps_calling_the_model`): cancel during the first model call, 5 more `mpn_select` calls followed.
- Fix: when `_progress` updates 0 rows, set a `cancelled` flag that `AgentContext.ask` checks before every call (same path as the budget stop); keep the metering. Fix the docstring.
- Owner: no. Size S/M.

### B3 - Important (owner decision) - Open sign-up has no deployment-wide or per-person spend limit
- Where: `services/api/src/bomagent_api/plans.py:36-41` (`pilot`: 200 runs and EUR 50 LLM per organisation per month; `MAX_OWNED_ORGANIZATIONS = 3`).
- Trigger -> result: one account gets 3 x EUR 50 per month; every further e-mail address gets the same. Nothing in the app limits the total. KB embeddings are not metered at all.
- The only global brake is the LiteLLM virtual key (`tools/pilot-llm-key.sh`, default budget 20), which the runbook marks "optional" (`docs/platform/runbooks/llm-gateway-pilot.md:62`, needs a gateway `DATABASE_URL`). With the master key there is no cap. With the virtual key, one abuser exhausts it and every run (the supervisor's too) fails with a gateway 4xx. The key also expires after 75 days.
- Evidence: code and runbook read. The live configuration could not be checked.
- Fix: owner checks that the app uses a virtual key with a budget and expiry date (`/key/info`), and sets a provider-side spending limit; after the test, close public sign-up or add a deployment-wide monthly budget setting checked in `check_new_run`.
- Owner: yes (keys, Supabase dashboard). Code part S.

### B4 - Minor - The pilot runs one BOM run at a time for all users
- Where: `services/all-in-one/.../app.py:338-354`; reaper `services/api/src/bomagent_api/maintenance.py:80-81` (queued > 3600 s -> `failed`).
- Trigger -> result: two testers start "Both and compare": the fourth run waits for three others (INSTRUKCJA promises 5-8 min, for one user alone). With a longer backlog, queued runs are failed as `TimeoutError: run did not finish in time` without ever starting.
- Evidence: code read; not load-tested.
- Fix: start 2-3 `runs` consumers (`PostgresQueue` claims with SKIP LOCKED, so this is safe); check DB pool size (5+5) and provider rate limits with it. Size S. Owner: no (deploy to take effect).

### B5 - Minor - Organisation export does not know about design versions
- Where: `services/kb-indexer/src/bomagent_kb_indexer/export.py:44-50`.
- Trigger -> result: after ADR-0021 the GDPR export has no `projects.revisions`, no `revision_id` on files or runs and no `input_files`; copied files appear as unexplained duplicates, and a BOM cannot be traced to its version.
- Evidence: code read (file not touched by #136).
- Fix: export revisions, add `revision_id` to FILE_COLS and `revision_id, input_files` (without object keys) to RUN_COLS. Owner: no. Size S.

### B6 - Minor - Lock order: ingest write-back can deadlock with a replace or delete
- Where: `services/ingest-worker/src/bomagent_ingest/handler.py:287-304` locks file rows `FOR UPDATE` first, then the revision `FOR SHARE`; upload and delete lock the revision first, then the file (`projects.py:265-267`, `:340-342`).
- Trigger -> result: replacing or deleting a file in the instant the parse verdict is written: Postgres aborts one side (500 to the user, or the message is retried only after the 600 s visibility timeout, files stay "uploaded").
- Evidence: by reading only; narrow window, not reproduced.
- Fix: take the revision `FOR SHARE` before locking the files. Owner: no. Size S.

### B7 - Minor - Minors of the 2026-11-18 API review that are still on main and not recorded as deferred
M1 corrected BOM versions keep the parent's `id`/`created_at` (`services/runs.py`, `patch_item`); M2 `create_run` checks the model before the idempotency replay; M3 unguarded `store.delete` after commit in `upload_file` (500 although the upload succeeded); M4 object upload while holding the tenant lock; M6 `outbox.deliver` holds a transaction while `PostgresQueue.send` opens a second connection (pool stall under ~10 concurrent sends). Read again on main; not reproduced. Only M3 is worth doing before the test (S: use `delete_objects`).

## Open PRs
- #91 `fix/sso-membership-owner`: both defects are still on main (`auth.py:327-335` re-joins on every request; `routers/sso.py:140-171` upserts `failed`/`enforce=false`). Neither is reachable on the Supabase pilot (no Cognito: no `identities` claim, SSO cannot become active), so not needed before the test. `git merge-tree`: conflicts only in `docs/DECISIONS_LOG.md` and `services/api/README.md`; `openapi.json`/client auto-merge (regenerate to be sure). Owner review (auth/sso). Size S.
- #94 `fix/ops-deploy-owner`: both defects are still on main (gateway CMD binds `::` only; `tools/deploy.sh` runs `cdk deploy` before migrations). AWS only for the deploy order; the Fly pilot works over IPv6. Conflicts only in `docs/DECISIONS_LOG.md` and `docs/adr/README.md`. Its ADR number 0019 is now taken: renumber to 0022. Owner (deploy/*). Size S.

## Checked and fine
- `projects.revisions` has forced RLS via `tenant_table_rls`, composite (tenant, project, id) FKs for files and runs, no DELETE grant, guard triggers.
- New revision routes: role checks on all, foreign ids give 404, sample projects refuse writes, problem+json errors, list is cursor-paginated.
- Freeze races: upload vs first run and two concurrent first runs serialise on the tenant and revision row locks; the manifest is read under the lock.
- Copy-while-uploading: a new revision is only made when no draft exists, so its source is frozen.
- Shared objects: deleting a draft file or replacing it keeps objects other versions use; project delete removes distinct keys under the tenant prefix only, and is refused during an active run (a cancelled-but-still-executing run is not counted, see B2).
- Storage quota counts a shared object once; replacing a shared file does not credit its bytes.
- Audit events exist for revision create/freeze/rename and file upload/delete (project creation's v1 has only `project.created`).
- Rerun uses the original revision (the "latest" option is a recorded follow-up); exports carry the revision column, manifest omission is recorded.
- Late ingest verdicts do not overwrite a frozen revision; samples are one frozen v1 and still get their first verdict.
- Parser with the test pack files (reference CSV or .md uploaded along with the KiCad files) picks KiCad and parses; 17 sample datasheets match the pack.
- Run takeover/reaper: heartbeat, compare-and-swap on `started_at`, reaper grace longer than redelivery + resume window.
- SSE streams are capped per user and organisation.

## Not verified
- Live pilot configuration (virtual key and budget, whether `seed-kb` ran, deployed commit).
- GPT-5.4/6.x reasoning models under the 100k TPM deployments: each call reserves about 7-10k tokens and up to 8 run in parallel, so 429 -> failed run is plausible (only 2 retries, waits capped at 30 s). One trial run of the EMG project per model would settle it.
