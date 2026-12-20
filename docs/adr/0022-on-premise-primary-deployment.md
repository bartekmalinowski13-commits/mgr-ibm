# ADR-0022: On-premise at the customer as the primary deployment model

Status: Proposed · 2026-12-09 (night audit `docs/audit/onprem/`; pending acceptance - see `docs/DECISIONS_LOG.md`)

## Context
The product was designed as a multi-tenant SaaS: AWS multi-account (ADR-0002, 0003, 0005, 0013) as the
Enterprise tier and Fly.io + Supabase (ADR-0017, 0018, both Proposed) as the Standard tier. The owner changed
the direction: the customers are European manufacturers (electronics, devices including medical; R&D and design
departments) who want the product **installed on their own infrastructure**, sometimes air-gapped or with a
narrow outbound allowlist. Their IT departments run a security review before installing anything; designers
must find it worth using daily. The repository also remains the testbed of the master's thesis.

Most of the code is already host-agnostic: tenancy and RLS live in PostgreSQL (ADR-0004), files go through an
S3-compatible interface, the queue has a PostgreSQL backend, the API verifies OIDC JWTs from a configurable
issuer (ADR-0005), and `services/all-in-one` composes every service into one image.

## Decision
- **On-premise at the customer is the primary deployment model.** Hosted tiers (AWS, Fly + Supabase) stay in
  the repository as secondary options and as the thesis' cloud narrative; ADR-0017 and ADR-0018 are superseded by
  this ADR once it is accepted.
- **Reference install:** one Linux host with Docker Compose: the all-in-one image (roles `web` and `worker`),
  PostgreSQL 16+ with pgvector, file storage on a mounted volume or the customer's S3-compatible store, an
  OpenAI-compatible model endpoint (ADR-0024). **Second target:** a Helm chart built from the same images and the
  same configuration contract for customers running Kubernetes.
- **One install = one customer.** The tenancy model, forced RLS and the cross-tenant isolation suite stay
  unchanged (defence in depth; several tenants per install remain possible). Hosted-only mechanisms become
  configuration: public organisation creation off, onboarding per-IP limits off, plan quotas replaced by a "site"
  plan without limits.
- **No managed cloud service is required** on the on-prem path: PostgreSQL queue backend (no SQS), no Secrets
  Manager (secrets from files or environment, ADR-0025), no Cognito/Supabase Auth (ADR-0023), no CloudFront/WAF
  (the customer's reverse proxy terminates TLS and passes one trusted client-IP header).
- **Customer IT operates the install.** The vendor has no standing access; diagnostics leave the site only as a
  support bundle the customer generates and inspects (no customer files, BOM content or personal data).
- **Secure by default** (CRA Annex I): production mode unless explicitly set otherwise, fake LLM and demo data off,
  API docs off, telemetry and every outbound call off until configured.

## Consequences
The product's operational surface moves to the customer: packaging, upgrades with migrations, backup/restore,
certificates and runbooks become product features with tests. Security work shifts from edge controls (WAF, SCPs)
to image hardening, supply-chain evidence (SBOM, signatures) and vulnerability handling (ADR-0025). The thesis is
unaffected as long as on-prem changes stay behind the existing interfaces and the experiment profile is frozen
(see `docs/audit/onprem/01_QUESTIONS_AND_ASSUMPTIONS.md`, Q14).

## Alternatives considered
Keep SaaS primary and offer on-prem later (contradicts the customers' requirement); a vendor-managed appliance
(the vendor becomes a processor with remote access, which security reviews resist); Kubernetes-only (excludes most
mid-size manufacturers without a cluster).
