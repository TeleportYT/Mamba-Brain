#!/usr/bin/env bash
# Preflight for the air-gapped host. Run it BEFORE installing (it changes nothing):
#
#   ./preflight.sh [--env /opt/mamba-brain/.env] [--ca tls/ca.pem] [--upgrade]
#
# Checks the host (CPU arch, OS, CPU, RAM, disk, Docker, ports, SELinux, clock) and, from the
# filled-in .env, that every system Mamba talks to resolves, accepts a TCP connection and presents
# a TLS certificate that the internal CA (tls/ca.pem) trusts.
#
# APIC and Avi sites: on an upgrade (Mamba running) the list and each site's TLS choice come from the
# Sites page; on a first install from .env (MAMBA_APIC_SITES / MAMBA_AVI_SITES, *_VERIFY_TLS). A site set
# to "pin" must present the pinned certificate; one set to "off" is only checked for TCP (a warning).
#
# The report names systems by their ROLE only (apic:DC1, avi, ai-api, ldap ...): no hostnames,
# IPs or certificate details are printed, so it can be read out of the closed network.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE=""
CA=""
UPGRADE=0
IN_CONTAINER=0
SITES_FILE=""
for c in "$HERE/.env" "$HERE/mamba-brain/.env" /opt/mamba-brain/.env; do [[ -f "$c" ]] && { ENV_FILE="$c"; break; }; done
for c in "$HERE/tls/ca.pem" /opt/mamba-brain/tls/ca.pem; do [[ -f "$c" ]] && { CA="$c"; break; }; done
while [[ $# -gt 0 ]]; do
  case "$1" in
    --env) ENV_FILE="$2"; shift 2 ;;
    --ca) CA="$2"; shift 2 ;;
    --upgrade) UPGRADE=1; shift ;;   # Mamba already runs here: its own ports are expected to be in use
    # Windows (install.ps1): run inside the backend image with the stack's DNS settings. Docker, ports and the
    # host itself are checked by install.ps1; the CPU/RAM/disk rows here are what Docker Desktop gives its VM.
    --in-container) IN_CONTAINER=1; shift ;;
    --sites-file) SITES_FILE="$2"; shift 2 ;;   # `python -m app.sites` output, taken by install.ps1 on an upgrade
    *) echo "unknown arg $1"; exit 2 ;;
  esac
done

PASS=0; WARN=0; FAIL=0
row() {  # status label detail
  case "$1" in PASS) PASS=$((PASS+1)) ;; WARN) WARN=$((WARN+1)) ;; FAIL) FAIL=$((FAIL+1)) ;; esac
  printf "  %-4s %-16s %s\n" "$1" "$2" "$3"
}
have() { command -v "$1" >/dev/null 2>&1; }

echo "Mamba Brain preflight ($(date -u +%Y-%m-%dT%H:%MZ))"
echo
echo "Host"
case "$(uname -m)" in
  x86_64|amd64) row PASS arch "x86_64 (matches the linux/amd64 bundle)" ;;
  *) row FAIL arch "$(uname -m): the bundle is built for linux/amd64" ;;
esac
if (( IN_CONTAINER )); then row PASS os "checked from inside Docker (Windows host: install.ps1 checks the host)"
elif [[ -r /etc/os-release ]]; then . /etc/os-release; row PASS os "${PRETTY_NAME:-unknown}"; else row WARN os "unknown"; fi
CPUS=$(nproc 2>/dev/null || echo 0)
(( CPUS >= 8 )) && row PASS cpu "$CPUS cores" || { (( CPUS >= 4 )) && row WARN cpu "$CPUS cores (8+ recommended)" || row FAIL cpu "$CPUS cores (min 4)"; }
MEM_GB=$(awk '/MemTotal/ {printf "%d", $2/1024/1024}' /proc/meminfo 2>/dev/null || echo 0)
(( MEM_GB >= 30 )) && row PASS ram "${MEM_GB} GB" || { (( MEM_GB >= 15 )) && row WARN ram "${MEM_GB} GB (32 GB recommended with bge-m3)" || row FAIL ram "${MEM_GB} GB (min 16)"; }
disk_check() {  # label path min_gb
  local p="$2"; while [[ ! -d "$p" ]]; do p="$(dirname "$p")"; done
  local gb; gb=$(df -Pk "$p" | awk 'NR==2 {printf "%d", $4/1024/1024}')
  (( gb >= $3 )) && row PASS "$1" "${gb} GB free" || row FAIL "$1" "${gb} GB free (need ${3}+)"
}
if (( IN_CONTAINER )); then
  disk_check "disk:docker" / 40
else
disk_check "disk:/opt" /opt/mamba-brain 20
DOCKER_ROOT=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)
disk_check "disk:docker" "$DOCKER_ROOT" 40
fi
if (( IN_CONTAINER )); then :
elif have docker; then
  row PASS docker "$(docker version --format '{{.Server.Version}}' 2>/dev/null || echo 'client only - is the daemon running?')"
  if docker compose version >/dev/null 2>&1; then row PASS compose "$(docker compose version --short)"
  else row FAIL compose "docker compose v2 plugin missing"; fi
  docker info >/dev/null 2>&1 || row FAIL docker-daemon "not reachable (run as root or a docker-group user)"
elif have podman; then row WARN docker "only podman found: compose needs docker (or podman-compose, untested)"
else row FAIL docker "not installed"; fi
envport() { [[ -f "$ENV_FILE" ]] && grep -E "^$1=" "$ENV_FILE" | tail -1 | tr -d '\r' | cut -d= -f2- | sed -e 's/[[:space:]]*#.*$//' -e 's/"//g'; }
HTTPS_PORT=$(envport MAMBA_HTTPS_PORT); HTTP_PORT=$(envport MAMBA_HTTP_PORT)
(( IN_CONTAINER )) || for port in "${HTTPS_PORT:-443}" "${HTTP_PORT:-80}"; do
  if { have ss && ss -ltnH "sport = :$port" 2>/dev/null | grep -q .; } \
     || timeout 2 bash -c "exec 3<>/dev/tcp/127.0.0.1/$port" 2>/dev/null; then
    if (( UPGRADE )); then row PASS "port:$port" "in use by the running Mamba (upgrade)"
    else row FAIL "port:$port" "already in use"; fi
  else row PASS "port:$port" "free"; fi
done
if have getenforce; then
  m=$(getenforce); [[ "$m" == Enforcing ]] && row WARN selinux "Enforcing (bind mounts may need :z labels)" || row PASS selinux "$m"
fi
if have timedatectl && (( ! IN_CONTAINER )); then
  [[ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" == yes ]] && row PASS clock "NTP synchronised" \
    || row WARN clock "not NTP synchronised (TLS and APIC signatures need a correct clock)"
fi

echo
echo "Mode"
if [[ -n "$ENV_FILE" ]]; then
  DEMO=$(grep -E "^MAMBA_DEMO_MODE=" "$ENV_FILE" | tail -1 | tr -d '\r' | cut -d= -f2- | sed -e 's/[[:space:]]*#.*$//' -e 's/"//g' | tr '[:upper:]' '[:lower:]')
  AUTHM=$(grep -E "^MAMBA_AUTH_MODE=" "$ENV_FILE" | tail -1 | tr -d '\r' | cut -d= -f2- | sed -e 's/[[:space:]]*#.*$//' -e 's/"//g' | tr '[:upper:]' '[:lower:]')
  if [[ "$DEMO" == true || "$DEMO" == 1 ]]; then
    row FAIL demo-mode "MAMBA_DEMO_MODE is on: sample data, demo logins, AD and real systems NOT used. Set MAMBA_DEMO_MODE=false"
  elif [[ "$AUTHM" == demo ]]; then
    row FAIL demo-login "MAMBA_AUTH_MODE=demo: anyone can sign in with the demo password, AD is NOT used"
  else
    row PASS mode "live systems, AD sign-in"
  fi
  # Production-safe defaults (H5): a missing or example value must show here, not as a quiet fallback later.
  envv() { grep -E "^$1=" "$ENV_FILE" | tail -1 | tr -d '\r' | cut -d= -f2- | sed -e 's/[[:space:]]*#.*$//' -e 's/"//g' -e 's/[[:space:]]*$//'; }
  if [[ "$DEMO" != true && "$DEMO" != 1 ]]; then
    [[ "$(envv MAMBA_LLM_PROVIDER)" == stub ]] && row FAIL llm-provider "MAMBA_LLM_PROVIDER=stub: The Watcher only gives placeholder answers. Set openai_compat"
    [[ -z "$(envv MAMBA_LLM_BASE_URL)" ]] && row FAIL llm-url "MAMBA_LLM_BASE_URL is empty: no AI API configured"
    [[ "$(envv MAMBA_EMBEDDER)" == hash ]] && row WARN embedder "MAMBA_EMBEDDER=hash: keyword-like search only; bge-m3 ships in the bundle"
    [[ "$AUTHM" != demo && -z "$(envv MAMBA_LDAP_URL)" ]] && row FAIL ldap-url "MAMBA_LDAP_URL is empty: nobody can sign in"
    [[ -z "$(envv MAMBA_LDAP_ADMIN_GROUP)" ]] && row FAIL admin-group "MAMBA_LDAP_ADMIN_GROUP is empty: nobody can be an admin (use an existing AD group)"
    ex=""
    for k in MAMBA_HOSTNAME MAMBA_LLM_BASE_URL MAMBA_APIC_URL MAMBA_AVI_URL MAMBA_GRAFANA_URL MAMBA_SMB_SERVER MAMBA_LDAP_URL MAMBA_LDAP_BASE_DN; do
      v=$(envv "$k"); [[ "$v" =~ (\.dc\.local|corp\.local|DC=corp,DC=local)($|[:/]) || "$v" =~ DC=corp,DC=local$ ]] && ex+=" $k"
    done
    [[ -n "$ex" ]] && row WARN example-values "still the example value from .env.example:$ex"
  fi
fi

echo
echo "Certificates"
if [[ -n "$CA" && -f "$CA" ]]; then
  n=$(grep -c "BEGIN CERTIFICATE" "$CA")
  subj=$(openssl crl2pkcs7 -nocrl -certfile "$CA" 2>/dev/null | openssl pkcs7 -print_certs -noout 2>/dev/null | grep '^subject')
  if [[ -n "$subj" ]] && ! grep -qv "Mamba Lab CA" <<<"$subj"; then
    # install.sh made throwaway lab certs: nothing on-prem is signed by them, and AD sign-in refuses to send
    # passwords over TLS it can't verify, so every login fails until the internal CA chain is in place.
    row WARN ca-bundle "LAB CA ONLY: tls/ca.pem is the throwaway 'Mamba Lab CA'; put your internal CA chain there (tls/README.md), or every AD sign-in fails"
  else row PASS ca-bundle "$n CA certificate(s)"; fi
else row FAIL ca-bundle "tls/ca.pem not found (internal CA chain, see tls/README.md)"; CA=""; fi

echo
echo "Network (from ${ENV_FILE:-NO .env found: pass --env})"
[[ -n "$ENV_FILE" ]] || { echo; echo "$PASS pass, $WARN warn, $((FAIL+1)) fail"; exit 1; }
getv() { grep -E "^$1=" "$ENV_FILE" | tail -1 | tr -d '\r' | cut -d= -f2- | sed -e 's/[[:space:]]*#.*$//' -e 's/^"//' -e 's/"$//'; }

probe() {  # label url-or-host default_port tls(yes/no) [mode ca|pin|off] [pinned sha256 | .env setting name]
  local label="$1" target="$2" port="$3" tls="$4" mode="${5:-ca}" extra="${6:-}" hostport host st=()
  if [[ "$tls" == starttls ]]; then st=(-starttls ldap); tls=yes; fi   # ldap:// + StartTLS, like sign-in does
  hostport="${target#*://}"; hostport="${hostport%%/*}"; host="${hostport%%:*}"
  [[ "$hostport" == *:* ]] && port="${hostport##*:}"
  if [[ -z "$host" ]]; then row WARN "$label" "not configured"; return; fi
  if ! getent hosts "$host" >/dev/null 2>&1; then row FAIL "$label" "DNS does not resolve"; return; fi
  if ! timeout 5 bash -c "exec 3<>/dev/tcp/$host/$port" 2>/dev/null; then
    row FAIL "$label" "DNS ok, TCP $port refused or filtered"; return; fi
  if [[ "$tls" == yes && "$mode" == off ]]; then
    if [[ "$extra" == MAMBA_* ]]; then row WARN "$label" "TCP $port ok, certificate NOT verified ($extra=false in .env)"
    else row WARN "$label" "TCP $port ok, certificate NOT verified (set to 'off' on the Sites page)"; fi
    return
  fi
  if [[ "$tls" == yes && "$mode" == pin ]]; then
    local fp
    fp=$(timeout 10 openssl s_client -connect "$host:$port" -servername "$host" </dev/null 2>/dev/null \
         | openssl x509 -noout -fingerprint -sha256 2>/dev/null | cut -d= -f2)
    if [[ -z "$fp" ]]; then row FAIL "$label" "TCP $port ok but no TLS handshake"
    elif [[ "${fp^^}" == "${extra^^}" ]]; then row PASS "$label" "DNS, TCP $port ok; TLS certificate matches the pinned one"
    else row FAIL "$label" "TLS certificate differs from the one pinned on the Sites page (renewed? fetch and pin it again)"; fi
    return
  fi
  if [[ "$tls" == yes ]]; then
    if [[ -z "$CA" ]]; then row WARN "$label" "TCP $port ok, TLS not checked (no CA bundle)"; return; fi
    local out code
    out=$(timeout 10 openssl s_client "${st[@]}" -connect "$host:$port" -servername "$host" -CAfile "$CA" \
          -verify_hostname "$host" -showcerts </dev/null 2>/dev/null)
    code=$(sed -n 's/.*Verify return code: \([0-9]*\).*/\1/p' <<<"$out" | tail -1)
    grep -q "BEGIN CERTIFICATE" <<<"$out" || code=""   # openssl prints code 0 even when no handshake happened
    case "$code" in
      0) row PASS "$label" "DNS, TCP $port and TLS (trusted by tls/ca.pem) ok" ;;
      "") row FAIL "$label" "TCP $port ok but no TLS handshake" ;;
      62) row FAIL "$label" "TLS cert does not match the hostname in .env" ;;
      10) row FAIL "$label" "TLS cert expired" ;;
      *) row FAIL "$label" "TLS cert not trusted by tls/ca.pem (openssl code $code: add the issuing CA)" ;;
    esac
  else
    row PASS "$label" "DNS and TCP $port ok"
  fi
}

vflag() { local v; v=$(getv "$1" | tr '[:upper:]' '[:lower:]'); [[ "$v" == false || "$v" == 0 || "$v" == no ]] && echo false || echo true; }
vmode() { [[ "$(vflag "$1")" == false ]] && echo off || echo ca; }
# APIC clusters and Avi controllers: the Sites page when Mamba already runs here, else .env
SITES_TSV=""
if (( UPGRADE )) && have docker; then
  SITES_TSV=$(cd "$(dirname "$ENV_FILE")" && docker compose exec -T backend python -m app.sites 2>/dev/null)
fi
[[ -n "$SITES_FILE" && -s "$SITES_FILE" ]] && SITES_TSV=$(tr -d '\r' < "$SITES_FILE")
if [[ -n "$SITES_TSV" ]]; then
  echo "  (APIC and Avi sites from the Sites page)"
  multi_avi=$(awk -F'\t' '$1=="avi" && $6=="1"' <<<"$SITES_TSV" | wc -l)
  while IFS=$'\t' read -r kind name url mode pin enabled; do
    [[ "$enabled" == 1 ]] || continue
    label="$kind:$name"; [[ "$kind" == avi && "$multi_avi" -le 1 ]] && label=avi
    probe "$label" "$url" 443 yes "$mode" "$pin"
  done <<<"$SITES_TSV"
else
  SITES=$(getv MAMBA_APIC_SITES)
  if [[ -n "$SITES" ]]; then
    IFS=',' read -ra parts <<<"$SITES"
    for p in "${parts[@]}"; do p="${p// /}"; probe "apic:${p%%=*}" "${p#*=}" 443 yes "$(vmode MAMBA_APIC_VERIFY_TLS)" MAMBA_APIC_VERIFY_TLS; done
  else
    probe apic "$(getv MAMBA_APIC_URL)" 443 yes "$(vmode MAMBA_APIC_VERIFY_TLS)" MAMBA_APIC_VERIFY_TLS
  fi
  AVIS=$(getv MAMBA_AVI_SITES)
  if [[ -n "$AVIS" ]]; then
    IFS=',' read -ra parts <<<"$AVIS"
    for p in "${parts[@]}"; do p="${p// /}"; probe "avi:${p%%=*}" "${p#*=}" 443 yes "$(vmode MAMBA_AVI_VERIFY_TLS)" MAMBA_AVI_VERIFY_TLS; done
  else
    probe avi "$(getv MAMBA_AVI_URL)" 443 yes "$(vmode MAMBA_AVI_VERIFY_TLS)" MAMBA_AVI_VERIFY_TLS
  fi
fi
probe grafana "$(getv MAMBA_GRAFANA_URL)" 443 yes "$(vmode MAMBA_GRAFANA_VERIFY_TLS)" MAMBA_GRAFANA_VERIFY_TLS
NDO=$(getv MAMBA_NDO_URL)
[[ -n "$NDO" ]] && probe ndo "$NDO" 443 yes "$(vmode MAMBA_NDO_VERIFY_TLS)" MAMBA_NDO_VERIFY_TLS
LLM=$(getv MAMBA_LLM_BASE_URL)
llm_path="${LLM#*://}"; llm_path="${llm_path#*/}"; [[ "${LLM#*://}" == */* ]] || llm_path=""
if [[ -n "$LLM" && -z "${llm_path%/}" ]]; then
  row WARN ai-api-url "MAMBA_LLM_BASE_URL has no path: Mamba adds /v1 (OpenAI-compatible); set the full path if your gateway differs"
fi
[[ "$LLM" == http://* ]] && probe ai-api "$LLM" 80 no || probe ai-api "$LLM" 443 yes "$(vmode MAMBA_LLM_VERIFY_TLS)" MAMBA_LLM_VERIFY_TLS
LDAP=$(getv MAMBA_LDAP_URL)
[[ "$LDAP" == ldaps://* ]] && probe ldap "$LDAP" 636 yes || probe ldap "$LDAP" 389 starttls
probe smb "$(getv MAMBA_SMB_SERVER)" 445 no
SMTP=$(getv MAMBA_SMTP_HOST)
SMTP_PORT=$(getv MAMBA_SMTP_PORT)
[[ -n "$SMTP" ]] && probe smtp "$SMTP" "${SMTP_PORT:-25}" no

echo
echo "$PASS pass, $WARN warn, $FAIL fail"
(( FAIL == 0 ))
