#!/usr/bin/env bash
# Creates the secret files of the on-prem bundle in ./secrets (mode 600, random, 256 bit).
#   ./generate-secrets.sh            create the files; refuses when one already exists
#   ./generate-secrets.sh --force    replace ALL of them (see README: rotating breaks running
#                                    services until the database roles are re-bootstrapped)
# Secret values are never printed. Run it as root (sudo) when the containers run as other
# users than yours, so each file is handed to the user that reads it (see owner_of below).
set -euo pipefail
umask 077

force=0
case "${1-}" in
  "") ;;
  --force) force=1 ;;
  *) echo "usage: $0 [--force]" >&2; exit 2 ;;
esac

command -v openssl >/dev/null || { echo "openssl is required" >&2; exit 1; }
cd "$(dirname "$0")"
dir=secrets

names=(postgres_password migrator_password app_password platform_password
  admin_database_url migrator_database_url app_database_url platform_database_url
  llm_gateway_key keycloak_admin_password)

if [ "$force" -eq 0 ]; then
  for name in "${names[@]}"; do
    if [ -e "$dir/$name" ]; then
      echo "refusing to overwrite $dir/$name (use --force to replace every secret)" >&2
      exit 1
    fi
  done
fi
mkdir -p "$dir"
chmod 700 "$dir"

# hex: safe inside a URL without escaping
random() { openssl rand -hex 32; }

# the uid that reads a file inside its container (postgres image: 999, keycloak: 1000,
# everything else: the application user 10001)
owner_of() {
  case "$1" in
    postgres_password) echo 999 ;;
    keycloak_admin_password) echo 1000 ;;
    *) echo 10001 ;;
  esac
}

write() { # write <name> <value from stdin>
  local target="$dir/$1"
  cat >"$target"
  chmod 600 "$target"
  if [ "$(id -u)" -eq 0 ]; then
    chown "$(owner_of "$1")" "$target"
  fi
}

postgres_password="$(random)"
migrator_password="$(random)"
app_password="$(random)"
platform_password="$(random)"

printf '%s' "$postgres_password" | write postgres_password
printf '%s' "$migrator_password" | write migrator_password
printf '%s' "$app_password" | write app_password
printf '%s' "$platform_password" | write platform_password
random | write llm_gateway_key
random | write keycloak_admin_password

url() { printf 'postgresql+psycopg://%s:%s@postgres:5432/%s' "$1" "$2" "$3"; }
url postgres "$postgres_password" postgres | write admin_database_url
url bomagent_migrator "$migrator_password" bomagent | write migrator_database_url
url bomagent_app "$app_password" bomagent | write app_database_url
url bomagent_platform "$platform_password" bomagent | write platform_database_url

unset postgres_password migrator_password app_password platform_password
echo "created ${#names[@]} secret files in $dir/ (mode 600, values not shown)"
if [ "$(id -u)" -ne 0 ]; then
  echo "note: not run as root, so the files belong to you; containers run as other users." >&2
  echo "      run 'sudo ./generate-secrets.sh --force' or chown them (README, step 2)." >&2
fi
