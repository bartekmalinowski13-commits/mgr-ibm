# Night run state (on-prem audit, 2026-12-08/09)

Single source of truth for "where are we, what is next" if a session has to resume the night run.
Brief: the owner's prompt (Polish), kept outside the repo. Rules: `CLAUDE.md` + section 1 of the brief.

- Integration branch: `audit/onprem-2026-12-09` (local worktree `.claude/worktrees/audit-onprem`).
- Started: 2026-12-08 22:08 CET. Hard limits: 06:30 no new tasks, 07:00 morning summary ready.
- Test database: a throwaway Postgres 17 + pgvector on `localhost:54329` (superuser `postgres`, trust auth,
  data dir in the session scratchpad). Restart if gone:
  `LC_ALL=C pg_ctl -D <datadir> -o "-p 54329" -w start` (initdb `-U postgres --auth=trust` first if the dir is gone);
  tests use `BOMAGENT_TEST_DATABASE_URL=postgresql+psycopg://postgres@localhost:54329/postgres`.
- Disk is tight (~2 GB free): git worktrees are cheap (uv/pnpm hard links), Docker images are not; prefer the
  local Postgres over Testcontainers.

## Phase status

| Phase | Status | Output |
|---|---|---|
| 0 Setup + baseline | done | `BASELINE.md` |
| 1 Questions and assumptions | done | `01_QUESTIONS_AND_ASSUMPTIONS.md`, rows in `docs/DECISIONS_LOG.md` |
| 2 Audit | done | `evidence/*.md`, `02_AUDIT_EN.md`, `02_AUDIT_PL_SUMMARY.md`, ADR drafts 0022-0025 |
| 3 Tasks, checklist, plan | done | `03_TASKS.md`, `04_VERIFICATION_CHECKLIST.md`, `docs/plans/2026-12-09-onprem-night-run.md`, `ORCHESTRATOR_PROMPT.md` |
| 4 Execution | done (24/24 merged) | `PROGRESS.md` (per-task status, merge commits, evidence) |
| Final verification, push, draft PR | done | `BASELINE.md` (comparison section) |
| Morning summary (PL) | done | `MORNING_SUMMARY_PL.md` |

## Decisions taken at the start (owner was asked, did not object, said "install and go")

- Superpowers plugin installed with `--scope local` (this repo only); skills read from the plugin cache.
- Phase 4 is orchestrated in-session (no headless `claude -p`), implementation by Sonnet subagents.
- `just` and `gitleaks` installed via Homebrew; OrbStack is running but images are avoided (disk).
- At the end: push the integration branch and open a DRAFT PR to `main` (private account), no merge.
- A one-off scheduled task `mgr-ibm-nocny-audyt-wznowienie` fires 2026-12-09 03:40 to resume if this
  session stopped (usage limit). Heartbeat file: `.claude/worktrees/audit-onprem.heartbeat` in the main checkout.

## Next step

Phase 4 per `ORCHESTRATOR_PROMPT.md`: read `PROGRESS.md`, continue with the first task that is not merged.
Lane worktrees: `.claude/worktrees/onprem-lane-{a,b,c}`; SDD workspace (briefs, reports, reviews):
`.superpowers/sdd/2026-12-09-onprem-night-run/` in the integration worktree. A task branch that has commits but
no review file needs a review before merge; one with a review but no merge needs the gate and the merge.
