#!/usr/bin/env bash
# Starts the CI topology and waits until every long-running service is healthy.
# No `up --wait`: the one-shot `migrate` service exits 0, which older Compose releases treat as
# a failure. One retry of the start (ClamAV downloads its signatures from the internet and can
# be slow or rate limited on shared runners); explicit per-service time limits.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
dc() { "$here/dc.sh" "$@"; }

# service:seconds. clamav gets the longest budget (signature download + clamd start).
services=(postgres:300 keycloak:600 clamav:1200 parser:300 web:600 worker:600 proxy:300)

diagnose() {
  echo "::group::docker compose ps -a"; dc ps -a || true; echo "::endgroup::"
  echo "::group::clamav logs"; dc logs --no-color --tail 200 clamav || true; echo "::endgroup::"
}

health() { # health <service>: healthy | unhealthy | starting | none | missing
  local id
  id="$(dc ps -q "$1" | head -n1)"
  [ -n "$id" ] || { echo missing; return; }
  sudo docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$id"
}

wait_healthy() { # wait_healthy <service> <seconds>
  local deadline=$((SECONDS + $2)) state=none
  while [ "$SECONDS" -lt "$deadline" ]; do
    state="$(health "$1")"
    [ "$state" = healthy ] && { echo "$1: healthy"; return 0; }
    sleep 5
  done
  echo "$1: not healthy after $2 s (last state: $state)" >&2
  return 1
}

started=0
for attempt in 1 2; do
  if dc up -d; then started=1; break; fi
  echo "docker compose up -d failed (attempt $attempt of 2)" >&2
  diagnose
  sleep 20
done
[ "$started" = 1 ] || { echo "the stack did not start" >&2; exit 1; }

for entry in "${services[@]}"; do
  wait_healthy "${entry%%:*}" "${entry##*:}" || { diagnose; exit 1; }
done
code="$(dc ps -a -q migrate | head -n1 | xargs -r sudo docker inspect -f '{{.State.ExitCode}}')"
[ "$code" = 0 ] || { echo "migrate exited with code '$code'" >&2; diagnose; exit 1; }
echo "stack healthy"
