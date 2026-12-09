# Night-run progress

Plan: `docs/plans/2026-12-09-onprem-night-run.md`. Tasks: `03_TASKS.md`. Gate: `04_VERIFICATION_CHECKLIST.md`.
Integration branch: `audit/onprem-2026-12-09`. Orchestrator: Opus 5.5 (this session); implementers and reviewers:
Sonnet subagents, one per task, in three lane worktrees (`.claude/worktrees/onprem-lane-{a,b,c}`), at most three at
a time. Lane A = platform-common (T-01 → T-09 → T-05), lane B = service `app.py` files (T-02 → T-03 → T-04b → T-06 ...),
lane C = independent tasks.

| Plan task | ID | Lane | Branch | Status | Merge commit | Evidence |
|---|---|---|---|---|---|---|
| 1 | T-21 | C | `chore/T-21-thesis-pin-test` | merged | `672d251` | cli suite 56 passed; pin test 5 passed on integration; tripwire proven (seed, datasheet byte, design byte); review: 1 Important (unpinned yaml/temperature/retrieval/base.py) fixed in `301a8dd` |
| 2 | T-01 | A | `feat/T-01-secret-files` | merged | `8a39182` | test_secret_files 22 passed (RED 18 failed); platform-common+api+all-in-one 472 passed; workers 89 passed (2 known macOS env failures); review: 0 Critical/Important, 4 Minor (case-sensitive both-set check, URL password not percent-decoded) left for follow-up |
| 3 | T-02 | B | `feat/T-02-secure-image-posture` | merged | `2c09abd` | all-in-one 58 passed, api 273 passed (run separately); on integration all-in-one+pin 63 passed, api 273 passed; review: 1 Important (class name for the fs store) + 3 Minor fixed in `591dee2`; posture removed from `/readyz` (see log) |
| 4 | T-04a | C | `feat/T-04a-egress-policy` | merged | `51c955a` | llm + pin test 150 passed; review: 1 Important (dotless numeric hosts like `http://134744072` resolve to public IPs) fixed in `029d2c4`, plus backslash parser differential; spot-checked 17 URLs by the orchestrator |
| 5 | T-09 | A | `feat/T-09-fs-object-store` | merged | `9d97122` | platform-common 180 passed (implementer); on integration platform-common + org export + pin 191 passed, isolation 50 passed, mypy (6 service packages) clean; review approved (0 Important), 5 Minor fixed in `07a515f`/`8863da5` (FIFO, directory keys, long names, dir fsync) |
| 6 | T-03 | B | `feat/T-03-allinone-oidc-csp` | merged | `cc1ca8f` | all-in-one 91 + api 273 passed (implementer); on integration all-in-one + pin 96 passed; review: 1 Important (CSP directive injection through the issuer URL, reproduced by the reviewer) fixed in `d0ccb43` and spot-checked by the orchestrator (7 URLs); redirect URI now required outside local/test |
| 7 | T-31a | C | `feat/T-31a-spa-generic-oidc` | merged | `fcb07b3` | web vitest 248 passed on integration, tsc clean, biome = baseline (1 warning, 1 info); review approved, 7 Minor; dev-issuer origin binding, cache eviction, replay/error/refresh tests and README fixed in `4a1129e`; open Minors: runtime guard for `/config.json`, retry on transient refresh error, `replaceState` after callback |
| 8 | T-04b | B | `feat/T-04b-egress-wiring` | merged | `3627ed5` | on integration: all-in-one + llm + pin 248 passed, api 288 passed; review: 2 Important (SQS queues and anchor bucket could still go to AWS under local-only; Cognito not refused) fixed in `d6bfb38`; `disable_hosted` option added to the catalogue override loader (models.yaml untouched, pin test green); additive section in `docs/platform/runbooks/local-models.md` |
| 9 | T-05 | A | `feat/T-05-audit-ip-mode` | merged | `4a38d02` | on integration: platform-common 193, api 275, isolation 154/3 skipped passed; review approved (0 Important); Minors for follow-up: worker-side default mode, uvicorn access log prints peer IPs |
| 10 | T-10 | C | `feat/T-10-onprem-compose` | merged | `531ab23` | on integration: tests/deploy + all-in-one 124 passed, api 299 passed; review: 2 Critical + 3 Important fixed in `532b3b9` (JWKS URL, shipped catalogue override with hosted models off, volume ownership in the Dockerfile, offline model import, start-up test that builds the real Settings and runs the real egress check), re-review approved; also fixed `egress_problems` demanding an S3 endpoint when the file store is used; not verified: `docker compose config`, image tags, Keycloak vault (no docker tonight) |
| 11 | T-11 | C | `feat/T-11-ops-bundle-airgap` | merged | `dc29011` | cli 70 passed (implementer); cli + OpenAPI 72 passed on integration, lint-imports 4 kept; review: 4 Important fixed in `9ce10f0` (deny-by-default redaction, origin-only URLs, README restored, implicit AWS destinations in airgap-check); redaction spot-checked by the orchestrator (9 variables); open: declare `bomagent-db-migrations`/`sqlalchemy`/`alembic` in cli pyproject (needs `uv lock` online) |
| 12 | T-06 | A | `feat/T-06-api-onprem-switches` | merged | `be44de2` | on integration: api 298 passed, isolation 154 passed (3 skipped), lint-imports 4 kept; orchestrator review: the first version required an expiry on every API key (the web Settings screen would get 422) - fixed in `6b29674`, cap is opt-in and a missing expiry defaults to the cap; upload limit capped at the parsers' 64 MiB `MAX_FILE_BYTES` (start-up warning) |
| 13 | T-18 | C | `chore/T-18-http-isolation` | merged | `0abf725` | isolation 154 passed / 3 skipped on integration; 67 routes, every cross-tenant probe 404, positive controls with the owner's token (reads 2xx/409, writes on a throwaway tenant), 0 leaks; review: 1 Important (no positive control) fixed in `c67bc1d` |
| 14 | T-13 | A | `fix/T-13-maintenance-leader-lock` | merged | `146619b` | api 277 passed (implementer), test_maintenance 11 passed on integration; review approved (0 Important); Minors: PgBouncer transaction pooling breaks session advisory locks (document), unlock-failure path untested |
| 15 | T-15 | B | `feat/T-15-ca-bundle` | merged | `cd1033a` | on integration: all-in-one 104, platform-common 193 passed; orchestrator review: the first version replaced the public roots (EU cloud providers would fail TLS) - fixed in `d49ced6`, default `append`, `BOMAGENT_CA_BUNDLE_MODE=replace` for internal-only; applies to all entrypoints via `bomagent_common.shutdown.serve` |
| 16 | T-17 | A | `chore/T-17-openapi-freshness` | merged | `71b5216` | test green on integration; contract was not stale; tripwire shown (edited version string -> FAIL); test-only change of 49 lines reviewed by the orchestrator instead of a separate reviewer (saving usage) |
| 17 | T-19 | B | `chore/T-19-hermetic-tool-tests` | merged | `cc062c6` | on integration: tests/tools 115 passed (12 failing at baseline; restore-drill integration needs docker, deselected); `gitleaks git` no leaks; the pilot scripts now append /opt/homebrew/bin to PATH instead of prepending it; 2 post-baseline test values also marked inline (`1b205a8`) so a squash merge stays clean; orchestrator review |
| 18 | T-25 | A | `feat/T-25-export-columns-about` | merged | `ed17da0` | on integration: bom-core + pin + OpenAPI 155 passed, isolation 154 passed (3 skipped), TS client equal to generator output (`check-generated`); review approved, default CSV/XLSX checked against the old code; hardening fix `6cc6bb2` (duplicate column ids -> 422, bounded 422 detail) |
| 19 | T-26 | A | `feat/T-26-run-evidence-export` | in progress | | |
| 20 | T-27 | C | `feat/T-27-bom-keyboard` | merged | `b25b7cd` | BomTable tests 12 passed (RED 5 failed first); web vitest 255 passed and tsc clean on integration after the slug fix `39d779f`; orchestrator review (keys ignored while typing and with Ctrl/Meta/Alt, aria-selected cursor, Escape handling); no Playwright/axe run |
| 21 | T-28 | C | `feat/T-28-german-locale` | in progress | | |
| 22 | T-22 | B | `chore/T-22-security-cra` | merged | `8a60a0a` | docs only; orchestrator review: the hosted-service response targets (5/15 working days) had been replaced - restored in `74262a0`, the shorter on-prem targets stay proposals (needs owner); CRA dates and deadlines (Art. 14: 24 h / 72 h / 14 days or 1 month; from 11 Sep 2026; full from 11 Dec 2027) consistent with Regulation (EU) 2024/2847, marked (verify) for legal check; states truthfully: no image signing, no CycloneDX SBOM yet |
| 23 | T-23 | B | `chore/T-23-onprem-runbooks` | merged | `ffa331a` | docs only, 8 runbooks under `docs/platform/runbooks/onprem/` (new files) + 1 link in `deploy/onprem/README.md`; every `BOMAGENT_*` name checked against the code; steps needing a running stack marked "not yet verified"; anchor epoch gap (T-16) stated; orchestrator spot-check (backup order, no secret printed) |
| 24 | T-24 | B | `chore/T-24-docs-drift-index` | in progress | | STATUS.md entry written by the orchestrator at the end |

## Log

- 22:35 wave 1 dispatched (T-21, T-01, T-02).
- 22:40 T-21 merged (`672d251`); T-04a dispatched in lane C.
- 22:45 T-01 and T-04a merged; focused suites on integration: 349 passed. T-09 (lane A) and T-31a (lane C) dispatched.
- Decision (orchestrator): the security posture is NOT added to `/readyz` (unauthenticated: it would tell an attacker
  which protections are off); it is only logged at startup. Deviation from plan Task 3, recorded here.
- 22:50 T-02 and T-31a merged; T-03 (lane B) and T-18 (lane C) dispatched; T-09 in lane A.
- 22:58 usage limit reached in the orchestrator session. State for resumption: T-09 and T-03 implemented on their
  branches, reviews were running (files `task-5-review.md`, `task-6-review.md` in the SDD workspace); T-18 implementer
  was running in lane C (branch `chore/T-18-http-isolation`; if the lane has uncommitted changes and no report file,
  restart the task). Next: read the reviews, fix Important findings, gate, merge T-09 and T-03; then T-04b (lane B),
  T-05 (lane A), and the remaining tasks per `03_TASKS.md`.
- 02:21 usage limit reset; resumed. Disk down to ~530 MB free (macOS update snapshot); `uv cache prune` run. T-03 merged 02:26; T-18 in review; T-04b dispatched.
- 02:33 T-09 and T-18 merged; T-04b and T-05 in review; T-11 dispatched.
- 02:36 T-05 merged; T-04b back to the implementer; T-13 dispatched.
- 02:43 T-13 and T-04b merged; T-11 back to the implementer; T-17 (lane A) and T-15 (lane B) dispatched.
- 02:45 T-11 and T-17 merged; T-06 (lane A) and T-10 (lane C) dispatched; disk ~490 MB free after removing the integration mypy cache.
- 02:54 T-06 and T-15 merged (both corrected by the orchestrator before merging); T-10 back to the implementer; T-19 (lane B) and T-25 (lane A) dispatched.
- 03:00 T-19 and T-10 merged; T-25 in review; T-27 (lane C) and T-22 (lane B) dispatched.
- 03:02 T-22 and T-25 merged; T-26 (lane A) and T-23 (lane B) dispatched; T-27 still running (lane C).
- 03:03 T-27 merged. Found while checking it: the web test that every API problem type has a PL/EN message failed on integration (4 slugs added tonight by T-06, T-09, T-25); fixed on `fix/web-problem-slugs` and merged (`39d779f`), web vitest 255/255. T-28 dispatched (lane C).
- 03:05 T-23 merged; T-24 dispatched (lane B). Also merged `fix/cli-declare-deps` (`1ac78bd`): bomagent-ops dependencies declared, `uv lock` online added only the declarations, `uv lock --check` ok, cli 70 passed, lint-imports 4 kept.
