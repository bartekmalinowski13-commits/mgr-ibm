# ADR-0025: Air-gapped distribution, supply-chain evidence, updates and secrets on-prem

Status: Proposed · 2026-12-09 (night audit `docs/audit/onprem/`; pending acceptance)

## Context
On-prem customers install from their own registry or from files, often without internet access. Their security
review asks for an SBOM, signed artefacts, a vulnerability-handling policy and an update process. The EU Cyber
Resilience Act makes these obligations for a commercial product with digital elements: secure by default, security
updates for the support period, coordinated vulnerability disclosure, and reporting of actively exploited
vulnerabilities within 24 hours. Today images are built by `deploy/docker/*.Dockerfile` with base images pinned by
tag, without an SBOM or signature attached to a release, and secrets come only from environment variables (AWS
Secrets Manager injects them in the cloud).

## Decision
- **Release = offline bundle:** OCI image archives, `compose.yaml` (and later the Helm chart), a CycloneDX SBOM per
  image, cosign signatures made with a **key pair** (verification works offline with the published public key),
  SHA-256 checksums, release notes with the migration list and known anomalies.
- **Install/update:** load images into the customer registry or with `docker load`; database migrations run as an
  explicit, logged step (`migrate`) before the new version starts; a pre-upgrade backup is part of the documented
  procedure; downgrade = restore from that backup (migrations are expand/contract, downgrade scripts are tested but
  not the rollback path).
- **Licensing:** a signed licence file verified offline (Ed25519); no phone-home, no usage reporting.
- **Telemetry:** off by default; every outbound destination (model endpoint, SMTP, OTLP, IdP) is explicit
  configuration, and an `airgap-check` command lists them.
- **Secrets:** every secret setting can be read from a file (`<NAME>_FILE`, Docker/Kubernetes secrets), so secrets
  never need to be environment variables; the compose bundle generates random secrets at install time and ships no
  default passwords.
- **Base images and dependencies** are pinned by digest/lockfile; licence gate blocks AGPL/GPL/SSPL runtime
  dependencies; Trivy (or Grype) gates a release on fixed High/Critical vulnerabilities.
- **Vulnerability handling** (`SECURITY.md`): a contact, an acknowledgement time, a fix SLA, a support period per
  major version, and the CRA reporting duty.

## Consequences
A release pipeline job (human-triggered, CLAUDE.md rule 6) produces the bundle; signing keys are an owner asset
(needs-owner). The application gains a small `_FILE` secret loader and an `airgap-check` command; both are testable
without infrastructure.

## Alternatives considered
Pull from a public registry (impossible air-gapped); keyless Sigstore signing (needs online transparency-log
verification); vendor-operated update channel (inbound access the customer will not grant).
