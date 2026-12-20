# Runbook: operating without internet

## Purpose
Run the bundle in a plant with no route to the internet: policy, models, images, signatures and advisories.

## Prerequisites
[install.md](install.md) done. A transfer path for files into the plant (media, a one-way gate). A security contact at the
vendor reachable from outside the plant (`SECURITY.md`).

## Steps
1. Policy: `BOMAGENT_EGRESS_POLICY=local-only` is set by the bundle. Start-up fails, naming the setting, when an enabled
   model is not local or any configured endpoint (model gateway, OTLP, S3, OIDC keys, SMTP, ...) is public. Hosts outside
   private ranges, single-label names, `.internal`, `.local`, `.lan`, `.home.arpa` go into `BOMAGENT_EGRESS_ALLOWED_HOSTS`.
2. Networks: `backend` and `db` have no route out; only `proxy` and `web` sit on `edge` (identity provider access). Keep the
   firewall of the host closed for outbound traffic you do not need.
3. Models: pull them on a connected machine and import them as described in `deploy/onprem/README.md` ("Getting models into an
   air-gapped plant"); catalogue ids and tags: `docs/platform/runbooks/local-models.md` (section 6 for local-only). Enable the
   entry in `catalog-override.yaml`, then `sudo docker compose up -d web worker`. Never attach `ollama` to `edge`.
4. Images and updates: images arrive as archives (`docker load`). Verify SHA-256 checksums against values from the advisory
   delivered over a second channel. Signed images, a per-image SBOM and an offline release bundle are planned, not available
   (`SECURITY.md`). Upgrade with [upgrade.md](upgrade.md).
5. Malware signatures: ClamAV always runs in the bundle and a real scanner is required; see "Malware signatures without internet" below.
6. Private certificates: [tls-and-secrets.md](tls-and-secrets.md) section B, mode `replace`.
7. Advisories: the product does not phone home or check for updates, so the vendor cannot see your version. Name a security
   contact when you receive the product, report your installed version with every question, and expect advisories and fixed
   bundles through the channel you agreed.
8. Verify the policy: `bomagent-ops airgap-check --strict` ([diagnostics.md](diagnostics.md)) must exit 0.

## Malware signatures without internet
`BOMAGENT_MALWARE_SCAN_REQUIRED=true` (set by the bundle) makes the worker refuse to start unless `BOMAGENT_MALWARE_SCAN_CLAMD_ADDR`
points at a clamd and the scanner it built is clamd; without a real scanner only the EICAR test string would be blocked. The `clamav`
service is part of the default stack and only `worker` waits for it (the `web` role does not scan uploads).

First start. The `clamav/clamav` image ships a signature database (as old as the image) and Docker seeds an empty named volume
(`<project>_clamav_db`, by default `bomagent-onprem_clamav_db`, mounted at `/var/lib/clamav`) from the image on its first mount, so
clamd starts without internet. Set `CLAMAV_NO_FRESHCLAMD=true` in `.env` for an air-gapped install: freshclam cannot reach the
internet there and would only fail. Then bring the signatures up to date as below.

Updating signatures by hand:
1. On a connected machine download `main.cvd`, `daily.cvd` and `bytecode.cvd` (ClamAV mirrors, or your private mirror running
   `freshclam`/`cvdupdate`) and check them with `sigtool --info daily.cvd`. Move them over your approved transfer path.
2. In the `clamav_db` volume remove the stale `main.cld`, `daily.cld` and `bytecode.cld` (freshclam writes `.cld` after incremental
   updates; two files for one database are ambiguous), copy the three `.cvd` files in and make them readable by the image's `clamav`
   user (`chown clamav:clamav`, mode 644; use the numeric uid of that user in the image).
3. Reload: `sudo docker compose exec clamav clamdscan --reload` (or `sudo docker compose restart clamav`).
4. Check the signature date: `sudo docker compose exec clamav sigtool --info /var/lib/clamav/daily.cvd` shows the build time
   (`clamscan --version` prints `ClamAV <version>/<daily number>/<date>`; add `-d /var/lib/clamav` if it reports another path).
   Refresh at least weekly and record the date in your change log. `sudo docker compose logs worker | grep security_posture`
   must show `malware_scanner=clamd`.

If clamd is down or still loading signatures, the worker cannot scan: uploads wait in the queue and are retried, and a file is never
treated as clean (fail closed). They continue by themselves once `docker compose ps` shows `clamav` healthy.

Verified by: the on-prem compose CI job (planned, T-43). The commands above were not run during the audit.

## Check that it worked
The check exits 0; `sudo docker compose logs web | grep security_posture` shows no public destination; a design file can be
uploaded and a run completes against the local model.

Verified by: `packages/py/cli/tests/test_ops_bundle.py` (`airgap-check`) and `tests/deploy/test_onprem_compose.py` (settings pass
the local-only start-up checks, catalogue override mounted read-only, README does not pull models on the internal network).
Model import, mirror and a run in a real air gap: not yet verified.
