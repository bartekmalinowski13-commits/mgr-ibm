# Security policy

BOM Agent processes design files of medical-device companies, so security reports are taken
seriously. The platform's own security model is described in
[`docs/platform/SECURITY.md`](docs/platform/SECURITY.md).

Items marked `(needs owner)` are commitments or values the product owner has not yet confirmed;
items marked `(verify)` are legal details to be checked against the regulation text before this
policy is published to customers.

## Reporting a vulnerability

Please **do not open a public issue** for a vulnerability.

There are two channels; use whichever you can reach.

- GitHub private reporting: the **Security** tab of this repository, then **Report a
  vulnerability**.
- E-mail, for customers without GitHub access: `security@<domain>` (needs owner). Encrypt with
  the PGP key published at `<url>` (needs owner); a plain-text report is also accepted.

Include what you found, how to reproduce it, the affected version or commit, and the impact you
expect. Do not include real customer data or design files.

### What to expect

| Step | Target |
|---|---|
| Acknowledgement | hosted service: within 5 working days; on-prem: within 3 business days (needs owner) |
| Triage (confirmed or not, severity assigned) | hosted service: assessment and plan within 15 working days; on-prem: within 10 business days (needs owner) |
| Fix or mitigation | by severity, see below |

The hosted-service targets are unchanged. The shorter on-prem targets are proposed and need the
owner's confirmation before they are offered to a customer (needs owner).

### Fix targets (CVSS v3.1/v4.0 base score)

| Severity | Target for a fixed release or mitigation |
|---|---|
| Critical (9.0-10.0) | 7 days; an actively exploited vulnerability: 72 hours (needs owner) |
| High (7.0-8.9) | 30 days (needs owner) |
| Medium (4.0-6.9) | next minor release (needs owner) |
| Low (below 4.0) | at the maintainers' discretion |

Targets run from the end of triage. They are goals, not a guarantee; if one cannot be met, the
reporter and affected customers are told why and given a workaround where one exists.

## Scope

In scope: this repository's code and infrastructure definitions, in particular tenant isolation
(Postgres RLS), authentication and authorization, the file parsers and their sandbox, the LLM
gateway and its EU-only guard, the audit log, and the on-prem deployment bundle (`deploy/onprem`).

Out of scope: social engineering, denial of service by volume, findings that need a compromised
administrator account, and third-party services or components (report those to the vendor; tell
us as well if our configuration makes them exploitable).

## Coordinated disclosure and safe harbour

We ask for coordinated disclosure: give us a reasonable time to fix (default 90 days from the
report, shorter if the issue is actively exploited; needs owner) before publishing details. We
will keep you informed, credit you in the advisory if you want, and agree a publication date
with you.

Good-faith research is welcome. If you act within this policy (test only against your own
installation or accounts, access no more data than needed to demonstrate the issue, do not
degrade service for others, report promptly), we will not start or support legal action against
you and will treat the research as authorised. This does not cover testing against other
customers' installations. The wording needs legal review (needs owner).

## Supported versions

- Until the first release the `main` branch is the only supported version.
- From the first release: each major version receives security fixes for **5 years from its
  release (needs owner)**; the exact end date is stated in the release notes. Within a major
  version only the latest minor release is patched. The CRA expects a support period of at least
  5 years unless the product is expected to be used for less (verify).

## Security advisories

Every fixed vulnerability is published as an advisory containing: a CVE identifier (we act as
CNA through GitHub or request an ID from the responsible CNA; needs owner), affected and fixed
versions, severity (CVSS vector), a description and impact, workarounds, and credit. Advisories
are published in the repository's Security tab and, for customers, sent to the security contact
registered for the installation (needs owner: customer contact register).

## On-prem customers

This section is for the security officer of a customer who runs the product on their own
infrastructure, including air-gapped sites. The deployment is described in
[`deploy/onprem/README.md`](deploy/onprem/README.md) and `docs/adr/0025-air-gapped-distribution-updates.md`
(status: proposed).

### What is available today, and what is not

State of the repository at the time of writing; do not rely on anything marked planned.

| Item | State |
|---|---|
| SBOM | Cloud release images built by `.github/workflows/main.yml` carry a BuildKit SBOM attestation (`--sbom=true`; BuildKit's default format is SPDX) and SLSA provenance (`--provenance=mode=max`). This job runs only where `AWS_DEPLOY_ENABLED` is set. A CycloneDX SBOM per release for on-prem is **planned (needs owner)**; it is not produced yet. |
| Image signing | **Not done.** No workflow signs images. Planned: cosign signatures with an owner-held key pair, verifiable offline with a published public key (needs owner; key custody is an owner decision). |
| Image digests | Release images are tagged with the commit SHA. Base images are still referenced by tag, not digest; digest pinning is planned (`docs/platform/runbooks/supply-chain-pinning.md`). |
| Vulnerability scanning | Trivy scans the repository on pull requests and the built images weekly (`supply-chain.yml`). The image scan is report-only; it does not yet block a release. A licence gate rejects AGPL/SSPL dependencies. |
| Offline release bundle | **Planned (needs owner).** Target content: OCI image archives, compose file, SBOM per image, signatures, SHA-256 checksums, release notes with the migration list. Releases are triggered by a human, not by an assistant or an automatic deployment. |

### Receiving advisories and patches without internet access

For an air-gapped installation we cannot push anything to you. The planned process (needs
owner):

1. You name a security contact when you receive the product (e-mail address of a mailbox that is
   reachable from outside the air gap).
2. For a vulnerability that affects your version we send the advisory to that contact, and for a
   fix an updated offline bundle (images, checksums, SBOM, signatures) through the channel agreed
   with you (secure file transfer or physical media).
3. You verify the SHA-256 checksums and, once signing exists, the cosign signatures against the
   public key you received at installation; then you load the images into your registry and
   follow the upgrade procedure (pre-upgrade backup, explicit migration step).
4. Until signing exists, verify the checksums against the values in the advisory delivered over a
   second channel.

The product does not phone home and does not check for updates; a licence file is verified
offline (ADR-0025). That means we cannot see which version you run: tell us the version you
installed when you report or ask.

### Customer responsibilities

Keep the product on a supported version, apply security releases within your own change window,
and tell us of suspected exploitation of the product in your environment. If you are a
manufacturer of a medical device and use the product in a design process, you remain
responsible for any validation your quality system requires.

### EU Cyber Resilience Act (Regulation (EU) 2024/2847)

We treat the product as a product with digital elements under the CRA. Whether and when it is
placed on the EU market as such is an owner decision (needs owner); this section describes how
we will handle the manufacturer duties.

- From **11 September 2026** a manufacturer must notify actively exploited vulnerabilities in
  its product, and severe incidents with an impact on its security, through the single reporting
  platform to the CSIRT designated as coordinator and to ENISA (Art. 14).
- The remaining obligations (including conformity assessment, vulnerability handling
  requirements of Annex I, and the support period) apply from **11 December 2027**.

Reporting timeline we follow (Art. 14; verify against the final text before publication):

| Report | Actively exploited vulnerability | Severe incident |
|---|---|---|
| Early warning | within 24 hours of becoming aware | within 24 hours of becoming aware |
| Notification | within 72 hours of becoming aware | within 72 hours of becoming aware |
| Final report | within 14 days after a corrective or mitigating measure is available | within 1 month after the incident notification |

After a vulnerability we also inform affected users, and where useful about the measures they
can take (Art. 14(8), verify). Whoever on our side becomes aware of an actively exploited
vulnerability starts the clock; a named on-call contact and the procedure for filing are an
owner responsibility (needs owner).

If you, as a customer, find signs that a vulnerability in the product is being exploited, tell
us immediately through the channels above; do not wait for the triage targets.

## Handling

Fixes for confirmed vulnerabilities are developed privately where needed, released together with
an advisory, and tracked in `docs/STATUS.md` once public.
