# BOM Agent on-prem bundle

Docker Compose bundle for one Linux host in your network: PostgreSQL, the application (web and
worker roles of the all-in-one image), a TLS reverse proxy, and optional ClamAV, local models and
an identity provider. No cloud account is needed. This is a reference installation: your IT
reviews and adapts it. Architecture and decisions: `docs/platform/ARCHITECTURE.md`, ADR-0024
(local-only egress).

Running on Kubernetes instead of one host: Helm chart `deploy/helm/bomagent/README.md` (single replica).

Runbooks for your IT (install, upgrade, backup and restore, TLS and secrets, diagnostics, air gap, sizing): `docs/platform/runbooks/onprem/README.md`.

## What runs

| Service | Role | Network | Published |
|---|---|---|---|
| `proxy` | Caddy, TLS, sets `X-Real-IP` | edge, backend | 443, 80 (the only ones) |
| `web` | API + web app + maintenance (outbox, reaper, audit anchors) | edge, backend, db | no |
| `worker` | ingest, agent and KB consumers (hands design files to `parser`) | backend, db (internal) | no |
| `parser` | parses customer design files of the ingest and run paths (KB datasheet extraction still runs in `worker`); `network_mode: none`, no secrets, read-only, no capabilities, seccomp | none (spool volume shared with `worker`) | no |
| `postgres` | PostgreSQL 16 + pgvector | db (internal) | no |
| `migrate` | creates roles/database, runs migrations, then exits | db | no |
| `clamav` | malware scan of uploads | edge, backend | no |
| `ollama` / `vllm` (profiles) | local models (CPU / NVIDIA GPU) | backend (internal) | no |
| `keycloak` (profile `keycloak`) | optional identity provider (evaluation) | backend | no |

`web` is on the `edge` network only so it can reach your identity provider (token keys, `BOMAGENT_OIDC_JWKS_URL`).
The data directories (`objects`, `anchors`) are created in the image owned by the application user, so the
volumes are writable without an init container. The
workers, the database and the models have no route out. The `parser` has no network interface at all
(`network_mode: none`): files reach it and results leave it only through the `spool` volume (a private directory
per tenant and job, deleted after each job; ADR-0026), and `seccomp/parser.json` also refuses IP, netlink and
raw sockets. The `spool` volume is a 1 GiB RAM-backed tmpfs (`size=` in `compose.yaml`; a project is at most 256 MiB in and
64 MiB out, the worker refuses a job when that much is not free): size it with the host's memory (see sizing). Set
`BOMAGENT_PARSER_MODE=inprocess` on the worker only to fall back to parsing inside the worker. The application enforces
`BOMAGENT_EGRESS_POLICY=local-only`: it refuses to start when a configured endpoint is not
private or allow-listed. LiteLLM is not bundled: the application talks to the model endpoint
directly. To mix several providers, add your own gateway and point `BOMAGENT_LLM_GATEWAY_URL` at it.

## Prerequisites

- Linux host with Docker Engine 24+ and Compose v2 (`docker compose version`), `openssl`.
  Sizing: 8 vCPU, 32 GB RAM, 200 GB SSD without local models; add the model's needs (see the
  `mem_limit` values in `compose.yaml`; vLLM needs an NVIDIA GPU and the nvidia-container-toolkit).
- DNS name for the host (`BOMAGENT_PUBLIC_HOSTNAME`) and a certificate: either install the root
  of Caddy's internal CA on the clients, or provide your own certificate (see `Caddyfile`).
- An OpenID Connect identity provider (Entra ID, AD FS, Keycloak, ...) with a public client for
  the web app, redirect URI `https://<host>/auth/callback`. No provider yet: profile `keycloak`.
- The application image `bomagent-allinone` in the version you received. Load it
  (`docker load < bomagent-allinone.tar`) or retag it from your registry, and put its tag in
  `compose.yaml` (`x-app`). Pin by digest in production (`image@sha256:...`).
- Ports 443 and 80 free on the host.

## Install

```bash
cd deploy/onprem
cp .env.example .env && chmod 600 .env     # 1. fill in .env (every REQUIRED value)
sudo ./generate-secrets.sh                 # 2. creates ./secrets/* (random, mode 600)
docker compose config --quiet              # 3. checks the files and .env
docker compose up -d                       # 4. starts everything
docker compose ps                          #    web must become "healthy"
```

Step 2: the script never prints a secret and refuses to overwrite existing files (`--force`
replaces all of them). Run with `sudo` so each file is owned by the user that reads it inside its
container (10001 application, 999 PostgreSQL, 1000 Keycloak); without root the files belong to you
and the containers cannot read them: `sudo chown` them or run the script again as root. Keep
`secrets/` is readable by root only, so run `docker compose` with `sudo` (or as a user that may read
the files). Keep `secrets/` and `.env` out of version control and out of backups that leave your control.

`migrate` runs first on every `up` (roles, database, migrations; safe to repeat). If it fails,
`docker compose logs migrate`.

## First sign-in

Open `https://<BOMAGENT_PUBLIC_HOSTNAME>` and sign in with your identity provider. The first
sign-in is for the person who will own the first organisation: the application asks to create
the organisation and makes that user its owner. Invite colleagues from the members page. Enable
MFA at your identity provider; the platform trusts what the provider asserts.

With profile `keycloak`: add the commented site block of `Caddyfile` for `BOMAGENT_IDP_HOSTNAME`,
open it, sign in as `admin` (password: `secrets/keycloak_admin_password`; read it with `sudo cat`),
create a realm, a user and a public client `bomagent-web` with the redirect URI above, then set
`BOMAGENT_OIDC_ISSUER` to `https://<idp host>/realms/<realm>` and `BOMAGENT_OIDC_JWKS_URL` to its key
set (Keycloak: `.../realms/<realm>/protocol/openid-connect/certs`). The Keycloak service uses its vault
for the secret and was not run while this bundle was written: treat it as unverified.

## Optional services

- Malware scan: `clamav` is part of the default stack and `BOMAGENT_MALWARE_SCAN_REQUIRED=true`
  (`web` and `worker` wait for it to be healthy; the worker refuses to start without
  `BOMAGENT_MALWARE_SCAN_CLAMD_ADDR`, default `tcp://clamav:3310`). While clamd is down uploads
  wait and are never treated as clean. Signature updates need internet; in an air gap copy the
  `.cvd` files in or use a private mirror: `docs/platform/runbooks/onprem/airgap.md`.
- Local models: `COMPOSE_PROFILES=ollama` (Ollama) with `BOMAGENT_LLM_GATEWAY_URL=http://ollama:11434`.
  The platform only uses models enabled in `catalog-override.yaml` (mounted read-only into `web`
  and `worker`, `BOMAGENT_CATALOG_OVERRIDE`): hosted entries are switched off there, as the
  local-only policy requires, and the entries listed under `enable` are switched on. Edit it to the
  catalogue id of your model (ids and tags: `docs/platform/runbooks/local-models.md`), then
  `docker compose up -d web worker`. Start-up fails, naming the setting, if a hosted model stays enabled.
  vLLM (`COMPOSE_PROFILES=vllm`, NVIDIA GPU, weights in the `vllm_models` volume at `served/`): the
  catalogue has no `residency: local` entry for vLLM yet, so adding one is a reviewed change of
  `models.yaml` before the platform can select it.
- Getting models into an air-gapped plant (the `backend` network has no route out, by design, so
  `ollama pull` inside the stack cannot work):
  1. On a connected machine run `ollama pull qwen3:8b`, then copy the `~/.ollama/models` directory
     (blobs and manifests) to the host, e.g. as `models.tar`.
  2. Import it offline into the volume of the stack (the project volume is `bomagent-onprem_ollama`):
     `docker run --rm --entrypoint sh -v bomagent-onprem_ollama:/dest -v "$PWD":/src:ro
     ollama/ollama:0.40.15 -c 'mkdir -p /dest/models && tar -xf /src/models.tar -C /dest/models'`
     (the archive made from inside `models/`), then `docker compose up -d ollama` and check with
     `docker compose exec ollama ollama list`.
  3. One-time step ONLY for plants whose host reaches a proxy or mirror: run
     `docker run --rm -e HTTPS_PROXY=<your proxy> -v bomagent-onprem_ollama:/root/.ollama
     --entrypoint sh ollama/ollama:0.40.15 -c 'ollama serve & sleep 5; ollama pull qwen3:8b'` on the
     default Docker network, then discard the container. Never attach the running `ollama` service to
     `edge`.
- Customer CA for your identity provider or model endpoints (private certificate): mount the PEM
  file into `web` and `worker`, uncomment `BOMAGENT_CA_BUNDLE` in `compose.yaml` (default mode
  `append` adds your CA to the public roots; `BOMAGENT_CA_BUNDLE_MODE=replace` trusts only your CA,
  for a fully air-gapped plant).

Organisations are created by the operator, not by users (`BOMAGENT_ALLOW_ORGANIZATION_CREATION=false`);
API keys expire after at most 365 days (`BOMAGENT_API_KEY_MAX_DAYS`).

The web UI runs without the research A/B choice (`BOMAGENT_RESEARCH_MODE=false`): new runs use the
hybrid variant and no variant is named or badged on the run, BOM and start screens.

Optional hardened sign-in: `BOMAGENT_AUTH_SESSION=bff` plus `BOMAGENT_SESSION_KEY_FILE` (>= 32 random
characters) makes the server hold the tokens and gives the browser only an HttpOnly session cookie
(ADR-0027, proposed; off by default; register the redirect URI `.../auth/callback` at the provider; a
confidential client may set `BOMAGENT_OIDC_CLIENT_SECRET_FILE`). See `services/all-in-one/README.md`.

`postgres`, `clamav`, `ollama`,
`vllm` and `keycloak` run the vendors' images with `no-new-privileges`, memory limits and log rotation
but without `read_only`/`cap_drop`/non-root user (their entrypoints need root to start); only the
application services and the proxy carry the full hardening.

## Behind a customer load balancer

With the bundled Caddy the balancer is handled in Caddy, not in the application. In `Caddyfile`
uncomment `trusted_proxies static <balancer address>/32` in the global `servers` block (list the
balancer itself, not a whole LAN range). Caddy then takes the client address from the balancer's
`X-Forwarded-For`, and `header_up X-Real-IP {client_ip}` hands it to the API, which trusts only
that header. Without `trusted_proxies`, `{client_ip}` is the TCP peer, exactly as before.

`BOMAGENT_TRUSTED_PROXIES` (CIDRs, with `BOMAGENT_CLIENT_IP_HEADER`) is for installs where the
application sits directly behind your own proxy or ingress and there is no bundled Caddy, for
example Kubernetes. The header is then read only from those peers, and the service starts uvicorn
without its own proxy-header rewriting. Leave it unset with the bundled Caddy.

## Operate

```bash
docker compose logs -f web worker          # application logs (JSON, one event per line)
docker compose logs migrate proxy postgres
docker compose ps                          # health of every service
```

Logs rotate (10 MB x 5 per container). `docker compose logs web | grep security_posture` shows the
start-up posture (values only, never secrets); a WARNING there names what is weak.

Checks (the application image contains `bomagent-ops`: `docker compose exec web bomagent-ops check` validates the install
with the application's environment; `airgap-check` and `bundle` also run from a machine with the repository):

```bash
docker compose exec web bomagent-ops check   # OK/FAIL/SKIP per check, exit 1 on any FAIL

# every outbound destination private? exits 1 when something would leave the network
BOMAGENT_EGRESS_ALLOWED_HOSTS=idp.example.internal BOMAGENT_OBJECT_STORE_DIR=/x \
  BOMAGENT_QUEUE_BACKEND=postgres BOMAGENT_OIDC_ISSUER=https://idp.example.internal/realms/bomagent \
  BOMAGENT_LLM_GATEWAY_URL=http://ollama:11434 uv run bomagent-ops airgap-check --strict

# support bundle for a ticket: names and statuses only, never secret values
uv run bomagent-ops bundle --out support.zip --url https://<host>
```

Use the same values as in your `.env` for `airgap-check`. Do not attach `.env` or `secrets/`
to a ticket.

Queue wake-up: the bundle sets `BOMAGENT_QUEUE_NOTIFY=true`, so workers wake on PostgreSQL `LISTEN/NOTIFY`
instead of waiting for the next poll (one extra database connection per worker process, shared by all queues of that process, on top of the pool; polling stays as the fallback).
Keep the database connection direct: a transaction pooler in front of PostgreSQL breaks `LISTEN`, so set
`BOMAGENT_QUEUE_NOTIFY=false` there. Numbers: `docs/audit/onprem/perf/QUEUE_CAPACITY.md`.

## Backup and update

- Back up together: the `pgdata` and `objects` volumes (database and customer files must match),
  `secrets/`, `.env`. Copy the `anchors` volume off the host (audit-chain anchors only help when
  they are stored where an administrator of this host cannot rewrite them).
- Update: load the new image, change the tag in `compose.yaml`, `docker compose up -d`
  (`migrate` applies the new migrations). Roll back by restoring the backup and the old tag.
- Rotating a secret: `./generate-secrets.sh --force` creates all of them again, but the database
  keeps its old role passwords until `migrate` runs `bootstrap` with the new ones (it does on the
  next `docker compose up -d`; the PostgreSQL administrator password itself is only read on the
  first start of an empty volume, so change it with `ALTER ROLE postgres` first).

## Checks of this bundle

`tests/deploy/test_onprem_compose.py` checks the files statically (hardening, secrets only from
files, one published entry point, every `BOMAGENT_*` name known to the code). `docker compose
config` and a start were not run when it was written.

## Monitoring (optional)

`BOMAGENT_METRICS_ENABLED=true` (with `BOMAGENT_METRICS_TOKEN_FILE` for a bearer token) exposes
`/metrics` on the API. It is off in this bundle. `prometheus/alerts.yaml` holds example alert rules
(queue backlog, dead letters, run failure ratio, LLM p95 latency, scrape absent); check them with
`promtool check rules`.

Split deployments (`BOMAGENT_ROLE=web` and `worker`): run and LLM metrics are recorded in the
worker process, the queue depth in the web process that holds the maintenance lock. Both roles
serve `/metrics`; every web and worker instance must be a scrape target of job `bomagent`, or the
run-failure and LLM-latency alerts see only part of the picture. The all-in-one process (`all`)
needs one target.

## CI topology job

`.github/workflows/onprem.yml` runs this bundle on every non-docs pull request (and on demand): it builds the
image, runs `generate-secrets.sh`, starts the stack with profile `keycloak` and the fake LLM provider, then
`ci/smoke.sh` checks `/readyz` through Caddy, `bomagent-ops check`, `airgap-check --strict`, that the worker
cannot open a TCP connection out of the compose networks, that the `parser` container has no network interface
and no credentials and still parses a clean KiCad project through the spool, that an EICAR upload is rejected and that a user of
organisation B gets 404 on organisation A's project over HTTP; `promtool check rules` validates
`prometheus/alerts.yaml`. `ci/` holds only CI material (overlay, realm template with placeholder passwords that
the job generates, scripts); nothing there is for an installation. Locally: `ci/dc.sh` and `ci/smoke.sh`
after exporting `CI_USER_A_PASSWORD`, `CI_USER_B_PASSWORD`, `CI_KEYCLOAK_ADMIN_PASSWORD` and rendering `ci/realm.json`.
