#!/usr/bin/env bash
# docker compose of the CI topology: the bundle plus the CI overlay, as root (secrets/ is
# root-owned). Needs CI_KEYCLOAK_ADMIN_PASSWORD in the environment.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
exec sudo -E docker compose --env-file "$here/ci.env" \
  -f "$here/../compose.yaml" -f "$here/compose.ci.yaml" --profile keycloak "$@"
