#!/usr/bin/env bash
# Load one read-only service-account credential into OpenBao, from the Mamba host. No bao CLI is needed on
# the host: the value goes through `docker compose exec` into the running openbao container.
#
#   offline/bao-put.sh <name> key=value key=@file key=- ...
#
#   offline/bao-put.sh apic      username=mamba-ro cert_name=mamba private_key_pem=@/root/mamba-ro.key
#   offline/bao-put.sh apic/DC2  username=mamba-ro cert_name=mamba private_key_pem=@/root/mamba-ro-dc2.key
#   offline/bao-put.sh avi       username=mamba-ro password=-
#   offline/bao-put.sh grafana   token=-                       (or: username=mamba-ro password=-)
#   offline/bao-put.sh llm       api_key=-
#   offline/bao-put.sh ldap      username=mamba-ro password=-   (optional: Access page finder without a password)
#
# key=-      asks for the value (not echoed, not in shell history). Use it for every password and token.
# key=@file  reads the value from a file on the host (e.g. a PEM private key).
# Writes secret/mamba/<name> and REPLACES what was there (give every key of that secret each time).
# It uses a 10-minute token with the mamba-admin-seed policy (write under secret/mamba/ only), minted from the
# root token that openbao-init keeps in its private volume, and revokes it when done. Values are never printed.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# -lt 2 || "$1" == -h || "$1" == --help ]]; then sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 2; fi
NAME="${1#secret/}"; NAME="${NAME#mamba/}"; shift
[[ "$NAME" =~ ^[A-Za-z0-9_./-]+$ ]] || { echo "bad secret name: $NAME" >&2; exit 2; }

json_str() {  # JSON string literal for any text (PEM keys keep their newlines)
  local s="$1"
  s=${s//\\/\\\\}; s=${s//\"/\\\"}; s=${s//$'\n'/\\n}; s=${s//$'\r'/\\r}; s=${s//$'\t'/\\t}
  printf '"%s"' "$s"
}
JSON="{"; SEP=""; KEYS=()
for kv in "$@"; do
  [[ "$kv" == *=* ]] || { echo "expected key=value, key=@file or key=-: $kv" >&2; exit 2; }
  k="${kv%%=*}"; v="${kv#*=}"
  if [[ "$v" == "-" ]]; then
    read -rsp "  $NAME $k: " v; echo
    [[ -n "$v" ]] || { echo "empty value for $k" >&2; exit 2; }
  elif [[ -z "$v" ]]; then
    echo "empty value for $k (use $k=- to type it)" >&2; exit 2
  elif [[ "$v" == @* ]]; then
    f="${v#@}"; [[ -r "$f" ]] || { echo "cannot read $f" >&2; exit 2; }
    v="$(cat "$f"; printf x)"; v="${v%x}"   # keep the trailing newline PEM files end with
    [[ -n "${v//[[:space:]]/}" ]] || { echo "$f is empty: refusing to store an empty $k" >&2; exit 2; }
  fi
  JSON+="$SEP$(json_str "$k"):$(json_str "$v")"; SEP=","; KEYS+=("$k")
done
JSON+="}"

docker compose ps --status running -q openbao | grep -q . || { echo "openbao is not running: start the stack first (./install.sh)" >&2; exit 1; }
ROOT="$(docker compose run --rm --no-deps -T --entrypoint sh openbao-init \
  -c "awk -F': ' '/Initial Root Token/ {print \$2}' /keys/init.txt" 2>/dev/null | tr -d '\r\n')"
[[ -n "$ROOT" ]] || { echo "no root token in the bao-keys volume (moved to Shamir/auto-unseal? then use your own admin token: BAO_TOKEN=... in the openbao container)" >&2; exit 1; }
SEED="$(docker compose exec -T -e BAO_TOKEN="$ROOT" openbao \
  bao token create -policy=mamba-admin-seed -ttl=10m -field=token | tr -d '\r\n')"
unset ROOT
trap 'docker compose exec -T -e BAO_TOKEN="$SEED" openbao bao token revoke -self >/dev/null 2>&1 || true' EXIT

printf '%s' "$JSON" | docker compose exec -T -e BAO_TOKEN="$SEED" openbao bao kv put "secret/mamba/$NAME" - >/dev/null
echo "stored secret/mamba/$NAME (keys: ${KEYS[*]})"
echo "check it: docker compose exec backend python -m app.selfcheck"
