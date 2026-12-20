# On-prem audit, phase 1: questions and assumptions

Date: 2026-12-08 (night run). Author: Claude (Opus), acting as solution architect and security auditor.
Context: the product direction changes from a multi-tenant SaaS (ADR-0002, 0003, 0005, 0013, 0017, 0018) to
**on-premise installs on the infrastructure of European manufacturers** (electronics, devices including medical;
R&D and design departments), some of them air-gapped or with a narrow outbound allowlist. The repository also
stays the testbed of the master's thesis (variants A/B).

The owner was asleep, so every question below is answered by an explicit assumption. Low-confidence answers are
listed again in the morning summary as closed questions. Key assumptions are also rows in `docs/DECISIONS_LOG.md`
(section "On-prem audit 2026-12-09").

Format of every entry: question · answer (assumption) · basis · confidence · impact if the assumption is wrong.

---

## Topology and platform

**Q1: One install per customer (single-tenant) or a multi-tenant install? What stays of RLS?**
- Answer (assumption): one install serves one customer organisation ("single-tenant deployment"), but the code keeps
  the multi-tenant model unchanged: tenant context, forced RLS, the isolation suite. On-prem a customer may still
  have several tenants (subsidiaries, business units, a sandbox tenant for validation), and the hosted tiers and
  the thesis keep using pooled tenancy. What becomes unnecessary complexity on-prem is switched off by
  configuration, not removed: public self-service organisation creation, per-IP abuse limits on onboarding
  endpoints, plan quotas (an on-prem "site" plan without limits), silo routing.
- Basis: ADR-0004; RLS on every tenant table (`packages/py/db-migrations/src/bomagent_migrations/rls.py`);
  `tests/isolation/`; plan limits in `services/api/src/bomagent_api/plans.py:47-101`.
- Confidence: high.
- Impact if wrong: if the owner wants a hosted multi-tenant offer to stay first-class, nothing changes (the code
  is kept). If the owner wants to drop tenancy entirely: a large refactor that we deliberately do not start.

**Q2: Docker Compose, Kubernetes/Helm or both? Minimum and recommended hardware?**
- Answer (assumption): **Docker Compose on a single Linux host is the primary, supported install** (mid-size
  manufacturers rarely run Kubernetes for departmental tools); a **Helm chart is the second target** for customers
  that already run Kubernetes (OpenShift/Rancher/AKS on-prem), built from the same images and the same
  configuration contract. Sizing (to be validated by measurement, OPS-09):
  - minimum without a local LLM (model behind the customer's/EU gateway): 8 vCPU, 32 GB RAM, 200 GB SSD;
  - recommended with a local LLM: the above + one GPU with 48 GB VRAM (e.g. NVIDIA L40S / RTX 6000 Ada) for a
    ~14-32B open-weight model at useful throughput; 24 GB VRAM is the floor for 8-14B models;
  - storage grows with design files and datasheets: plan 1 TB for 3 years at 50 runs/day.
- Basis: `deploy/compose/compose.yaml` and `services/all-in-one` already compose all services into one image;
  ADR-0003 rejected Kubernetes for the SaaS on operational cost, which on-prem is borne by the customer; model sizes
  in `packages/py/llm/src/bomagent_llm/catalog/models.yaml:67-94`.
- Confidence: medium.
- Impact if wrong: if most target customers demand Kubernetes, Helm moves first (cost M); the compose bundle stays
  for evaluation installs.

**Q3: Which LLMs on-prem? What happens to the LiteLLM gateway and `eu_guard`? Local embeddings?**
- Answer (assumption): the application keeps talking to **one OpenAI-compatible endpoint** (today: LiteLLM).
  On-prem the default is a **local model server: vLLM** (production, GPU) or **Ollama** (evaluation, small
  installs), optionally behind the bundled LiteLLM when the customer mixes local and EU-hosted models. Only
  weights with licences that allow commercial use and redistribution are recommended (Apache-2.0 / MIT, e.g. Qwen3,
  Mistral Small, gpt-oss); Llama-family weights only after legal review (community licence); non-commercial weights
  never. `eu_guard` becomes an **egress policy**: a `local-only` mode in which every enabled model must have
  `residency: local` and the gateway must resolve to a private address, plus the existing EU mode for installs
  that allow an EU provider. Embeddings run locally too (a 1024-dimension multilingual model such as BGE-M3 or
  multilingual-e5-large, both MIT) so `vector(1024)` stays.
- Basis: ADR-0006; `packages/py/llm/src/bomagent_llm/eu_guard.py:84`; catalogue entries with `residency: local`
  (`models.yaml:47-94`); `vector(1024)` row in `docs/DECISIONS_LOG.md` (2026-11-09).
- Confidence: medium.
- Impact if wrong: if customers accept an EU cloud model, local GPUs become optional (cheaper install, weaker
  air-gap story); if a customer requires a non-OpenAI-compatible runtime (TGI is compatible, Triton is not), an
  adapter is needed.

**Q4: What replaces Supabase Auth and Cognito? MFA, SCIM, LDAP/AD?**
- Answer (assumption): the product consumes the **customer's own OIDC identity provider** (Entra ID, AD FS,
  Keycloak, Authentik, Okta) through the existing generic OIDC settings; LDAP/AD is reached through the IdP (the
  product never talks LDAP itself). For customers without an IdP an **optional Keycloak profile** is shipped
  (federates AD/LDAP, TOTP/WebAuthn, SAML brokering). MFA is enforced at the IdP and checked by the API through
  `amr`/`acr` claims (existing step-up code). SCIM 2.0 is a later item (needs-owner, M). One break-glass admin is
  created by a CLI command on the host, not through the web.
- Basis: ADR-0005 ("the application depends only on the OIDC standard ... a move to Keycloak is possible");
  `services/api/src/bomagent_api/app.py:97-99,316-318` (`BOMAGENT_OIDC_ISSUER`, `BOMAGENT_OIDC_JWKS_URL`).
- Confidence: high.
- Impact if wrong: if customers require SAML-only IdPs without OIDC, the bundled Keycloak becomes mandatory as a
  broker (more for the customer to run).

**Q5: Air-gapped installs: offline install, updates, image registry, licensing, telemetry?**
- Answer (assumption): releases ship as an **offline bundle**: OCI image archives, `compose.yaml`/Helm chart, SBOMs
  (CycloneDX), signatures (cosign, key-based so verification works offline), checksums and release notes. The
  customer loads images into their registry (Harbor, Nexus, Artifactory) or with `docker load`. Updates are new
  signed bundles; database migrations run as an explicit, logged step. Licences are **signed licence files**
  verified offline (no phone-home). **Telemetry is off by default and there is no outbound call unless the
  operator configures one**; an `airgap-check` command lists every configured outbound destination.
- Basis: brief section 0; CRA Annex I (secure by default, security updates); current images built from
  `deploy/docker/*.Dockerfile` without signing/SBOM (to be confirmed in phase 2).
- Confidence: high.
- Impact if wrong: if every customer allows outbound HTTPS, the bundle can be replaced by a registry pull; the
  signing/SBOM work is needed anyway for the CRA.

**Q6: Who operates the install: customer IT or the vendor via remote access? Support model, diagnostic logs?**
- Answer (assumption): **customer IT operates it** (install, upgrades, backups, certificates, user access). The
  vendor has no standing access; support sessions are customer-initiated and time-boxed (screen share or a
  temporary account). Diagnostics travel as a **support bundle** that the customer generates, inspects and sends:
  versions, redacted configuration, health, migration state, error counts and recent error logs **without customer
  file content, BOM content or personal data**.
- Basis: typical security-review requirements of manufacturers (no inbound vendor access); SECURITY.md principle
  that logs carry no customer file content.
- Confidence: medium.
- Impact if wrong: a managed-service offer (vendor operates on customer hardware) needs a remote-access design,
  an ISO 27001 scope for the vendor and a DPA for processing; nothing in the code blocks it.

## Integrations and users

**Q7: Which integrations do designers expect first (EDA, PLM/PDM, ERP, internal part databases)?**
- Answer (assumption): v1 is **file-based and template-driven**, which works air-gapped: (1) import of the
  customer's part master (CSV/XLSX: internal part number, MPN, manufacturer, lifecycle, preferred flag) into the
  tenant KB so BOM lines map to **company part numbers**; (2) export to **customer-defined CSV/XLSX templates**
  (column mapping saved per tenant) that their ERP/PLM import already accepts; (3) REST API + API keys for
  scripted integration. Native connectors (Windchill, Teamcenter, SolidWorks PDM, SAP, Comarch, Dynamics) and EDA
  plugins (Altium, KiCad, OrCAD) are per-customer projects (L-XL, needs-owner/customer pull).
- Basis: the KB already stores tenant part data and corrections (`docs/DECISIONS_LOG.md` 2026-11-09 "User
  corrections in the KB"); CSV/XLSX exports exist (UX-03, PROGRESS.md).
- Confidence: medium.
- Impact if wrong: if the first customer standardises on one PLM, its connector moves to the front (L).

**Q8: Expected scale per install?**
- Answer (assumption): 10-200 designers, 20-500 runs per day, design files up to 200 MB (PDF schematics,
  DWG), datasheet libraries of 10k-100k PDFs. The current 64 MiB upload limit becomes configurable with a 256 MiB
  default for on-prem.
- Basis: `services/api/src/bomagent_api/routers/projects.py:35` (`MAX_UPLOAD = 64 MiB`); no load measurements yet
  (OPS-09 placeholders).
- Confidence: low.
- Impact if wrong: larger installs need the separate-service deployment (Helm, horizontal workers) and a load test
  before go-live; smaller ones are fine with compose.

## Regulation

**Q9: GDPR: who is controller, what personal data, what must the product support?**
- Answer (assumption): the **customer is the controller**; the vendor is not a processor unless a support session
  touches personal data (then a support DPA). Personal data is limited to user identity (name, e-mail), audit
  data (IP, user agent) and free text in comments/corrections. The product must support: export, deletion of users
  and projects, configurable retention (audit IPs, run traces, files), and a record of processing template.
- Basis: GDPR Art. 4(7), 28; SEC-14 in `docs/audit/FABLE_AUDIT_EN.md`.
- Confidence: high.
- Impact if wrong: a vendor-operated offer makes the vendor a processor (DPA, sub-processor list, breach
  notification duties).

**Q10: NIS2: does it apply, and what does it mean for the product?**
- Answer (assumption): many target customers are "important entities" under NIS2 (Annex II manufacturing of
  medical devices, computers, electronic and optical products, electrical equipment, machinery). They must manage
  **supply-chain security** (Art. 21(2)(d)), so they will ask the vendor for: a security questionnaire, SBOM,
  vulnerability-handling policy, patch SLAs, secure-development evidence and incident cooperation. The vendor
  itself is assumed to be below the NIS2 size thresholds.
- Basis: Directive (EU) 2022/2555 Annex II and Art. 21; national transpositions (DE NIS2UmsuCG, PL KSC amendment).
- Confidence: medium.
- Impact if wrong: none for the product; more paperwork for the vendor if it becomes an essential/important entity.

**Q11: Cyber Resilience Act: obligations for this product?**
- Answer (assumption): sold commercially in the EU, the product is a **product with digital elements**. It is not
  in Annex III/IV (important/critical) categories, so conformity is by **self-assessment (module A)**. Obligations:
  Annex I essential requirements (secure by default, no known exploitable vulnerabilities at release, protection of
  data, minimal attack surface, logging, secure updates), **vulnerability handling** (SBOM, coordinated disclosure
  policy, security updates free of charge for the support period, normally at least 5 years), **reporting
  actively exploited vulnerabilities and severe incidents to the CSIRT/ENISA within 24 h** (applies from
  2026-09-11), technical documentation and EU declaration of conformity (full obligations from 2027-12-11).
  The thesis version, not sold, is outside the CRA.
- Basis: Regulation (EU) 2024/2847 Art. 13, 14, 69, Annex I, Annex II.
- Confidence: medium.
- Impact if wrong: if the product were classified as important (class I), a harmonised standard or third-party
  assessment would be needed (unlikely for a BOM tool).

**Q12: AI Act: classification and transparency duties?**
- Answer (assumption): the system is **not high-risk** (not an Annex III use, not a safety component of a product
  under Annex I legislation: it assists engineers, a human approves every BOM). Duties: AI literacy for deployers
  (Art. 4, in force since 2025-02-02), honest transparency in the UI about which values were produced by a model
  vs. rules vs. the parser, and documentation of the GPAI models used (their providers carry the GPAI
  obligations). Treat it as minimal risk with voluntary transparency.
- Basis: Regulation (EU) 2024/1689 Art. 4, 6, 50, Annex III; provenance per BOM item in `ARCHITECTURE.md` §11.
- Confidence: medium.
- Impact if wrong: if a medical customer integrates the output into a device's safety function without human
  review, the classification would have to be revisited (unlikely; we keep human approval mandatory).

**Q13: ISO 27001, IEC 62443, and for medical customers ISO 13485 / IEC 62304 / tool validation?**
- Answer (assumption): customers will assess the vendor against their ISO 27001 supplier controls (A.5.19-A.5.23,
  A.8.8 vulnerability management, A.8.28 secure coding). IEC 62443 matters only if installed in an OT network; we
  assume the R&D IT network and document that boundary. Medical customers must **validate software used in their
  QMS (ISO 13485 §4.1.6, computerised system validation)**: the vendor supplies a **validation pack** (intended use,
  risk assessment, requirements trace, IQ/OQ test scripts runnable on site, release notes, known anomalies). IEC
  62304 does not apply to the tool itself (it is not medical device software) but its outputs feed a 62304/13485
  design file, so traceability of every BOM value matters.
- Basis: ISO 13485:2016 §4.1.6, §7.5.6; FDA/IMDRF CSA guidance practice; provenance design in `ARCHITECTURE.md` §11.
- Confidence: medium.
- Impact if wrong: if no medical customer is targeted first, the validation pack moves later.

## Product and process

**Q14: How do we reconcile the on-prem product with the thesis experiment (variants A/B)?**
- Answer (assumption): the experiment keeps running through the `bomagent experiment` CLI with a **frozen
  experiment profile** (model ids, prompt versions, rule pack versions, retriever/embedding settings,
  `kb_snapshot_id`). On-prem work goes behind existing interfaces (object store, queue, identity, LLM endpoint)
  and never changes defaults that the experiment configuration relies on; a test pins the experiment
  configuration so a silent change fails CI. Variant code (`packages/py/agents`, `packages/py/rules`) is not
  touched by on-prem tasks tonight.
- Basis: `ARCHITECTURE.md` R10; `evals/experiments/*`; TH-01..TH-07 in `docs/audit/FABLE_AUDIT_EN.md` §7.
- Confidence: high.
- Impact if wrong: if the owner wants the thesis to describe the on-prem deployment, chapter text changes, but the
  experiment design does not.

**Q15: What happens to the AWS (CDK) and Fly + Supabase paths?**
- Answer (assumption): they stay in the repository as **secondary hosted tiers** (and as the thesis' cloud
  narrative); nothing is deleted. A new ADR (Proposed) makes on-prem the primary deployment model and marks
  ADR-0017/0018 as to be superseded once accepted. No work on the cloud paths tonight beyond keeping them green.
- Basis: brief section 1 rule 3 (no silent ADR changes); ADR-0017, ADR-0018 still "Proposed".
- Confidence: medium.
- Impact if wrong: if the owner wants to drop the cloud paths, a later cleanup PR removes `infra/cdk` and
  `deploy/supabase` (S, but irreversible for the thesis narrative).

**Q16: Object storage on-prem?**
- Answer (assumption): the S3-compatible interface stays (`ObjectStore`, `BOMAGENT_S3_ENDPOINT_URL`). For a single
  host the product needs **no extra storage service**: add a filesystem object store backend on a mounted volume.
  For HA installs the customer points the product at their own S3-compatible storage (Ceph RGW, NetApp
  StorageGRID, Dell ECS, SeaweedFS, or MinIO if they already run it under their own licence). We do not bundle
  MinIO (AGPL-3.0, already rejected in `docs/DECISIONS_LOG.md` 2026-11-09).
- Basis: `packages/py/platform-common/src/bomagent_common/config.py` (`s3_endpoint_url`, `s3_force_path_style`);
  DECISIONS_LOG row on moto/MinIO.
- Confidence: medium.
- Impact if wrong: if customers prefer one bundled S3 service, SeaweedFS (Apache-2.0) is the candidate.

**Q17: Queue and cache on-prem?**
- Answer (assumption): the **PostgreSQL queue backend** (`BOMAGENT_QUEUE_BACKEND=postgres`) is the on-prem
  default; no SQS, no Redis/Valkey. One database is the only stateful service besides file storage.
- Basis: `config.py` (`queue_backend: Literal["sqs", "postgres"]`); ADR-0017 uses it in the pilot.
- Confidence: high.
- Impact if wrong: very large installs may need a broker; the queue sits behind an interface already.

**Q18: Observability on-prem?**
- Answer (assumption): structured JSON logs to stdout (collected by the customer's Docker/journald/Loki/ELK),
  OpenTelemetry OTLP export to the customer's collector when configured, and a **Prometheus scrape endpoint**
  option because most IT teams pull metrics. A bundled observability stack (Grafana LGTM) stays an optional
  compose profile, never required. Audit events can be forwarded to the customer's SIEM (syslog/JSON lines).
- Basis: `packages/py/platform-common/src/bomagent_common/telemetry.py`, `metrics.py`; `otel-lgtm` in compose.
- Confidence: medium.
- Impact if wrong: if customers only use OTLP, the scrape endpoint is unused but harmless.

**Q19: Commercial model: licence, support period, update cadence?**
- Answer (assumption): yearly subscription per install with an offline signed licence file; each major version
  supported with security updates for at least 5 years (CRA Art. 13(8)); monthly minor releases, security fixes
  as patch releases within 14 days for High and 72 h for actively exploited Critical issues. **Needs owner.**
- Basis: CRA Art. 13(8) and Art. 14; common enterprise on-prem practice.
- Confidence: low.
- Impact if wrong: pricing and support terms change; the technical requirement (signed offline licence, patch
  process) stays.

**Q20: Which languages must the UI support?**
- Answer (assumption): PL and EN exist; **DE is required before the first German customer and FR before the first
  French one**. The i18n framework stays; translations are added per market. Designers often work in English
  terminology, so EN must remain complete.
- Basis: CLAUDE.md conventions (UI i18n PL + EN); brief target countries DE/PL/FR.
- Confidence: medium.
- Impact if wrong: none technically; translation cost moves.

---

## Summary of low-confidence assumptions (owner decisions)

| Q | Assumption | Closed question for the owner |
|---|---|---|
| Q8 | 10-200 designers, files up to 200 MB | Is a 256 MiB default upload limit acceptable for the first customers? (yes/no) |
| Q19 | subscription + offline licence, 5-year support | Do we commit to 5 years of security updates per major version? (yes/no) |
| Q2 | compose first, Helm second | Compose first (A) or Helm first (B)? Recommendation: A |
| Q3 | vLLM/Ollama local, Apache/MIT weights only | Allow Llama-licensed weights after legal review? (yes/no) Recommendation: no for v1 |
| Q15 | cloud paths kept as secondary tiers | Keep `infra/cdk` and `deploy/supabase` in the repo? (yes/no) Recommendation: yes until the defence |
