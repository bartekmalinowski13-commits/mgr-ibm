# Runbook: certificates, private CA and secrets

## Purpose
Make browsers trust the proxy, make the application trust your internal services, and rotate secrets.

## Prerequisites
`deploy/onprem/` installed ([install.md](install.md)); a maintenance window for secret rotation.

## A. Certificate for users
Default (`Caddyfile`): `tls internal`, Caddy's own CA issues the certificate for `BOMAGENT_PUBLIC_HOSTNAME`.
1. Copy the CA root: `sudo docker compose cp proxy:/data/pki/authorities/local/root.crt ./caddy-root.crt`
   (volume `caddy_data`), and install it on the clients.
2. To use your certificate instead: put `tls.crt` (with the chain) and `tls.key` into `deploy/onprem/certs/` (the key
   readable by the container), replace the line `tls internal` in the `Caddyfile` by
   `tls /etc/caddy/certs/tls.crt /etc/caddy/certs/tls.key`, then `sudo docker compose up -d proxy`.
Check: `curl --cacert <root or chain> https://<host>/healthz`. `certs/` is git-ignored.

## B. Private CA for services the application calls (identity provider, model endpoint)
1. Put the PEM file on the host and mount it read-only into `web` and `worker` (add a line under `volumes:` of both, e.g.
   `./ca.pem:/etc/bomagent/ca.pem:ro`).
2. Uncomment `BOMAGENT_CA_BUNDLE: /etc/bomagent/ca.pem` in `compose.yaml`. Default mode `append` adds your CA to the
   public roots; `BOMAGENT_CA_BUNDLE_MODE: replace` trusts only your CA (air-gapped plants).
3. `sudo docker compose up -d web worker`.
Check: start-up logs name the variables set (`SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `AWS_CA_BUNDLE`) and the path; a
missing file stops the start with an error naming `BOMAGENT_CA_BUNDLE`.

## C. Secrets
All secrets are files in `secrets/`, mounted at `/run/secrets` and read through `BOMAGENT_<SETTING>_FILE` (the value is the
file content without the final newline; setting both `X` and `X_FILE` is an error). Outside `local`/`test` start-up fails
with `<field> uses a well-known default value` for placeholder passwords. Logs and the support bundle never print values.
Rotate all of them:
1. Back up ([backup-restore.md](backup-restore.md)) and plan downtime.
2. Change the PostgreSQL administrator password first, because the volume only reads it on first start:
   `sudo docker compose exec postgres psql -U postgres -c "ALTER ROLE postgres PASSWORD '<new>'"` (use the value you will
   write into `postgres_password` and `admin_database_url`).
3. `sudo ./generate-secrets.sh --force` (replaces all ten files; running services break until the next step). If you used
   step 2 with a value of your own, write it into both files afterwards instead of the generated one.
4. `sudo docker compose up -d`: `migrate` runs `bootstrap` with the new passwords (updates the three roles) and the services
   restart with the new files.
5. The model endpoint key (`llm_gateway_key`) must be set to the same value on your model server if it checks one.
Check: `sudo docker compose ps`, `curl -k https://<host>/readyz`, sign in.

Verified by: `tests/deploy/test_onprem_compose.py` (secrets only from files, no default secret values, script uses
`openssl rand` and mode 600); `packages/py/platform-common/tests` (`*_FILE`, well-known defaults refused). The Caddy,
CA-bundle mount and rotation steps: not yet verified.
