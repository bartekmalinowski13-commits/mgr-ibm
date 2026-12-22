# Audit fixes 2026-12-22: change list and plan

Findings with evidence: `docs/review/2026-12-22/<area>.md` (signup SU-*, testpack TP-*, backend B*, frontend FE-*, agents-ci C*/I*/M*).
Method: superpowers `requesting-code-review`, `subagent-driven-development`, `test-driven-development`.

## Global constraints
- `CLAUDE.md` rules. No visual redesign, label renames or moved controls: demo videos show the current UI. Adding a missing message is fine.
- No change to prompts, LLM payloads, rule packs, metrics or experiment configuration (thesis comparability), except Task E1/E2 as specified.
- No new dependencies, no migrations, no changes to `docs/platform/*` specification files (runbooks and AS_BUILT are allowed) or accepted ADRs.
- PL and EN texts for every new message; both locale files keep identical key sets.
- Test first: a test that fails for the reported reason, then the smallest fix.

## Tasks (one owner per file group, so they can run in separate worktrees)

### Task A: first visit (web sign-in)
SU-1 (capture the fragment before `createRouter`; browser-level regression test that goes through the real router), SU-2 code part (clear message for
`email_address_not_authorized` / `email_address_invalid`), SU-4 (sign out only on 400/401/403; otherwise retry with backoff; "session expired"
message on sign-in), SU-5, SU-6 (neutral copy + a resend action through `/auth/v1/resend`), SU-7 (message only), SU-8, SU-9, SU-10, SU-11.
Runbooks `supabase-pilot.md`, `social-login.md`: the gaps in the signup.md dashboard table.

### Task B: live run and comparison (web)
FE-1 and TP-1 together in `useLiveRun` (only terminal statuses end a run; a terminal `run.status` wins over `live`; poll while not terminal),
TP-7, FE-2, FE-4, FE-6 (run ids in the title block become links).

### Task C: BOM, project, settings, audit screens (web)
FE-3, FE-7, FE-8, FE-9, TP-4 (localised reason by `summary.error`, fallback `summary.message`), TP-6 (member name/e-mail when the members list has the
id, otherwise a neutral "manually"; never a raw id), TP-8, TP-10, TP-12 (hint and favicon), a vitest that every literal `t("...")` key exists.
CSV: the web passes `delimiter=semicolon` when the UI language is Polish (parameter from Task D).

### Task D: backend
B1, B2, B4 (configurable number of `runs` consumers in the all-in-one, default 2, pool sized accordingly; time spent queued must not fail a run
while the consumer is alive), B5, B6, B7-M3, TP-3 (UTF-8 BOM in the CSV export and query parameter `delimiter=comma|semicolon`, default `comma`;
the CSV BOM importer must still read both), SSE heartbeat comment every 15 s. Regenerate OpenAPI and the TS client.

### Task E: agents and public docs
E1 = C1 (one shared list of MPN field names for grouping and the evidence guard, also in the CLI). E2 = I1 (natural sort key in grouping).
Docs = I6 (README, ADR index statuses as they are in the files, AS_BUILT, HANDOFF/NEW_SESSION_PROMPT/OWNER_CHECKLIST marked as historical, METODYKA
section 4 item 2). Not `docs/thesis/ARCHITEKTURA_WARIANTOW.md` (author's text). CI = M1 second bullet (missing contract / infra must fail).

## Left open: needs the owner
| Item | Why |
|---|---|
| SU-2 custom SMTP, SU-3 Google audience and Azure app, Supabase redirect URLs | dashboards |
| B3 total LLM spend cap with open sign-up | provider limit / virtual key budget; an app-wide cap needs a decision |
| C2/TP-2 value-vs-MPN rule, I2 variant A does not see the schematic MPN, I3 merging after MPN selection, TP-9 candidate context, M3 value parsing | change the experiment; decide before `prereg-v1` |
| I4 required checks, private vulnerability reporting, Dependabot alerts | GitHub settings |
| I5 Dependabot #139, #140 | #140 breaks PDF BOM parsing (pypdf 7.4) and must not be merged as is |
| #91, #94 | still valid, not reachable on the pilot |
| TP-11 non-design files shown as parsed; SU-12 `/invite/{token}` page | follow-ups |
