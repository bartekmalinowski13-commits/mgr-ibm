# Runbook: install the on-prem bundle

## Purpose
Bring up PostgreSQL, the application (`web` and `worker` roles), the TLS proxy and optional services on one
Linux host, and sign in for the first time.

## Prerequisites
- Linux host, Docker Engine 24+, Compose v2 (`docker compose version`), `openssl`, `sudo`. Hardware: [sizing.md](sizing.md).
- A DNS name for the host (`BOMAGENT_PUBLIC_HOSTNAME`), ports 443 and 80 free.
- An OpenID Connect identity provider with a public client for the web app and redirect URI
  `https://<public host name>/auth/callback` (or the bundled `keycloak` profile for evaluation).
- The image `bomagent-allinone` in the release you were given, and the `deploy/onprem/` directory of that release.
- A model endpoint inside your network (Ollama profile, vLLM profile, or your own OpenAI-compatible server).
  Models for an air-gapped host: [airgap.md](airgap.md).

## Steps
1. Load the image and make `compose.yaml` match it (`x-app` -> `image:`; pin by digest when you can):
   `docker load < bomagent-allinone.tar` then `docker image ls bomagent-allinone`.
2. `cd deploy/onprem && cp .env.example .env && chmod 600 .env`, then edit `.env`. Every value marked REQUIRED in
   the file stops `docker compose` when it is missing. Set `BOMAGENT_AUDIT_IP_MODE` to `full`, `truncated` or `off`
   (what the audit log keeps of a client address; your data-protection officer decides).
3. `sudo ./generate-secrets.sh` creates `./secrets/*` (random 256 bit, mode 600, owner = the uid that reads the file
   inside its container). It prints no value and refuses to overwrite an existing file.
4. Optional services: set `COMPOSE_PROFILES` in `.env` (`ollama`, `vllm`, `keycloak`; ClamAV always runs). With a model profile,
   set the catalogue id in `catalog-override.yaml` (`enable:`) to the model you serve.
5. `docker compose config --quiet` (checks the files and `.env`; prints nothing when fine).
6. `sudo docker compose up -d`. `migrate` runs first (creates roles and database, applies migrations, exits), then `web`
   and `worker`, then `proxy`. Use `sudo` because `secrets/` is readable by root only.
7. Certificates: default is Caddy's internal CA. Either install its root on the clients or use your own certificate:
   [tls-and-secrets.md](tls-and-secrets.md).
8. First sign-in: open `https://<BOMAGENT_PUBLIC_HOSTNAME>`, sign in with your identity provider. Organisations are
   created by the operator (`BOMAGENT_ALLOW_ORGANIZATION_CREATION=false`), not by users; the first sign-in is for the
   person who becomes owner of the first organisation. Then invite colleagues. Enable MFA at your identity provider.

## Check that it worked
- `sudo docker compose ps`: `web`, `worker`, `postgres`, `proxy` healthy; `migrate` exited with code 0
  (`sudo docker compose ps -a migrate`).
- `sudo docker compose logs web | grep security_posture`: values only; a WARNING names what is weak
  (no anchors, no client-IP header, EICAR-only scanner, ...). `audit_anchors` should read `file`, `client_ip_header`
  true, `object_store` `fs`, `queue` `postgres`.
- `curl -k https://<host>/readyz` answers 200 (database and all consumer tasks alive).
- `bomagent-ops airgap-check --strict` exits 0: [diagnostics.md](diagnostics.md).

## If it fails
`sudo docker compose logs migrate` (roles, migrations), `logs web` (start-up refuses, naming the setting, for a public
endpoint under the local-only policy, a hosted model still enabled, or a well-known default secret), `logs proxy`.

Verified by: `tests/deploy/test_onprem_compose.py` (compose files, secrets from files, one published entry point,
settings pass the start-up checks, every `BOMAGENT_*` name exists in the code). Running the steps on a real host:
not yet verified (no Docker host was available).
