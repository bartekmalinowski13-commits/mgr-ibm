# Audit: agents-ci (core correctness, CI/supply chain, public docs)

Base: main 7bc1b12. Read-only; scripts and CI logs in agents-ci/. All core runs offline with the fake model
and the package datasheets; no real-model behaviour was verified.

## Findings

### C1. Critical. Designer's MPN is deleted when the schematic uses another common field name
- File: `packages/py/agents/src/bomagent_agents/registry.py:20-25` vs `packages/py/bom-core/src/bomagent_bom/grouping.py:26-37`.
- Trigger: KiCad symbol carries the MPN in `Mfr. Part #`, `PartNumber`, `Part Number`, `MFR_PN`, `Manufacturer_Part_Number`, `MFR PN`, `MFN PN` or `MP`.
  Grouping reads all of them; the evidence guard trusts only `MPN` and `Manufacturer Part Number`.
- Result: B ends with an empty MPN plus "output: MPN ... is in no retrieved evidence and was discarded". A discards it at `extract_group`
  and replaces it with a part picked from the KB. Each discard also counts as an attempted hallucination (primary metric H2).
- Evidence: `agents-ci/mpnfield.py` (emg-sensor with U1's field renamed): 5 of 5 alternative names tried lose the MPN in B and are replaced in A.
- Fix: `design_mpns` uses `c.field(*MPN_FIELDS)`; same in `cli/main.py` `_execute` (`design_mpns={c.field("MPN")...}`). Test per field name. S.
- Affects experiment: yes, for designs using those names. Not on the onprem branch. No owner action.

### C2. Critical (first-time path). The test instructions promise an R6 warning that variant B can never produce
- File: `packages/py/rules/src/bomagent_rules/core_v1.py` (no value-vs-MPN rule); INSTRUKCJA.md "Dalej" and "Znane ograniczenia".
- Trigger: wearable-spo2-ecg, R6 = 4k7 with `RC0603FR-0710KL` (10k).
- Result: B's only findings are `manufacturer.present` (C5, C6) and the IEC battery review. Nothing on R6. R6 has an MPN, so B makes no
  LLM call for it and repair sees no error; a real model changes nothing in B. A's LLM validator may or may not report it (not verified).
  Instructions say "walidacja powinna to wychwycić" and "błędny MPN w R6 jest zgłaszany".
- Evidence: offline run `agents-ci/run.log` (wearable, variant B); rule pack and `fan_out` read end to end.
- Fix, either: (a) owner corrects the two sentences in INSTRUKCJA.md (S, no code); (b) add a WARNING rule decoding the value from
  chip-resistor MPNs (Yageo RC at least), so repair is not triggered; bump pack to core@1.1.0; add PL/EN finding template (M).
- Affects experiment: (b) yes (B validation, false alarms, `wrong_plausible_mpn` is declared "beyond rules" in `injection.py`); pre-registration
  is still a draft, so do it before `prereg-v1` or not at all. Owner decides (a) or (b).

### I1. Important. Variant B findings point at the wrong BOM line (BioAmp in the test package)
- File: `bom-core/grouping.py:112` sorts by `min(refdes)` (lexicographic: {R2,R4,R10} sorts as R10); `variant_b.py` `assemble` renumbers in natural
  order but leaves `finding.line` unchanged; `apps/web/src/screens/BomTable.tsx:37` matches `f.line === item.line || refdes`.
- Result: on BioAmp 6 lines move; e.g. the error "BPFC_R is not a valid resistor value" (R12) also shows on the R11 row, R6's on the 1M group.
- Evidence: `agents-ci/linebug.py`: 7 findings whose line holds other designators. Other package and sample projects: 0 moved lines.
- Fix: `natural_key(min((c.refdes for c in kv[1]), key=natural_key))`, which makes renumber a no-op; test with {R2,R10}+{R3}. S.
  Already stored runs keep wrong numbers until re-run. Does not change metrics (matching is by designator).

### I2. Important. Variant A never sees the schematic's MPN, then overwrites it (fairness)
- File: `variant_b.py:61-72` (`choose_mpn` payload has no `mpn`/`manufacturer`), `variant_a.py` `fan_out` (all non-DNP lines), `apply_choice`.
- Result: A must re-guess part numbers printed in the design; a non-empty guess replaces them. In wearable, C7 (CL10B104KB8NNNC) and C1-C4
  (GRM188R71H104KA93D) give the model identical line data. This handicaps A on `acc_mpn` and, because each re-confirmation is an "agent MPN decision",
  enlarges A's denominator of `attempted_mpn_hallucination_rate` relative to B's (only MPN-less lines).
- Evidence: code path; fake A replaced C1-C3 schematic MPNs (the choice itself is the heuristic's; the overwrite is the code's).
  METODYKA section 1 says A selects for all lines, but not that the file's MPN is withheld.
- Fix: owner decision before freezing the pre-registration: pass `mpn`/`manufacturer` in the line payload, or keep parser MPNs in A, or document it.
  Changing the payload invalidates recorded runs. S. Affects experiment: yes.

### I3. Important. Known limitation R3/R4 not merged with R1/R2 (B only)
- Source: `variant_b.py` `normalize_group` runs before MPN selection; `assemble` only calls `renumber`, nothing regroups.
- Result: respiration B line F1 96.8 %, `acc_quantity` 93.3 %. In the fake run A also kept two lines (its compose only echoes).
- Safe fix: merge in `assemble` only lines equal on kind, normalised value, ratings, footprint, MPN, manufacturer, DNP; keep both citation lists;
  re-point finding line numbers. M, not tiny (ratings are not stored on `BomItem`, so recompute them or merge on the raw value).
- Affects experiment: yes, raises B's line F1 only. Recommend leaving for the pilot; decide with the pre-registration.

### I4. Important (CI). Red pull requests can be merged into main
- Branch protection: only `tenant isolation (blocking)` is required; `strict=false`, `enforce_admins=false`, no review rule.
  #139 and #140 are red on lint/tests and still mergeable ("unstable").
- Fix (owner, GitHub settings): require `static`, `python-tests`, `contract`, `typescript`, `security`. S.
- Related, public repo: private vulnerability reporting is off (`private-vulnerability-reporting.enabled=false`) although `SECURITY.md` tells
  reporters to use it; Dependabot alerts and security updates are disabled. Owner, S.

### I5. Important (CI). Why dependabot #139 and #140 fail
- #139 (npm): both failing jobs stop on one Biome format diff in `apps/web/src/lib/bomView.ts` (`CsvColumn` union must be on one line).
  Fix: `pnpm biome format --write apps/web/src/lib/bomView.ts` on that branch. S. Typecheck, vitest, build, E2E did not run after the stop: unverified.
- #140 (uv): three separate breakages:
  1. mypy 2.4.1 -> 2.5.0: `services/api/src/bomagent_api/services/members.py:126` `Member(**(before | {"roles": roles}))` (3 arg-type errors). S.
  2. pypdf 7.1.0 -> 7.4.1: `test_hostile_inputs.py::test_pdf_cells_in_one_text_object_footer_and_unknown_dnp` fails with "no BOM table found".
     This is a PDF BOM parsing regression, not a test nit: hold pypdf or fix `cad-parsers/pdf_bom.py`. M.
  3. fastapi 0.162.7 -> 0.168.3: committed `openapi.json` drifts (`"format": "binary"` gone from upload fields); regenerate (`just openapi`)
     and check the TS client. S.
  E2E and image jobs were skipped because lint failed; langgraph 1.3, httpx 0.29, uvicorn 0.58 are therefore unproven. Do not merge as is.

### M1. Minor (CI). Green runs that check nothing or cannot fail
- `nightly-evals` is green every night with every evaluation step skipped (no secrets); documented in the workflow, but the public Actions tab
  reads as "real-model evals pass". Disable the schedule until secrets exist, or rename. S, owner.
- Report-only by design: Bandit (`sast.yml`, `|| true`), Trivy image scan (`exit-code: 0`), ZAP (`-I`).
- `pr.yml` contract and cdk jobs still `echo` and succeed if `openapi.json` / `infra/cdk/package.json` disappear; make them fail. S.

### I6. Important (docs). Public docs contradicted by the code or stale
- `README.md`: claims DWG input (not implemented; STATUS says it needs spikes and an ADR); "18" ADRs (there are 21); says application code
  "is created according to ROADMAP" and the map omits `apps/`, `services/`, `packages/`; no link to the live pilot or `just demo`. S.
- `docs/adr/README.md`: "Status of all: Accepted (2026-11-09)", but 0017 and 0018 are Proposed, 0016 pends acceptance, 0019-0021 have later dates.
  0017 (Supabase) is what the live pilot runs on: owner should accept or say why not. S, owner.
- `docs/thesis/ARCHITEKTURA_WARIANTOW.md`: A's "agent ekstrakcji wywołuje narzędzia CAD" contradicts `variant_a.py` (A receives the parser's
  component list; METODYKA section 1 says so); module layout `src/variant_a ...` does not exist. S. This is a thesis text.
- `docs/platform/AS_BUILT.md`: "Transactional e-mail: planned, no mail sender in code" is false (`platform-common/mailer.py`, used by
  `services/members.py:220-244`); the Fly pilot row says "configured" and cites `deploy-env.yml`, which is the AWS pipeline. S.
- `docs/HANDOFF.md`, `docs/NEW_SESSION_PROMPT.md`, `docs/OWNER_CHECKLIST.md`: say work sits on an unmerged branch with no PR, and STATUS.md
  opens with "Continue here: HANDOFF"; the checklist says the pilot runs the fake model. Archive or delete (HANDOFF archive was already a known todo). S.
- `docs/thesis/METODYKA.md` section 4 item 2 (rule coverage report) is listed as not done; STATUS 2026-11-16 (TH-06) says done. S.
- `docs/supervisor/raport-postepu.html/pdf` is dated 11 Nov (says AWS not deployed, no pilot): do not send it as current. Owner.
- Relative links: 2 hits from the script, both false positives (Vite entry, prototype JS template).

### M2. Minor. Personal data in a public repo (locations only)
- Commit author e-mails are personal addresses, plus local machine host names (`*.local`, `Mac.home`).
- Branch `origin/audit/onprem-2026-12-09`: a personal address is written in `docs/audit/onprem/04_VERIFICATION_CHECKLIST.md` (commit 6245614)
  and `docs/plans/2026-12-09-onprem-night-run.md` (a69320e). Not on main. Owner decides; history rewrite of main is forbidden anyway.
- No real secrets found on any ref (pattern scan of all history: hits are test fakes). GitHub secret-scanning alerts were not readable.

### M3. Minor. Smaller correctness notes
- `values.py`: `4.7k±5%`, `100nF-50V` do not parse, giving a false `value.parsable` error (and a repair call) in B. S, affects experiment.
- `variant_b.py:92`: the chosen MPN is compared without `strip()`; already recorded as review M8 (2026-11-18), still present.
- `values`/grouping: `1%` and `1.0%` form separate lines. S.

## Run results against reference_bom.csv (offline)
| Project | Deterministic only: line F1 / acc_mpn | B (fake) | A (fake) |
|---|---|---|---|
| emg-sensor | 1.000 / 0.852 | 1.000 / 0.926 | ran |
| respiration-monitor | 0.968 / 0.857 | 0.968 / 0.952 | 0.968 / 0.762 |
| wearable-spo2-ecg | 1.000 / 0.864 | 1.000 / 0.955 | 1.000 / 0.773 |
| bioamp-exg-pill | no reference; 18 lines, parses | 18 lines | 18 lines |
The fake model's MPN choices (e.g. a 10 uF part on 100 nF) are not evidence about real models. They do show that the guard and the B rules
accept any evidence MPN whatever its value (same root as C2).

C5/C6 manufacturer: the schematic gives an MPN but no manufacturer; B's `fan_out` skips lines with an MPN and no rule fills the manufacturer
(it only warns). Extending the fan-out is not a safe small fix (`apply_choice` would also overwrite the MPN); a manufacturer-only path affects
the experiment. Leave as a documented limitation.

## Checked and fine
- DNP R9/R7 kept and flagged; power symbols excluded; multi-unit symbols merged; designators neither lost nor duplicated on the package projects.
- Same value in 0402 vs 0603 stays on separate lines; 100n = 0.1uF grouped; RKM and ferrite `@` values compare correctly.
- Stale-choice re-application (old C1) is fixed: choices keyed by designator set and cleared after validate.
- Deterministic MPN accuracy on emg-sensor is 85.2 %, as INSTRUKCJA states; respiration F1 96.8 % matches its table.
- Manufacturer aliases in metrics handle "Analog Devices / Maxim"; attempted rate is NaN (not 0) without decisions.
- Holm family size fixed at 3, design as unit, seeded bootstrap, exact sign-flip test up to n=16.
- CSV/XLSX export neutralises formulas; CI uses no real LLM keys; actions are pinned to SHAs; `main.yml` deploy jobs are gated off.
- Scheduled codeql, dast-zap, sast, supply-chain runs execute their steps.

## Not verified
Real-model behaviour (incl. whether A flags R6); the live pilot; code-scanning and secret-scanning alerts (API refused);
remaining steps of #139 and E2E of #140; `claude_sdk_a`, LLM cost accounting and `thesis_assets` were not re-audited.
