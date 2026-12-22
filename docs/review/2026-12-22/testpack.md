# Audit: testpack (walk of INSTRUKCJA.md), main 7bc1b12

## How it was run
- Not devstack.py + vite. I ran the all-in-one app (what Fly runs: Postgres queue and Postgres retriever, SPA with CSP, sample projects) on :8000 with the built SPA, local mock IdP, fake LLM, 17 global datasheets seeded with `seed_global_corpus`. Script: `testpack/stack.py`. Build output went to `testpack/dist`; the repo tree is unchanged.
- Chromium via Playwright, Polish UI, 1440 px and 390 px. Screenshots in `testpack/shots/`, browser and server logs in `testpack/logs/`. No 5xx and no tracebacks in the server log of the walk.
- Environment note (not a product finding): the :5433 cluster is SQL_ASCII, so the app crashes at connect (`TypeError: cannot use a string pattern on a bytes-like object`). I created the throwaway DB as UTF8 and set PGCLIENTENCODING=UTF8.

## Findings

### TP-1 Important: "Oba i porównanie" live view stays stuck on "B wciąż czeka w kolejce"
- apps/web/src/screens/RunScreen.tsx:53, 79, 81, 129
- Trigger: start "both". The sibling's status is read from the runs list (polled every 2 s). If the poll sees it terminal before its SSE stream (1 s tick) sends `end`, `terminal` flips, the effect cleanup aborts the stream, and `live.status` stays "queued"/"running" and overrides `run.status` for good. No auto-advance, no "Porównaj warianty" button, headline says A finished and B still waits.
- Evidence: 3 of 5 pair runs, each with `ERR_ABORTED` on the sibling's `/events`; DB showed B completed. Reload fixes it. `shots/32-stuck.png`. a45650f fixed only the path where `end` arrives.
- Fix: when `run.status` is terminal, prefer it over `live.status` (line 81), plus a vitest for the abort case. S. No owner action.

### TP-2 Important: the R6 trap (4k7 with a 10k MPN) is not flagged; no rule compares value with MPN
- packages/py/rules/src/bomagent_rules/core_v1.py (rules list from :299); claim in INSTRUKCJA.md "Dalej" and "Znane ograniczenia"
- Trigger: run wearable-spo2-ecg, variant B. R6 = 4k7 / RC0603FR-0710KL, findings cover only C5/C6 and J2, R6 shows "zgodne". This is deterministic: the MPN comes from the schematic, so no model is involved in B. The same gap shows a 100 nF MPN on 10 nF C6/C7 as "zgodne".
- Whether the LLM validator in variant A flags it with a real model: not verified (fake does not).
- Fix: either correct INSTRUKCJA.md (S, do before sending), or add a value-vs-MPN-code rule (M; changes the variant B rule pack, so owner decision for the thesis).

### TP-3 Important: CSV export does not open correctly in Polish Excel (step 9)
- packages/py/bom-core/src/bomagent_bom/export.py:53-86; apps/web/src/screens/CompareScreen.tsx:235
- Trigger: "Eksportuj CSV". No UTF-8 BOM, comma separator, LF. Polish Windows Excel expects ";", so rows land in column A, and "Czujnik EMG · v1" (and any µ/Ω) is mis-decoded.
- Evidence: first bytes are `Line`, no BOM; file contains U+00B7. Excel itself not run (not available). XLSX export is well formed (20 rows). Formula prefixes are neutralised.
- Fix: add the BOM (S). Separator is an owner choice; simplest for the test is to tell the supervisor to use "Eksportuj XLSX" in INSTRUKCJA.md (S).

### TP-4 Important: a rejected file shows only "Odrzucony", never why
- apps/web/src/screens/ProjectScreen.tsx:~262-275 (renders `summary.components`, ignores `summary.error/message`)
- Trigger: upload the package .zip, only the .kicad_pro, a datasheet .md, INSTRUKCJA.md, or two different schematics together. Red "Odrzucony", no reason, no hint, "Uruchom przebieg" greyed out. The ingest worker stores `{"error": code, "message": ...}` (services/ingest-worker/src/bomagent_ingest/handler.py:227) and the API returns it in `summary`.
- Adding the right files afterwards recovers (then the junk file is also shown "Gotowy").
- Fix: show the localised message for `summary.error` under the file, fallback `summary.message`. S.

### TP-5 Important: INSTRUKCJA.md does not match the app
- Step 8: there is no menu "Porównania A/B" (menu: Start, Projekty, Przebiegi, Baza wiedzy, Log audytu, Ustawienia). Also under "Inne modele". The button in the run and the link on the project page work.
- Step 7: the reference panel is on the BOM sheet ("Otwórz zestawienie BOM" or "Porównaj z referencją"), not the run view.
- Step 6: "Powód zmiany" is mandatory; not mentioned.
- "Członkowie": "zaproszenie e-mailem", but the UI shows a one-time code to hand over ("Przekaż ten kod"); e-mail only if SMTP is configured (not verifiable here). Invitee pastes it on the onboarding screen; that worked.
- Package table: respiration "15 pozycji", app shows 16 (the known R3/R4 limitation; say so there).
- Models: besides Claude, Llama, Qwen3 and GPT-OSS are also greyed "wkrótce".
- "Dalej" injection test: fine as written ("uruchom przebieg ponownie"; "Uruchom ponownie" does take a new KB snapshot).
- Fix: text edits. S. Owner sends the package.

### TP-6 Minor: people are shown as their subject id
- apps/web/src/screens/ItemPanel.tsx:52 (`panel.user`, `p.user_id`); services/api/src/bomagent_api/services/runs.py:523; audit column "Kto"
- After step 6: "Producent: Zmienione przez dev-promotor-uczelnia-example". With Supabase the sub is a UUID (inferred from auth.py:451 `actor_id=principal.sub`; not seen live).
- Fix: map to member name/e-mail in the UI, or "Zmienione ręcznie". S/M.

### TP-7 Minor: with "both", header says "Gotowy" and "Zatrzymaj przebieg" disappears while the sibling still waits or runs
- apps/web/src/screens/RunScreen.tsx:187 (status is only the main run's)
- With real models B runs minutes after A; step 4 asks to wait for "Gotowy". Fix: derive chip and actions from both runs. S.

### TP-8 Minor: untranslated strings on the walked path
- VersionHistory.tsx:105 "manufacturer: Yageo -> Yageo Corporation"; ReferencePanel.tsx:144 column "Pole" shows `missing`, `mpn`, `manufacturer`, `value`, `quantity`; item panel "value_normalized:" (no `fields.value_normalized` in locales); audit log event codes (`bom.item_updated`) and filter values (`organization`, `project`, ...).
- Fix: use the existing `fieldLabel`, add keys. S.

### TP-9 Minor: MPN candidates get the same truncated context (affects real models and the experiment)
- packages/py/agents/src/bomagent_agents/retrieval.py:54; packages/py/kb/src/bomagent_kb/chunking.py (`" ".join(para)`)
- The datasheet "Ordering information" lines are merged into one line, so every candidate's `context` is the first 240 characters of the whole paragraph; later MPNs' own descriptions are cut off. This is why the fake picked GRM188R71H104 (100 nF) for 10 nF C6/C7.
- Evidence: kb.chunks content and the item panel. Real-model impact not verified.
- Fix: keep newlines when joining, or cut the context around the MPN. S, but changes experiment inputs (owner).

### TP-10 Minor: 390 px project page, "wersja 1" wraps one letter per line in the versions row
- apps/web/src/screens/ProjectScreen.tsx:165-190; `shots/m-project.png` (frozen version). S.

### TP-11 Minor: non-design files are labelled as parsed designs
- Uploading the whole emg-sensor or BioAmp folder lists README.md, LICENSE.md, SOURCE.md, reference_bom.csv as "kicad8 – 27 komponentów, Gotowy". Component count stays right. reference_bom.csv alone is accepted as a design (csv-bom, 27). ingest handler.py:~200 writes one summary to every file. S/M.

### TP-12 Minor: small confusions
- Correction form: "Zapisz poprawkę" is disabled with no hint that "Powód zmiany" is required (ItemPanel.tsx:333).
- Compare sheet says "8 z 27 pozycji" for 27 parts while "Pozycje BOM" is 19.
- /favicon.ico 404 gives a console error on first load.

## Not verifiable here
- Real models: MPN choices for C6/C7 (fake gave the 100 nF part, F1 by field MPN 92.6 %), F1 table, costs, run time, LLM validator, injection resistance. The fake did not emit EVIL-0603-10K with the malicious document in org KB, which proves little about a real model.
- Supabase sign-up, confirmation mail, Google/Microsoft, invitation e-mail; real Excel.
- Reload in the middle of a long run (fake runs take about 1 s).

## Checked and fine
- Onboarding: organisation created, 5 [Sample] projects, PL default.
- Global corpus lists 17 documents, all indexed.
- EMG: both files parsed; 27 parts, 19 lines in A and B; R9 kept with "Nie montować"; no GND/#PWR line; R7/R8 = RC0603FR-0710KL with datasheet citation.
- EMG B: C6/C7 get an MPN with citation (wrong one with the fake, see TP-9); A leaves them empty with a warning (fake).
- Respiration 21 parts, R7 DNP kept, R3/R4/C4 filled in B; wearable 22 parts / 15 lines, 0402 and 0603 kept separate, C5/C6 without manufacturer in B; BioAmp 27 parts / 18 lines.
- Correction creates version 2 with history and diff; audit shows bom.item_updated; chain "nienaruszony".
- Reference upload shows F1, precision, recall, MPN coverage, field accuracy, discrepancies; uploading twice gives the same result; a non-CSV gives a clear Polish error.
- Compare sheet: both variants, line counts, differences, warnings, cost, time.
- Double click on "Uruchom przebieg": exactly two runs (A and B), no duplicates.
- Org knowledge upload indexes; malicious document did not reach any BOM (fake).
- Second organisation: empty KB, 404 in own context and 403 with the other org header on run, BOM, CSV, events, project, files, rerun; URLs in the browser show "Nie znaleziono elementu".
- Invitation code joins the third user into the organisation.
- 390 px: no horizontal page overflow on start, drawer, projects, project, dialog, run, BOM, panel.
