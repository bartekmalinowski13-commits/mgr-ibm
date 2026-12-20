# Poranne podsumowanie — nocny audyt on-prem (8/9 grudnia 2026)

## TL;DR

1. Audyt repozytorium pod instalacje on-prem u europejskich producentów jest gotowy: 30 ustaleń (ONP-01…30), 4 ADR-y w statusie Proposed, lista zadań i checklista.
2. Z planu nocy scalono wszystkie 24 zadania. Żadne nie jest zablokowane. Każde powstało na osobnej gałęzi: najpierw testy, potem przegląd, potem `merge --no-ff` do `audit/onprem-2026-12-09`.
3. Weryfikacja końcowa jest lepsza niż baseline: 1675 testów Pythona zamiast 1290, 2 porażki zamiast 14 (obie znane, tylko na macOS), pokrycie bez zmian (93%), izolacja 157 zamiast 50, gitleaks bez wycieków.
4. Szacuję gotowość on-prem na około 5/10 (rano było 3/10). Działa już tożsamość klienta przez OIDC, tryb bez internetu (`local-only`), sekrety z plików, paczka compose, diagnostyka i runbooki. Brakuje sesji BFF, podpisanych obrazów amd64, narzędzia do kopii zapasowych i licencji.
5. Gałąź jest wypchnięta i ma szkic PR [#137](https://github.com/bartekmalinowski13-commits/mgr-ibm/pull/137) do `main` (nic nie scalono). Przed scaleniem potrzebuję Twoich decyzji z sekcji „Decyzje”.

## Top 10 ustaleń i stan po nocy

| ID | Problem | Stan po nocy |
|---|---|---|
| ONP-01 | Nie da się podłączyć IdP klienta | **naprawione w kodzie**: OIDC (discovery + PKCE) w SPA i all-in-one (T-03, T-31a); brakuje BFF (T-32) |
| ONP-02 | Ustawienia domyślne to tryb demo | **naprawione**: obraz domyślnie `prod`, znane sekrety są odrzucane, log stanu zabezpieczeń (T-01, T-02) |
| ONP-03 | Brak lokalnego LLM w zakładzie bez internetu | **naprawione w kodzie**: `BOMAGENT_EGRESS_POLICY=local-only` blokuje chmurę, SQS, Cognito i kotwice AWS (T-04a/b); brakuje lokalnego embeddera w katalogu i pomiarów na GPU |
| ONP-04 | Brak paczki instalacyjnej | **częściowo**: `deploy/onprem/` (T-10); brak obrazów amd64, SBOM CycloneDX i podpisów (T-34) |
| ONP-05 | Tokeny w `sessionStorage`, CSP z `unsafe-inline` | **otwarte** (T-32), dodane są tylko nagłówki bezpieczeństwa |
| ONP-06 | Sekrety tylko w zmiennych środowiskowych | **naprawione**: `BOMAGENT_X_FILE` (T-01) |
| ONP-07 | Izolacja sieciowa parsera nie działa w zwykłym kontenerze | **otwarte** (T-07) |
| ONP-09 | RODO: brak usuwania i retencji, IP w audycie na zawsze | **częściowo**: tryb IP `full/truncated/off` (T-05); brak usuwania organizacji i użytkowników (T-12) |
| ONP-12 | Kopia zapasowa ręczna, odtwarzanie łamie kotwice | **częściowo**: runbook z kolejnością i opisaną luką (T-23); brak narzędzia i testu (T-16) |
| ONP-13 | Brak firmowego CA | **naprawione**: `BOMAGENT_CA_BUNDLE`, domyślnie dopisywane do publicznych CA (T-15) |

## Scalone zadania (dowody w `PROGRESS.md`)

| Zadanie | Co | Dowód |
|---|---|---|
| T-21 | test chroniący eksperyment magisterski (prompty, reguły, katalog, dane) | pin 5/5, `expected-hashes.json` bez zmian od zadania 1 |
| T-01, T-02 | sekrety z plików, odrzucanie znanych sekretów, obraz `prod`, log stanu zabezpieczeń | platform-common 193, all-in-one 104 |
| T-03, T-31a | OIDC w all-in-one i SPA, CSP, nagłówki | vitest + all-in-one zielone; przegląd: wstrzyknięcie CSP przez issuer naprawione |
| T-04a, T-04b | polityka ruchu wychodzącego `eu` / `local-only` | llm 147, api 288; przegląd: SQS, Cognito i kotwice AWS dołożone |
| T-09, T-05 | magazyn plików na dysku, tryb IP w audycie | platform-common 193 |
| T-10 | paczka compose on-prem z twardymi ustawieniami | tests/deploy 20; przegląd: 2 krytyczne (JWKS, katalog) naprawione |
| T-11 | `bomagent-ops bundle` i `airgap-check --strict` | cli 70; redakcja „wszystko zakryte, poza listą dozwolonych” |
| T-06 | przełączniki: zakładanie organizacji, limit życia kluczy API, limit uploadu | api 298, izolacja 157 |
| T-13, T-15 | blokada lidera dla konserwacji, firmowe CA | api, all-in-one zielone |
| T-17, T-18, T-19 | test aktualności OpenAPI, izolacja tenantów po HTTP, hermetyczne testy narzędzi | 157 testów izolacji; tests/tools 115 (było 12 porażek) |
| T-25, T-26 | wybór kolumn eksportu i arkusz „About”, eksport dowodów przebiegu | bom-core i api zielone, klient TS zgodny z generatorem |
| T-27, T-28 | nawigacja J/K w BOM, niemiecki interfejs (szkic) | web vitest 265 |
| T-22, T-23, T-24 | `SECURITY.md` pod CRA, 8 runbooków on-prem, indeks i rozbieżności w dokumentacji | dokumentacja; nazwy `BOMAGENT_*` sprawdzone z kodem |

Poprawki, które zrobiłem sam:
- brakujące komunikaty PL/EN dla 4 nowych typów błędów;
- deklaracja zależności `bomagent-ops`;
- wygenerowanie od nowa klienta TS;
- oznaczenie testowej wartości dla gitleaks.

Odrzuciłem trzy domyślne zachowania, bo psuły istniejące funkcje: klucze API bez daty ważności, CA zastępujące publiczne oraz krótsze terminy reakcji dla SaaS.

**Zablokowane: brak.** Nie sprawdziłem `docker compose config`, budowania obrazów ani sejfu Keycloaka, bo na tym Macu nie było Dockera i miejsca na dysku. Niczego nie wdrażałem.

## Weryfikacja końcowa (ten sam skrypt i ta sama maszyna co baseline)

| Sprawdzenie | Baseline `7bc1b12` | Teraz |
|---|---|---|
| pytest (wszystko) | 14 porażek, 1290 OK, pokrycie 93% | 2 porażki (znane, macOS), 1675 OK, pokrycie 93% |
| izolacja | 50 | 157 (+3 pominięte) |
| vitest | web 231, api-client 6, infra 36 | web 265, api-client 6, infra 36 |
| ruff, mypy (`--platform linux`), import-linter, biome, tsc | zielone | zielone |
| gitleaks | 2 fałszywe alarmy | bez wycieków |

Szczegóły są w `BASELINE.md` (sekcja „Final verification”). ADR-y 0022–0025 i `docs/platform/` mają wyłącznie dopisane treści.

## Decyzje (wystarczy tak lub nie)

1. Czy akceptujesz ADR-0022…0025 (on-prem jako główny model, OIDC klienta, `local-only`, dystrybucja offline)?
2. Czy pilot na Fly ma sekrety inne niż znane wartości domyślne? Jeśli nie, po scaleniu T-01 odmówi startu poza local/test.
3. Czy log stanu zabezpieczeń zostaje tylko w logu, bez `/readyz` (żeby nie zdradzać atakującemu wyłączonych zabezpieczeń)?
4. Czy dla klientów on-prem przyjmujemy terminy reakcji 3/10 dni roboczych i 5 lat wsparcia wersji głównej?
5. Czy adres zgłoszeń to `security@bomagent.eu`?
6. Czy licencja zostaje własnościowa (`LicenseRef-Proprietary`)? Od tego zależy T-35.
7. Czy obrazy podpisujemy cosign i publikujemy w prywatnym GHCR? Od tego zależy T-34.
8. Czy przed pierwszym klientem z DACH zlecamy natywną korektę niemieckiego?
9. Czy PR scalamy commitem scalającym, który zachowuje historię zadań? „Nie” znaczy squash.
10. Czy masz dostęp do GPU do pomiaru lokalnych modeli (T-47)?

## Plan na 2 tygodnie

- **Tydzień 1:**
  - Twoje decyzje 1–3, przegląd i scalenie PR #137.
  - Job CI, który uruchamia paczkę on-prem na Linuksie z Dockerem i robi smoke + izolację (T-43).
  - clamd wymuszony w `prod` i sygnatury offline (T-08).
  - Nagłówek `X-Forwarded-For` z zaufanymi CIDR (T-36).
  - `/metrics` (T-33).
  - Start sesji BFF (T-32).
- **Tydzień 2:**
  - Narzędzie backup/restore z epoką kotwic i ćwiczeniem w CI (T-16).
  - Obrazy amd64 z SBOM i podpisem (T-34, po decyzji 7).
  - Eksport audytu do SIEM (T-14).
  - Pełne `/readyz` i `bomagent-ops check` (T-37).
  - Parser w osobnym kontenerze z seccomp (T-07).

## Linki i uwagi

- PR: [#137](https://github.com/bartekmalinowski13-commits/mgr-ibm/pull/137), gałąź `audit/onprem-2026-12-09`.
- Audyt: `02_AUDIT_EN.md`, `02_AUDIT_PL_SUMMARY.md`. Zadania: `03_TASKS.md`. Postęp: `PROGRESS.md`. Baseline: `BASELINE.md`. Decyzje: `docs/DECISIONS_LOG.md`.
- Runbooki: `docs/platform/runbooks/onprem/`. Paczka: `deploy/onprem/`.
- Przerwy przez limit użycia: 22:58–02:21 i 03:25–07:20. Stan był zapisany i nic nie przepadło. Druga fala (T-36, T-08, T-37) jest rozpisana w planie, ale nie wystartowała, bo minęła 06:30.
- Na dysku zostało ok. 400–500 MB. `du` wywołało raz okno uprawnień macOS (Group Containers).
- Commity mają prywatny e-mail. Śladów DAC brak: 0 trafień w `git log origin/main..HEAD`. Aktywne konto `gh` to `bartekmalinowski13-commits`.

## Stan po falach 2 i 3 (20 grudnia 2026)

Wszystkie 37 zadań z planu jest scalonych na `audit/onprem-2026-12-09`. PR #137 dalej jest draftem i nic nie trafiło
do `main`. Fala 2 i 3 to 13 zadań: T-36, T-08, T-37, naprawa CI po fali 2, T-42, T-33, T-40, T-38, T-14, T-43, T-30,
T-07 i T-32. Każde przeszło przegląd Sonnetem, a krytyczne i ważne uwagi są poprawione przed scaleniem (szczegóły
i commity w `PROGRESS.md`, wiersze 25–37).

Co jest nowego dla on-prem:
- Parser plików działa w osobnym kontenerze bez sieci i dostaje pliki przez katalog spool (T-07, ADR-0026).
- Opcjonalna sesja BFF z ciasteczkiem HttpOnly zamiast tokenów w przeglądarce (T-32, ADR-0027). Domyślnie wyłączona.
- Kolejka na Postgresie budzi workery przez LISTEN/NOTIFY: jedno połączenie na proces i bazę, włączone w paczce
  on-prem i w Helmie, wyłączone w pilocie Supabase (T-38).
- Chart Helm, job CI uruchamiający paczkę on-prem (smoke, egress, izolacja po HTTP), `/metrics`, eksport audytu do
  SIEM, logi JSON ze scrubbingiem sekretów, `bomagent-ops check`, zaufane proxy, wymagany prawdziwy skaner malware.

Job CI z paczką on-prem znalazł prawdziwy błąd: obraz all-in-one czytał potwierdzenie e-maila z pola Supabase
(`user_metadata.email_verified`). Z Keycloakiem albo dowolnym standardowym OIDC nikt nie mógł założyć organizacji
(403). Paczka i chart ustawiają teraz standardowe nazwy pól (`354e4f9`).

## Weryfikacja po fali 3 (20 grudnia, integracja `1acdaba` i poprawki po niej)

| Sprawdzenie | Wynik |
|---|---|
| ruff, ruff format, mypy (`--platform linux`, 185 plików), import-linter | zielone |
| biome, lint pakietów, tsc | zielone (to samo 1 ostrzeżenie co w baseline) |
| pytest (wszystko) | pierwszy przebieg: 1890 OK, 2 znane porażki macOS + 1 nowa (Helm nie miał `BOMAGENT_QUEUE_NOTIFY`, naprawione w `33dad67`); po poprawkach: 1983 OK, 17 pominiętych, tylko 2 znane porażki macOS |
| pokrycie | po dopisaniu testów (`4476c1f`): packages 96,4%, services 93,1%; all-in-one 98,05%, ingest-worker 97,71%; bramka vs baseline zielona |
| izolacja | 163 OK, 3 pominięte |
| vitest | web 303 OK |
| test przypięcia pracy magisterskiej | `expected-hashes.json` bez zmian |
| CI na PR #137 | wszystkie joby zielone na `4eafbc1` (smoke on-prem, Helm, CodeQL, SAST, supply-chain, testy z pokryciem); wynik po ostatnim pushu w opisie PR |

Baseline pokrycia (`tools/coverage-baseline.json`) nie był obniżany.

## Decyzje po fali 3 (wystarczy tak lub nie)

1. Czy akceptujesz ADR-0026 (parser bez sieci w osobnym kontenerze)? Indekser bazy wiedzy dalej parsuje PDF-y
   w piaskownicy wewnątrz workera. Druga ścieżka spool to osobne zadanie.
2. Czy akceptujesz ADR-0027 (sesja BFF)? Czy ma być domyślna w paczce on-prem? Teraz jest opcjonalna, a tryb `spa`
   zostawia `'unsafe-inline'` w stylach, bo wymaga tego Radix.
3. Czy LISTEN/NOTIFY zostaje włączone w paczce on-prem i Helmie, a wyłączone w pilocie Supabase (pooler transakcyjny
   go nie obsługuje)?
4. Czy przy niedostępnych kluczach IdP (JWKS) API ma odpowiadać 503 „spróbuj ponownie” zamiast 401? Tak jest teraz,
   także dla tokenów Bearer.
5. Czy spool parsera ma 1 GiB w RAM (tmpfs), a jeden projekt najwyżej 256 MiB wejścia?
6. Nadal otwarte z poprzedniej listy: ADR-0022…0025, natywna korekta DE i francuski (T-41), podpisywanie obrazów
   i rejestr (T-34), licencja (T-35), domyślne okresy retencji i usuwanie danych (T-12), RPO/RTO kopii (T-16),
   nowa wersja eksperymentu dla ochrony przed prompt injection (T-39).
7. Czy po przejrzeniu scalamy PR #137 do `main`? Do tego czasu zostaje draftem.
