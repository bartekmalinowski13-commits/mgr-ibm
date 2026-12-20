#!/usr/bin/env bash
# Checks of the running on-prem topology (CI job "topology"). Needs the stack up, and
# CI_USER_A_PASSWORD, CI_USER_B_PASSWORD, CI_KEYCLOAK_ADMIN_PASSWORD in the environment.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
dc() { "$here/dc.sh" "$@"; }
base=https://localhost
realm=http://keycloak:8080/realms/bomagent-ci
step() { echo; echo "== $*"; }
fail() { echo "FAIL: $*" >&2; exit 1; }

step "readyz through the proxy"
for _ in $(seq 1 60); do
  curl -skf --max-time 10 "$base/readyz" >/tmp/readyz.json && break
  sleep 5
done
test -s /tmp/readyz.json || fail "/readyz did not answer 200 through Caddy"
cat /tmp/readyz.json; echo
jq -e '.llm == "fake"' /tmp/readyz.json >/dev/null || fail "readyz does not report the fake LLM provider"

step "bomagent-ops check"
dc exec -T web bomagent-ops check

step "airgap-check --strict"
dc exec -T web bomagent-ops airgap-check --strict

step "worker has no route out (control: it reaches the database)"
probe='
import socket, sys
host, port = sys.argv[1], int(sys.argv[2])
try:
    socket.create_connection((host, port), timeout=6).close()
except OSError:
    print("BLOCKED", host, port)
else:
    print("REACHED", host, port)
'
out="$(dc exec -T worker python -c "$probe" postgres 5432)"
echo "$out"; [ "${out%% *}" = REACHED ] || fail "control failed: the worker cannot reach postgres"
for target in "1.1.1.1 443" "8.8.8.8 53" "example.com 443"; do
  # shellcheck disable=SC2086
  out="$(dc exec -T worker python -c "$probe" $target)"
  echo "$out"; [ "${out%% *}" = BLOCKED ] || fail "worker opened a connection to $target"
done

step "parser has no network at all (ADR-0026)"
# network_mode: none leaves only the loopback device; the control proves the probe runs
out="$(dc exec -T parser python -c "import os; print(' '.join(sorted(os.listdir('/sys/class/net'))))")"
echo "interfaces: $out"
[ "$out" = lo ] || fail "the parser container has network interfaces besides lo: $out"
for target in "postgres 5432" "1.1.1.1 443" "127.0.0.1 8000"; do
  # shellcheck disable=SC2086
  out="$(dc exec -T parser python -c "$probe" $target)"
  echo "$out"; [ "${out%% *}" = BLOCKED ] || fail "parser opened a connection to $target"
done
# names only, never values; GPG_KEY/PYTHON_* are the python base image's public build metadata
parser_creds="$(dc exec -T parser env | cut -d= -f1 \
  | grep -Ev '^(GPG_KEY|PYTHON_VERSION|PYTHON_SHA256|PYTHON_GET_PIP_SHA256)$' \
  | grep -E 'DATABASE|PASSWORD|_KEY|SECRET|TOKEN' || true)"
[ -z "$parser_creds" ] || fail "the parser has credentials in its environment: $parser_creds"

step "tokens of the two organisations' users"
token() { # token <user> <password>
  U="$1" P="$2" REALM="$realm" dc exec -T -e U -e P -e REALM web python -c '
import json, os, urllib.parse, urllib.request
body = urllib.parse.urlencode({"grant_type": "password", "client_id": "bomagent-web",
    "username": os.environ["U"], "password": os.environ["P"]}).encode()
r = urllib.request.urlopen(os.environ["REALM"] + "/protocol/openid-connect/token", body, timeout=20)
print(json.load(r)["access_token"])'
}
for _ in $(seq 1 30); do
  TA="$(token alice-a "$CI_USER_A_PASSWORD" 2>/dev/null)" && break
  sleep 5
done
test -n "${TA:-}" || fail "no token for alice-a"
TB="$(token bob-b "$CI_USER_B_PASSWORD")"
# diagnostics: claim names and the e-mail claims of the CI user (never the token itself)
TA="$TA" python3 -c '
import base64, json, os
seg = os.environ["TA"].split(".")[1]
c = json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))
keep = ("iss", "aud", "azp", "scope", "email", "email_verified")
print("token claims:", sorted(c), {k: c.get(k) for k in keep})'
test -n "$TB" || fail "no token for bob-b"

call() { # call <method> <token> <org id or ""> <path> [curl args]; sets STATUS and BODY
  local method=$1 tok=$2 org=$3 path=$4 out
  shift 4
  out="$(curl -sk --max-time 60 -X "$method" -H "Authorization: Bearer $tok" \
    ${org:+-H "X-Org-Id: $org"} -w $'\n%{http_code}' "$@" "$base$path")"
  STATUS="${out##*$'\n'}"; BODY="${out%$'\n'*}"
}
json=(-H 'Content-Type: application/json')

step "two organisations, one project in org A"
call POST "$TA" "" /v1/organizations "${json[@]}" -d '{"name":"CI Org A","slug":"ci-org-a"}'
[ "$STATUS" = 201 ] || fail "create org A: $STATUS $BODY"
ORG_A="$(jq -r .id <<<"$BODY")"
call POST "$TB" "" /v1/organizations "${json[@]}" -d '{"name":"CI Org B","slug":"ci-org-b"}'
[ "$STATUS" = 201 ] || fail "create org B: $STATUS $BODY"
ORG_B="$(jq -r .id <<<"$BODY")"
call POST "$TA" "$ORG_A" /v1/projects "${json[@]}" -d '{"name":"Org A secret project"}'
[ "$STATUS" = 201 ] || fail "create project: $STATUS $BODY"
PROJECT="$(jq -r .id <<<"$BODY")"

step "isolation over HTTP: org B cannot see org A's project"
call GET "$TA" "$ORG_A" "/v1/projects/$PROJECT"
[ "$STATUS" = 200 ] || fail "control: org A cannot read its own project ($STATUS)"
call GET "$TB" "$ORG_B" "/v1/projects/$PROJECT"
[ "$STATUS" = 404 ] || fail "org B got $STATUS on org A's project, expected 404"
call GET "$TB" "$ORG_A" "/v1/projects/$PROJECT"
case "$STATUS" in 403|404) ;; *) fail "org B with org A's X-Org-Id got $STATUS" ;; esac
call GET "$TB" "$ORG_B" /v1/projects
grep -q "Org A secret project" <<<"$BODY" && fail "org B's project list shows org A's project"

step "EICAR upload is refused by the scanner"
eicar_file="$(mktemp)"
trap 'rm -f "$eicar_file"' EXIT
# the standard EICAR test string, assembled so that this script is not itself a "virus"
printf '%s%s' 'X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!' '$H+H*' >"$eicar_file"
upload() { # upload <path> <name>
  call POST "$TA" "$ORG_A" "/v1/projects/$PROJECT/files" -F "file=@$1;filename=$2"
  [ "$STATUS" = 201 ] || fail "upload $2: $STATUS $BODY"
}
upload "$eicar_file" eicar.txt
verdict=""
for _ in $(seq 1 60); do
  call GET "$TA" "$ORG_A" "/v1/projects/$PROJECT/files"
  verdict="$(jq -r '[.[] | select(.name=="eicar.txt")][0].summary.error // ""' <<<"$BODY")"
  [ -n "$verdict" ] && break
  sleep 3
done
echo "eicar.txt: $verdict"
[ "$verdict" = file.rejected ] || fail "EICAR file was not rejected as malware (got '$verdict'): $BODY"
step "a clean KiCad project is parsed by the parser service"
# a fresh project: the EICAR upload above made the other one's file set fail as a whole
call POST "$TA" "$ORG_A" /v1/projects "${json[@]}" -d '{"name":"CI clean project"}'
[ "$STATUS" = 201 ] || fail "create clean project: $STATUS $BODY"
CLEAN="$(jq -r .id <<<"$BODY")"
fixtures="$here/../../../evals/fixtures/kicad/pulse-ox"
for f in "$fixtures"/*.kicad_sch "$fixtures"/*.kicad_pro; do
  call POST "$TA" "$ORG_A" "/v1/projects/$CLEAN/files" -F "file=@$f;filename=$(basename "$f")"
  [ "$STATUS" = 201 ] || fail "upload $(basename "$f"): $STATUS $BODY"
done
parsed=""
for _ in $(seq 1 60); do
  call GET "$TA" "$ORG_A" "/v1/projects/$CLEAN/files"
  parsed="$(jq -r '[.[] | select(.name|endswith(".kicad_sch"))][0].status // ""' <<<"$BODY")"
  if [ "$parsed" = parsed ] || [ "$parsed" = failed ]; then break; fi
  sleep 3
done
echo "pulse-ox: $parsed"
[ "$parsed" = parsed ] || fail "the clean project was not parsed through the parser spool (got '$parsed'): $BODY"
step "done"
