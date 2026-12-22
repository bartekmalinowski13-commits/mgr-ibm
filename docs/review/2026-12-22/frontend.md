# Frontend audit (apps/web, packages/ts) - main 7bc1b12

Method: code read end to end; `frontend/repro.mjs` (Playwright + the e2e mock API, run with
`node --experimental-strip-types` against `vite --port 5199`); `keys.py` (locale/key/plural check); `visual.spec.ts`
+ `mobile.spec.ts` 11/11 passed (axe clean on mocked screens). Open PR #137 changes none of the defects below.

## FE-1 Important - live run view freezes when the event stream ends early
- Where: apps/web/src/screens/RunScreen.tsx:52-89 (`useLiveRun`), lib/api.ts `streamRun` (~l.110-140); server services/api/src/bomagent_api/routers/runs.py:160-179.
- What: (a) on SIGTERM (every deploy/restart) the server sends `end {"status":"shutdown"}`; the client stores it as the run status. Headline becomes "Wariant A stanął", Stop button disappears, no reconnect, stays so after the run completes. `"forbidden"` is stored the same way. (b) Stream drops or hits `sse_timeout_s=900`: `.catch(() => undefined)`, no reconnect, the run query has no polling, and `live.status` overrides the refetched `run.status`, so "running" stays forever and auto-navigation never fires. Queued variant B can easily exceed 900 s of watching.
- Evidence: reproduced both (`shutdown`: h2 "Wariant A stanął.", 1 stream; `drop`: run completed server-side, UI still "Wariant A dobiera części." after 12 s). Not verified: whether Fly's proxy idle timeout cuts a silent stream (the server sends no heartbeat, only on change).
- Fix: use `final` only if it is in TERMINAL; let a terminal `run.status` win over `live`; give the `run` query `refetchInterval: 3000` while not terminal (reconnecting the stream is optional on top). Add a test.
- Owner: deploy only. Size S.

## FE-2 Important - "New run" stays disabled when opened while files are still being parsed
- Where: apps/web/src/lib/queries.ts `useRevisions` (no refetchInterval); screens/NewRunDialog.tsx:77-87 and the submit `disabled` (`versions.length > 0 && !revisionId`).
- What: new organisation (or "Add sample projects"), click a sample tile before the ingest worker has parsed it (or sidebar "Nowy przebieg" right after an upload). Dialog shows "wersja 1 · niegotowa", "Uruchom przebieg" is disabled, nothing refreshes it. The user must guess to close and reopen (and `staleTime` is 10 s).
- Evidence: reproduced: server reports ready after 1 s; 20 s later still disabled, 1 revisions request. How long parsing takes on the pilot was not measured.
- Fix: in `useRevisions`, `refetchInterval` 1500 while some item has `files > 0 && !ready`. Size S. Owner: deploy only.

## FE-3 Important - Settings shows the raw key "errors.notMember" to non-admins
- Where: apps/web/src/screens/SettingsScreen.tsx:732; key absent from pl.json and en.json.
- What: an invited engineer/viewer (INSTRUKCJA "Członkowie") opens Ustawienia and sees literally `errors.notMember`. Also shown if `/v1/me` fails.
- Evidence: keys.py and reproduced in the browser.
- Fix: add the message in both locales (or use `errors.forbidden` if that is the intended text; check the slug list). Size S. Owner: deploy only.

## FE-4 Important - A/B comparison silently compares different design versions
- Where: screens/CompareScreen.tsx:152-156 (defaults: newest completed A and newest completed B, independently) and the two run selects (~l.335); RunScreen.tsx sibling filter (~l.131-145) also ignores `revision_id`.
- What: after "Wgraj nową wersję", run only B on v2; "Porównaj warianty" compares A(v1) with B(v2). Neither the picker, title block nor verdict names a version, so design changes read as variant differences (wrong thesis result). The run screen may also pair runs from two versions (within 120 s) and claim "same project".
- Evidence: reproduced: mocked runs v1/v2, no "wersja"/"v1"/"v2" anywhere on the compare page.
- Fix: default the pair to the same `revision_id`; append `revisionName(r.revision_label)` to the option labels; add `revision_id` to the sibling filter. Size S. Owner: deploy only.

## FE-5 Important - the test instructions name a menu that does not exist
- Where: bomagent-test/INSTRUKCJA.md step 8 "Menu **Porównania A/B**" (again under "Dalej"); nav in screens/Shell.tsx:172-228 has no such item.
- What: the supervisor looks for it and cannot find it. The working paths are the button on the run view and "Porównaj warianty A i B" on the project page.
- Fix: edit the instructions before sending. Owner: yes (test package). Size S.

## FE-6 Minor - no way from the comparison to either BOM
- Where: screens/CompareScreen.tsx (no link to `/runs/$runId/bom`).
- What: with "Oba i porównanie" (the path the instructions prescribe) the app auto-navigates here, and step 5 then asks to open one variant's BOM. The user has to go back or via "Przebiegi".
- Evidence: code. Fix: one sentence in the instructions (browser Back, then "Otwórz zestawienie BOM"), or make the run ids in the title block links. Size S.

## FE-7 Minor - reference metrics stay stale after a manual correction
- Where: screens/BomScreen.tsx (`evaluation` state), ReferencePanel.tsx (`result`); not reset when `bom.version` changes.
- What: evaluate (step 7), then correct an item: the title block F1 and metrics still describe the previous version, unlabelled.
- Evidence: code. Fix: `key={bom.data.version}` on ReferencePanel and clear `evaluation`. Size S.

## FE-8 Minor - item panel: double submit and sticky error (M-8 of the 2026-11-18 review, never fixed)
- Where: screens/ItemPanel.tsx `save` and the submit button.
- What: a double click on "Zapisz poprawkę" sends two PATCHes (two versions or an error); an earlier error stays after a successful save. Evidence: code. Fix: busy flag, `setError(undefined)`. Size S.

## FE-9 Minor - remaining untranslated strings
- VersionHistory.tsx (`{f.field}`) and ReferencePanel.tsx (`{d.field}`) show raw `mpn`/`footprint` although `fieldLabel()` now exists; AuditScreen.tsx shows raw object types (`api_key`); router.tsx has no `notFoundComponent`, so an unknown URL shows the English default "Not Found".
- Evidence: code. Size S.

## Test gaps behind the above
No test for `streamRun`/`useLiveRun` end states, for the dialog with a not-yet-ready version, or for Settings as a non-admin. Nothing checks that literal `t("a.b")` keys exist (keys.py could become a vitest).

## Checked and fine
- PL/EN locale key sets are identical; the only missing key used by code is FE-3; template keys all resolve.
- PL/EN plural forms complete where defined; unpluralised `{{count}}` strings are label-style (only trivial "1 LLM calls"/"1 designators").
- Rule finding templates and rationale cover the rule ids that send params/rationale.
- Query keys carry orgId; org switch clears the cache; run/BOM routes remount per runId (old M-1 fixed).
- Old I-1..I-5 fixes hold (error fallbacks, intent idempotency keys, compare error state, router error component).
- Auto-navigation does not redirect on Back or for already finished runs.
- Model picker disables "coming soon" models and defaults to an available one.
- axe and 375 px overflow checks pass on start, run, BOM, compare; nav drawer works by keyboard.
