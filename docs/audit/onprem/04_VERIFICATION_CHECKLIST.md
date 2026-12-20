# Verification checklist

Used twice: per task before its branch is merged into `audit/onprem-2026-12-09`, and once for the whole integration
branch at the end of the night. A box is ticked only with evidence (command + output tail in the task report or in
`PROGRESS.md`). "Baseline" = `BASELINE.md` (14 known macOS environment failures, 2 known gitleaks false positives).

## Per task (gate before merge)

- [ ] Brief read; the diff stays inside the task's files (or the report explains each extra file).
- [ ] Tests were written first: the report shows the RED run (command + failing output) and the GREEN run.
- [ ] Focused tests green; the suites named in the brief green.
- [ ] `uv run ruff check` and `uv run ruff format --check` clean on touched paths.
- [ ] `uv run mypy --platform linux -p <pkg>` clean for every touched Python package.
- [ ] `uv run lint-imports` clean (module boundaries).
- [ ] Web tasks: `vitest`, `typecheck`, `biome` clean.
- [ ] Thesis pin test (`packages/py/cli/tests/test_experiment_frozen.py`) green without changes to its expected values.
- [ ] Isolation suite (`uv run pytest -m isolation`) green when the task touches the API, DB access or storage.
- [ ] No secret value in code, tests, logs, error messages or reports (placeholders only).
- [ ] Defaults for `local`/`test`/`dev` unchanged unless the task says otherwise; CI all-in-one job unaffected.
- [ ] New settings use the `BOMAGENT_` prefix and are documented in the module README.
- [ ] Data-changing operations emit an audit event; new HTTP errors are problem+json.
- [ ] No new cloud dependency on the on-prem path (no new SaaS endpoint, SDK call or default URL outside the allowlist).
- [ ] Task reviewer (separate agent) verdict: spec compliant and quality approved, or every Important finding fixed
      and re-reviewed.
- [ ] Commits: Conventional Commits, English, author `bartekmalinowski13@gmail.com`, Co-Authored-By line.
- [ ] Merge with `--no-ff` into the integration branch; the focused suites re-run on the integration HEAD after merge.

## Whole branch (end of night)

- [ ] `run_checks.sh` on the integration HEAD: ruff, ruff format, mypy (`--platform linux`), lint-imports, biome,
      pnpm lint, tsc, pytest (all, with coverage), isolation suite, vitest.
- [ ] Compared with the baseline: no new failing test (the 14 known macOS environment failures may remain; tasks
      that fix some of them are listed); coverage not lower than the baseline.
- [ ] `gitleaks git --redact`: no fingerprint that is not in the baseline.
- [ ] Thesis pin test green; `evals/experiments/frozen/expected-hashes.json` unchanged since Task 1.
- [ ] ADRs 0022-0025 still Proposed; no existing ADR or `docs/platform/` file changed (`git diff origin/main --stat -- docs/adr docs/platform`).
- [ ] `docs/DECISIONS_LOG.md` lists every assumption taken tonight.
- [ ] READMEs updated for every module whose interface or settings changed.
- [ ] `PROGRESS.md` row for every task (merged / blocked / not started) with evidence.
- [ ] Privacy: `git config user.email` is the private address; `git log origin/main..HEAD --format=%ae | grep -i dac` empty;
      active `gh` account is the private one.
- [ ] Integration branch pushed; DRAFT PR to `main` opened (not merged).
