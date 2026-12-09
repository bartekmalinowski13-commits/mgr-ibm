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
| 5 | T-09 | A | `feat/T-09-fs-object-store` | review approved (0 Important), fixing 5 Minor | | platform-common 176, services 390 (2 known macOS), isolation 50 passed (implementer) |
| 6 | T-03 | B | `feat/T-03-allinone-oidc-csp` | merged | `cc1ca8f` | all-in-one 91 + api 273 passed (implementer); on integration all-in-one + pin 96 passed; review: 1 Important (CSP directive injection through the issuer URL, reproduced by the reviewer) fixed in `d0ccb43` and spot-checked by the orchestrator (7 URLs); redirect URI now required outside local/test |
| 7 | T-31a | C | `feat/T-31a-spa-generic-oidc` | merged | `fcb07b3` | web vitest 248 passed on integration, tsc clean, biome = baseline (1 warning, 1 info); review approved, 7 Minor; dev-issuer origin binding, cache eviction, replay/error/refresh tests and README fixed in `4a1129e`; open Minors: runtime guard for `/config.json`, retry on transient refresh error, `replaceState` after callback |
| 8 | T-04b | B | `feat/T-04b-egress-wiring` | in progress | | |
| 9 | T-05 | A | | pending | | |
| 10 | T-10 | - | | pending | | |
| 11 | T-11 | - | | pending | | |
| 12 | T-06 | B | | pending | | |
| 13 | T-18 | C | `chore/T-18-http-isolation` | implemented (`82a3374`), in review | | isolation 134 passed / 3 skipped; 67 routes: 40 cross-tenant probes all 404, 0 leaks (implementer) |
| 14 | T-13 | - | | pending | | |
| 15 | T-15 | - | | pending | | |
| 16 | T-17 | - | | pending | | |
| 17 | T-19 | - | | pending | | |
| 18 | T-25 | - | | pending | | |
| 19 | T-26 | - | | pending | | |
| 20 | T-27 | - | | pending | | |
| 21 | T-28 | - | | pending | | |
| 22 | T-22 | - | | pending | | |
| 23 | T-23 | - | | pending | | |
| 24 | T-24 | - | | pending | | |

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
- 02:21 usage limit reset; resumed. Disk down to ~530 MB free (macOS update snapshot); `uv cache prune` run. T-03 merged 02:35; T-18 in review; T-04b dispatched.
