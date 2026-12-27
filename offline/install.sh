#!/usr/bin/env bash
# Run on the AIR-GAPPED host, inside the copied bundle directory.
#   ./install.sh [--dir /opt/mamba-brain] [--with-llm] [--sim] [--force]
# Verifies checksums, loads images, unpacks source + models, runs the preflight
# (host + network + TLS to every system), starts the stack with --no-build (no
# registry or internet access), then runs the self-check and the contract test.
# First run: it creates .env and stops so you can fill it in; run it again after.
set -euo pipefail
BUNDLE="$(cd "$(dirname "$0")" && pwd)"
DEST=/opt/mamba-brain
FILES=(-f docker-compose.yml)
FORCE=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dir) DEST="$2"; shift 2 ;;
    --with-llm) FILES+=(-f docker-compose.llm.yml); shift ;;
    --sim) FILES+=(-f docker-compose.sim.yml); shift ;;
    --force) FORCE=1; shift ;;
    *) echo "unknown arg $1"; exit 2 ;;
  esac
done

echo "==> verifying bundle checksums"
(cd "$BUNDLE" && sha256sum --quiet -c SHA256SUMS)

echo "==> checking architecture"
WANT="$(cat "$BUNDLE/images/PLATFORM.txt" 2>/dev/null || echo linux/amd64)"
case "$(uname -m)" in x86_64|amd64) HOST=linux/amd64 ;; aarch64|arm64) HOST=linux/arm64 ;; *) HOST="linux/$(uname -m)" ;; esac
if [[ "$HOST" != "$WANT" ]]; then
  echo "ERROR: bundle is for $WANT but this host is $HOST. Rebuild with: offline/build-bundle.sh --platform $HOST" >&2
  exit 1
fi

echo "==> loading images"
gunzip -c "$BUNDLE/images/mamba-images.tar.gz" | docker load
while read -r img; do
  got=$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$img" 2>/dev/null || echo missing)
  [[ "$got" == "$WANT" ]] || { echo "ERROR: $img is $got after load (expected $WANT)" >&2; exit 1; }
done < "$BUNDLE/images/IMAGES.txt"

echo "==> installing to $DEST"
mkdir -p "$DEST"
tar -xzf "$BUNDLE/mamba-brain-src.tar.gz" -C "$DEST" --strip-components=1
mkdir -p "$DEST/models" "$DEST/imports" "$DEST/llm-auth"  # imports/: on-prem data to index, llm-auth/: login script (kept on upgrade)
cp -rn "$BUNDLE/models/." "$DEST/models/"
# Docling's models follow the Docling version in this release's image: refresh them on upgrade
[[ -d "$BUNDLE/models/docling" ]] && mkdir -p "$DEST/models/docling" && cp -r "$BUNDLE/models/docling/." "$DEST/models/docling/"
# The knowledge pack is replaced as a whole, so pages removed from it disappear from the index too
if [[ -d "$BUNDLE/knowledge-pack" ]]; then
  rm -rf "$DEST/knowledge-pack" && cp -r "$BUNDLE/knowledge-pack" "$DEST/knowledge-pack"
fi
cd "$DEST"
# The compose file names images mamba-brain/*:$MAMBA_VERSION, so .env must name the version this bundle loaded
# (a fresh .env.example, or an older install's .env, would point at images that are not on this host).
BUNDLE_VERSION="$(sed -n 's#^mamba-brain/backend:##p' "$BUNDLE/images/IMAGES.txt" | head -1)"
set_version() {
  [[ -n "$BUNDLE_VERSION" ]] || return 0
  if grep -q '^MAMBA_VERSION=' .env; then sed -i "s#^MAMBA_VERSION=.*#MAMBA_VERSION=$BUNDLE_VERSION#" .env
  else echo "MAMBA_VERSION=$BUNDLE_VERSION" >> .env; fi
}
if [[ ! -f tls/server.crt || ! -f tls/ca.pem ]]; then
  echo "   no TLS material in $DEST/tls: generating LAB certs (replace with your internal CA's, see tls/README.md)"
  offline/make-lab-certs.sh
fi
if [[ ! -f .env ]]; then
  cp .env.example .env
  set_version
  echo
  echo "   Created $DEST/.env from .env.example. Fill in the hostnames (MAMBA_APIC_SITES, Avi, Grafana,"
  echo "   the AI API, LDAP, SMB), put your internal CA chain in $DEST/tls/ca.pem, then run ./install.sh again."
  exit 0
fi
set_version
echo "   release $BUNDLE_VERSION"

echo "==> preflight (host, DNS, TCP and TLS to every system; nothing is changed)"
PF_ARGS=(--env .env --ca tls/ca.pem)
[[ -n "$(docker compose "${FILES[@]}" ps -q proxy 2>/dev/null)" ]] && { PF_ARGS+=(--upgrade); echo "   existing install found: upgrading (data, .env and tls/ are kept)"; }
if ! offline/preflight.sh "${PF_ARGS[@]}"; then
  if [[ "$FORCE" != 1 ]]; then
    echo "Preflight found problems (above). Fix them, or re-run with --force to install anyway." >&2
    exit 1
  fi
  echo "   --force: continuing despite preflight failures"
fi

echo "==> starting (no build, no pulls)"
docker compose "${FILES[@]}" up -d --no-build --pull never
echo "==> waiting for backend health"
for _ in $(seq 1 60); do
  docker compose "${FILES[@]}" exec -T backend python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/health')" 2>/dev/null && break
  sleep 5
done || true
docker compose "${FILES[@]}" exec -T backend python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/health')" 2>/dev/null \
  || echo "   WARNING: backend is not healthy after 5 minutes: docker compose logs backend" >&2

echo "==> self-check"
docker compose "${FILES[@]}" exec -T backend python -m app.selfcheck --json /tmp/selfcheck.json || true
docker compose "${FILES[@]}" cp backend:/tmp/selfcheck.json ./selfcheck.json 2>/dev/null || true
echo "==> contract test (real APIC/Avi/Grafana/AI API vs what Mamba expects; counts and timings only)"
docker compose "${FILES[@]}" exec -T backend python -m app.contract --json /tmp/contract.json || true
docker compose "${FILES[@]}" cp backend:/tmp/contract.json ./contract.json 2>/dev/null || true
echo
echo "Done. UI: https://<MAMBA_HOSTNAME>/   Reports: $DEST/selfcheck.json, $DEST/contract.json"
echo "Next: load the read-only credentials with offline/bao-put.sh (docs/ONPREM-INSTALL.md step 6), then re-run:"
echo "  docker compose exec backend python -m app.selfcheck --ldap-user 'CORP\\you'"
echo "  docker compose exec backend python -m app.contract"
echo "Then check the whole system (safe to share: pass/fail, counts and timings; docs/SYSTEM-CHECK.md):"
echo "  docker compose exec backend python -m app.syscheck --ldap-user 'CORP\\you'"
