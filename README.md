# mgr-ibm · BOM Agent

**Master's thesis (Gdańsk University of Technology, Faculty of Electronics, Telecommunications and Informatics (PG WETI), Biomedical Engineering):** Comparison of a multi-agent system based on large language models with a multi-agent system with deterministic elements, applied to generating the BOM of biomedical devices.

Bartosz Malinowski · supervisor: dr inż. Magdalena Mazur-Milecka

The repository is both a **research testbed** and a **multi-tenant SaaS platform built to production standards** (EU only) that generates and validates a BOM from design files with the help of LLM agents. It reads KiCad 6-9, IPC-2581, ODB++, EDIF, DXF parts lists, PDF BOM tables and CSV BOMs; DWG, native Altium/OrCAD/Allegro and PDF schematics are not parsed ([`docs/platform/FORMATS.md`](docs/platform/FORMATS.md)).

**Live pilot:** <https://mgr-ibm-bomagent.fly.dev> (Fly.io + Supabase, [ADR-0017](docs/adr/0017-supabase-pilot-variant.md), proposed). SSO per organisation is implemented for the AWS path, which has not been deployed; the pilot signs in through Supabase Auth.

**Local demo** (no Docker, no LLM keys; fake model):
```bash
just demo          # or ./tools/demo.sh  ->  http://localhost:5173
```
It needs a running PostgreSQL 16+ with pgvector, `uv`, Node 22 and `pnpm`; the script prints the demo sign-in e-mail. Set `BOMAGENT_DEV_ADMIN_URL` if your PostgreSQL admin login differs from your OS user (see [`tools/demo.sh`](tools/demo.sh)).

## Start
| I want to… | File |
|---|---|
| build the application with Claude Code | [`docs/prompts/CLAUDE_CODE_MASTER_PROMPT.md`](docs/prompts/CLAUDE_CODE_MASTER_PROMPT.md) |
| understand the production architecture | [`docs/platform/ARCHITECTURE.md`](docs/platform/ARCHITECTURE.md), [`docs/adr/`](docs/adr/README.md) |
| see what already works | [`docs/STATUS.md`](docs/STATUS.md), [`docs/ROADMAP.md`](docs/ROADMAP.md) |
| write the thesis | [`thesis/Praca_magisterska_Bartosz_Malinowski_szablon.docx`](thesis/), [`docs/thesis/STRUKTURA_PRACY.md`](docs/thesis/STRUKTURA_PRACY.md) |
| see variants A and B | [`docs/thesis/ARCHITEKTURA_WARIANTOW.md`](docs/thesis/ARCHITEKTURA_WARIANTOW.md) |
| design the UI | [`docs/design/UX_GUIDELINES.md`](docs/design/UX_GUIDELINES.md) |
| read the independent audit (findings, tasks, scores) | [`docs/audit/FABLE_AUDIT_EN.md`](docs/audit/FABLE_AUDIT_EN.md), [`docs/audit/FABLE_AUDIT_PL.md`](docs/audit/FABLE_AUDIT_PL.md) |

## Repository map
```
CLAUDE.md                 rules for Claude Code (read in every session)
docs/platform/            architecture, security, tests, formats
docs/adr/                 architecture decisions (21)
docs/design/              UX guidelines, inspirations (Mobbin), prototype v0
docs/prompts/             starting prompt for Claude Code
docs/thesis/              materials for the master's thesis
docs/audit/               independent audit (Fable Audit, EN + PL)
docs/review/              code review findings
docs/img/                 diagrams
thesis/                   thesis template (DOCX)
apps/web/                 web app (React + Vite, PL/EN)
services/                 API, ingest / agent / KB-indexer workers, all-in-one image
packages/py/              domain model, parsers, rules, agents (variants A and B), evaluation, CLI
packages/ts/              API client and UI components
evals/                    fixtures, experiment configurations, reports
deploy/                   Docker images, local compose stack, pilot (Fly + Supabase) configuration
infra/cdk/                AWS infrastructure as code (not deployed)
tests/                    cross-cutting tests (tenant isolation, services, smoke, load)
tools/                    demo, operations scripts, generators of the diagram and the DOCX template
```
Milestones and their state: [`docs/ROADMAP.md`](docs/ROADMAP.md), [`docs/STATUS.md`](docs/STATUS.md).

## Regenerating the thesis materials
```bash
python3 tools/arch.py docs/img/architektura.svg && rsvg-convert -z 2 docs/img/architektura.svg -o docs/img/architektura.png
node tools/build_docx.js . thesis/Praca_magisterska_Bartosz_Malinowski_szablon.docx
```
