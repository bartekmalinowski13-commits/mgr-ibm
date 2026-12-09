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
5. Malware signatures: ClamAV updates need internet; run a private mirror and set `DatabaseMirror` in the freshclam config of
   the container (`deploy/onprem/README.md`). Without the `clamd` profile only the EICAR test signature is blocked.
6. Private certificates: [tls-and-secrets.md](tls-and-secrets.md) section B, mode `replace`.
7. Advisories: the product does not phone home or check for updates, so the vendor cannot see your version. Name a security
   contact when you receive the product, report your installed version with every question, and expect advisories and fixed
   bundles through the channel you agreed.
8. Verify the policy: `bomagent-ops airgap-check --strict` ([diagnostics.md](diagnostics.md)) must exit 0.

## Malware signatures without internet
`BOMAGENT_MALWARE_SCAN_REQUIRED=true` (set by the bundle) makes the worker refuse to start unless `BOMAGENT_MALWARE_SCAN_CLAMD_ADDR`
points at a clamd; without a real scanner only the EICAR test string would be blocked. The `clamav` service is part of the default stack.
ClamAV only detects what its signature files know, so they must be refreshed by hand on a host without internet:

1. On a connected machine download `main.cvd`, `daily.cvd` and `bytecode.cvd` (from the ClamAV mirrors, or from your own private mirror
   that runs `freshclam`/`cvdupdate`). Check them there with `sigtool --info daily.cvd` and copy them over your approved transfer path.
2. Copy the three files into the `clamav_db` volume (mounted at `/var/lib/clamav` in the `clamav` container), keeping the owner of the
   existing files, then `sudo docker compose restart clamav`. Set `CLAMAV_NO_FRESHCLAMD=true` on the service so it does not try to
   reach the internet; if you run a private mirror instead, set its `DatabaseMirror` in the container's `freshclam.conf`.
3. Check the signature date: `sudo docker compose exec clamav clamscan --version` prints `ClamAV <version>/<daily number>/<date>`;
   `sudo docker compose exec clamav sigtool --info /var/lib/clamav/daily.cvd` shows the build time. Refresh at least weekly and record
   the date in your change log. `sudo docker compose logs worker | grep security_posture` must show `malware_scanner=clamd`.

If clamd is down or still loading signatures, the worker cannot scan: uploads wait in the queue and are retried, and a file is never
treated as clean (fail closed). They continue by themselves once `docker compose ps` shows `clamav` healthy.

## Check that it worked
The check exits 0; `sudo docker compose logs web | grep security_posture` shows no public destination; a design file can be
uploaded and a run completes against the local model.

Verified by: `packages/py/cli/tests/test_ops_bundle.py` (`airgap-check`) and `tests/deploy/test_onprem_compose.py` (settings pass
the local-only start-up checks, catalogue override mounted read-only, README does not pull models on the internal network).
Model import, mirror and a run in a real air gap: not yet verified.
