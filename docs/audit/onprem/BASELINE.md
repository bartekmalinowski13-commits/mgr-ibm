# Baseline before the on-prem night run

Revision: `origin/main` at `7bc1b12` (2026-12-08), integration branch `audit/onprem-2026-12-09` cut from it.
Run: 2026-12-08 22:12-22:18 CET on the owner's Mac (macOS 26, Apple silicon), Python 3.13.13 (uv), Node 25.9.0,
pnpm 10.28.0. Database: a throwaway PostgreSQL **17.11** + pgvector 0.8.7 on `localhost:54329`
(`BOMAGENT_TEST_DATABASE_URL`), because Docker images do not fit the free disk (~2 GB); CI uses pg16 via
Testcontainers. Script: every check below, one log each (kept in the session scratchpad, not committed).

| Check | Command | Result | Note |
|---|---|---|---|
| ruff lint | `uv run ruff check .` | green | |
| ruff format | `uv run ruff format --check .` | green | |
| mypy --strict | `uv run mypy -p ... (16 packages)` | **red on macOS**, green with `--platform linux` | 3 `unreachable` errors in `bomagent_cad/sandbox.py:109`, `_sandbox_child.py:29,43` (Linux-only branches); CI runs on Linux. Comparison uses `--platform linux`: "Success: no issues found in 175 source files" |
| import-linter | `uv run lint-imports` | green | |
| biome | `pnpm run lint` | green | |
| package lint | `pnpm -r --if-present run lint` | green | |
| tsc | `pnpm -r --if-present run typecheck` | green | |
| pytest (unit + integration + isolation, with coverage) | `uv run pytest -m 'not smoke and not e2e' --cov` | **14 failed**, 1290 passed, 16 skipped, 7 deselected; total coverage 93 % | all 14 failures are environment-specific, see below |
| isolation suite | `uv run pytest -m isolation` | green: 50 passed | DB-level suite, runs against the local pg17 |
| vitest | `pnpm -r --if-present run test` | green: web 231, api-client 6, infra 36 | |
| gitleaks (history) | `gitleaks git --redact .` | **2 findings**, both false positives | 440 commits; see below |

## Pre-existing red, classified

1. `services/ingest-worker/tests/test_scanner.py::test_clamd_unix_socket`: `OSError: AF_UNIX path too long`. macOS limits
   socket paths to 104 bytes and the pytest temp path is longer. Environment, not code.
2. `services/kb-indexer/tests/test_extract_sandbox.py::test_memory_limit_is_an_extraction_error`: "DID NOT RAISE".
   macOS does not enforce `RLIMIT_AS`, so the memory limit of the extraction sandbox never trips. Environment, but
   it also means the sandbox's memory bound is Linux-only (relevant for on-prem: the product must run on Linux hosts).
3. 12 tests in `tests/tools/test_pilot_llm_key.py` and `tests/tools/test_pilot_llm_setup.py`: the scripts resolved
   the **real** `flyctl` installed on this machine (`/opt/homebrew/bin/fly`) instead of the test shims (stderr shows
   real flyctl messages such as "no access token available"). On CI no real `fly` exists, so the shims win. This is
   an environment effect, but also a **test-hermeticity risk**: on a developer machine that is logged in to Fly, these
   tests would call the real CLI. Recorded as finding ONP-D-08 in `02_AUDIT_EN.md`.

## gitleaks findings (both false positives, pre-existing)

| Rule | File:line | Commit | Why false positive |
|---|---|---|---|
| generic-api-key | `services/api/src/bomagent_api/services/projects.py:330` | `47fe80b6` (2026-12-08) | the match is a variable name next to `object_key` (an object-store key), not a credential |
| generic-api-key | `services/api/tests/conftest.py:25` (file no longer exists) | `b63d54a6` (2026-11-10) | a test constant starting with `test` |

Comparison rule for the night: **no new gitleaks finding** (fingerprints other than these two), no new failing test
outside the 14 above, all other checks stay green.

## Final verification (end of night)

Filled in at the end of the run: same commands on the integration branch, table check | baseline | now.

Run 2026-12-09 03:08-03:16 CET, same machine, same database, same script. Python checks on `5efe73a` (all tasks except
T-28, which only touches `apps/web`); biome, tsc and vitest re-run on `3a512ea` after merging T-28.

| Check | Baseline (`7bc1b12`) | Now (integration) |
|---|---|---|
| ruff lint / format | green / green | green / green |
| mypy `--platform linux` | green, 175 files | green, 179 files |
| import-linter | green (4 contracts) | green (4 contracts) |
| biome | green (1 warning, 1 info) | green (same 1 warning, 1 info) |
| package lint, tsc | green | green |
| pytest (all, coverage) | 14 failed, 1290 passed, 16 skipped; 93 % | **2 failed**, 1675 passed, 19 skipped; 93 % (12963 statements) |
| isolation suite | 50 passed | 157 passed, 3 skipped (HTTP-level suite added) |
| vitest | web 231, api-client 6, infra 36 | web 265, api-client 6, infra 36 |
| gitleaks (history) | 2 findings (false positives) | no leaks (501 commits; reviewed false positives in `.gitleaksignore`) |
| thesis pin test | n/a (added tonight) | green; `expected-hashes.json` changed only inside Task 1 (`717a9e2`, `301a8dd`) |

The 2 remaining failures are baseline items 1 and 2 (macOS socket path length, macOS does not enforce
`RLIMIT_AS`). The 12 `tests/tools` failures of item 3 are fixed by T-19. No new failing test, coverage unchanged.
`git diff origin/main --stat -- docs/adr docs/platform`: only additions (ADR 0022-0025 + index rows, an additive
section 6 in `runbooks/local-models.md`, the scope note in `runbooks/README.md`, new `runbooks/onprem/*`).

## Final verification after waves 2 and 3 (2026-12-20)

Run 2026-12-20 23:15-23:25 CET on the integration HEAD `1acdaba` (all 37 plan tasks merged), same machine, a fresh
throwaway Postgres 17 + pgvector on `localhost:54329` (`lc_messages=C`), checks per `04_VERIFICATION_CHECKLIST.md`.

| Check | After wave 1 (`3a512ea`) | Now (`1acdaba`) |
|---|---|---|
| ruff lint / format | green / green | green / green (459 files) |
| mypy `--platform linux` | green, 179 files | green, 185 files |
| import-linter | green (4 contracts) | green (4 contracts) |
| biome, package lint, tsc | green (1 warning, 1 info) | green (same 1 warning, 1 info) |
| pytest (all, coverage) | 2 failed, 1675 passed, 19 skipped | 3 failed, 1890 passed, 17 skipped |
| coverage gate | green | packages 96.4 %, services 92.0 %; first run: all-in-one 96.47 -> 95.13 % and ingest-worker 92.95 -> 92.41 % below the baseline; after the tests in `4476c1f`: packages 96.4 %, services 93.1 % (all-in-one 98.05 %, ingest-worker 97.71 %), gate green |
| isolation suite | 157 passed, 3 skipped | 163 passed, 3 skipped |
| vitest | web 265 | web 303 |
| thesis pin test | green | `expected-hashes.json` unchanged |

The 3 failures: the 2 known macOS items (socket path length, `RLIMIT_AS`) and
`tests/deploy/test_helm_values.py::test_config_mirrors_the_compose_bundle` (T-38 added `BOMAGENT_QUEUE_NOTIFY` to the
compose bundle but not to the chart), fixed in `33dad67`. Re-run on `4476c1f`: 2 failed (the macOS items), 1983 passed,
17 skipped. The baseline file was not lowered (and not raised from macOS numbers: CI on Linux is the reference).
