# Audyt on-prem — streszczenie po polsku

Pełny raport: `02_AUDIT_EN.md`. Założenia: `01_QUESTIONS_AND_ASSUMPTIONS.md`. Stan kodu: `origin/main` na `7bc1b12`
(8 grudnia 2026), gałąź `audit/onprem-2026-12-09`.

## Wniosek

Rdzeń produktu jest już prawie gotowy na instalację u klienta. Obraz all-in-one uruchamia API, trzy workery i
interfejs na samym PostgreSQL (kolejka na `SKIP LOCKED`), pliki idą przez interfejs S3, poczta przez zwykły SMTP,
telemetria jest domyślnie wyłączona, nie ma „dzwonienia do domu”. Zabezpieczenia rdzenia są mocne i przetestowane:
wymuszone RLS, łańcuch audytu z kotwicami, tylko asymetryczne JWT, izolowany parser, ClamAV „fail closed”.
Jakość inżynierska jest wysoka: 1290 testów Pythona na PostgreSQL, 50 testów izolacji, pokrycie 93%.

Klienta blokuje warstwa instalacyjna, a nie zależności od chmury:
1. nie da się podłączyć dostawcy tożsamości klienta (Entra ID, AD FS, Keycloak);
2. ustawienia domyślne to tryb demo, a nie produkt;
3. zakład bez internetu nie może użyć własnego modelu LLM;
4. nie ma czego zainstalować: brak produkcyjnego compose/Helm, podpisanych obrazów x86, licencji i instrukcji dla
   działu IT klienta.

Od strony produktu to mocny generator i weryfikator BOM z pochodzeniem każdego pola. Nie jest jeszcze narzędziem do
zarządzania BOM, które zakupy i jakość mogą zatwierdzić: brakuje firmowych numerów części, statusu cyklu życia,
akceptacji, dowodów w eksporcie oraz natywnego importu Altium/OrCAD.

**Gotowość on-prem dziś: 3/10. W 6–8 tygodni skupionej pracy realnie 7/10.**

## Oceny (0–10)

| Obszar | Ocena | Poprzedni audyt (SaaS) |
|---|---|---|
| Architektura pod on-prem | 5 | 7 |
| Bezpieczeństwo | 6 | 7 |
| Dane i zgodność | 4 | 5 |
| Jakość inżynierska | 8 | 8 |
| Utrzymanie u klienta | 3 | 4–6 |
| Produkt i UX | 6 | 6–7 |
| Praca magisterska | 7 | 8 |
| **Gotowość on-prem** | **3** | 5 (SaaS) |

## Najważniejsze ustalenia

| ID | Waga | Co jest nie tak |
|---|---|---|
| ONP-01 | krytyczne | Brak podłączenia IdP klienta: SPA zna tylko Supabase i Cognito |
| ONP-02 | krytyczne | Domyślnie `environment=local`: pamięciowy magazyn plików i kolejka, fałszywy LLM, znane hasła w compose |
| ONP-03 | krytyczne (air-gap) | Brak ścieżki dla lokalnego LLM i embeddera; `check_environment` nigdzie nie jest wywoływane |
| ONP-04 | wysokie | Brak paczki instalacyjnej: compose tylko deweloperski, obrazy tylko arm64, brak podpisów |
| ONP-05 | wysokie | Tokeny (także refresh) w `sessionStorage`, CSP z `unsafe-inline` |
| ONP-06 | wysokie | Sekrety tylko w zmiennych środowiskowych, brak `*_FILE` |
| ONP-07 | wysokie | Izolacja sieciowa parsera nie działa w zwykłym kontenerze, test ją pomija |
| ONP-08 | wysokie | Domyślny skaner wykrywa tylko EICAR |
| ONP-09 | wysokie | RODO: brak usuwania organizacji i użytkowników, brak retencji, IP w audycie na zawsze |
| ONP-10 | wysokie | Brak `LICENSE`, `SECURITY.md` bez wymogów CRA |
| ONP-11 | wysokie | Brak instrukcji dla IT klienta, paczki diagnostycznej, `/metrics` |
| ONP-12 | wysokie | Kopia zapasowa ręczna, odtworzenie nigdy nie testowane, łamie kontrolę kotwic audytu |
| ONP-13 | wysokie | Wymagane `https://` bez możliwości wskazania firmowego CA |
| ONP-14 | wysokie | Brak eksportu audytu do SIEM |
| ONP-15 | wysokie | Brak natywnego importu EDA i warstwy handlowej BOM |

Pełna lista ONP-01…ONP-30 jest w sekcji 3 raportu i w `03_TASKS.md`.

## Poprzedni audyt (FABLE_AUDIT_EN.md)

Ponownie sprawdzono 63 ustalenia: 17 naprawionych, 37 częściowo, 8 otwartych, 1 nieistotne po zmianie kierunku,
0 pogorszonych. Otwarte: SEC-02 (tokeny w przeglądarce), ARCH-03, ARCH-08 (`check_environment`), ARCH-10,
OPS-01, DOC-03 (licencja), TH-03, TH-07. Uwaga: „scalone” w poprzednim `PROGRESS.md` często znaczy tylko część kodu
(21 rozbieżności w plikach dowodów), a naprawy, które weszły, są domyślnie wyłączone (zaufany nagłówek IP klienta,
kotwice audytu, MFA), więc zwykła instalacja dostaje najsłabszy wariant każdej z nich.

## Praca magisterska

Eksperyment działa z wiersza poleceń (`bomagent experiment`) niezależnie od sposobu wdrożenia, więc kierunek
on-prem go nie zagraża. Ryzyko: brak testu, który wykryje zmianę zamrożonej konfiguracji (promptów, reguł,
katalogu modeli, danych). Ten test jest pierwszym zadaniem nocy i musi być zielony przy każdej kolejnej zmianie.

## Proponowane decyzje (ADR, status Proposed)

- ADR-0022: on-prem u klienta jako główny model wdrożenia.
- ADR-0023: tożsamość przez OIDC klienta, opcjonalnie dołączony Keycloak.
- ADR-0024: lokalne modele i polityka ruchu wychodzącego (`eu` / `local-only`).
- ADR-0025: dystrybucja offline, podpisy, aktualizacje i sekrety on-prem.

Żaden istniejący ADR ani `docs/platform/` nie został zmieniony. Decyzje czekają na akceptację właściciela.
