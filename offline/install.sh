#!/usr/bin/env bash
# Run on the AIR-GAPPED host, inside the copied bundle directory.
#   ./install.sh [--dir /opt/mamba-brain] [--with-llm] [--sim]
# Verifies checksums, loads images, unpacks source + models, starts the stack
# with --no-build (no registry or internet access), then runs the self-check.
set -euo pipefail
BUNDLE="$(cd "$(dirname "$0")" && pwd)"
DEST=/opt/mamba-brain
FILES=(-f docker-compose.yml)
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dir) DEST="$2"; shift 2 ;;
    --with-llm) FILES+=(-f docker-compose.llm.yml); shift ;;
    --sim) FILES+=(-f docker-compose.sim.yml); shift ;;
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
mkdir -p "$DEST/models"
cp -rn "$BUNDLE/models/." "$DEST/models/"
cd "$DEST"
[[ -f .env ]] || { cp .env.example .env; echo "   created .env from .env.example: EDIT IT (hostnames, MAMBA_DEMO_MODE=false)"; }
if [[ ! -f tls/server.crt || ! -f tls/ca.pem ]]; then
  echo "   no TLS material in $DEST/tls: generating LAB certs (replace with your internal CA's, see tls/README.md)"
  offline/make-lab-certs.sh
fi

echo "==> starting (no build, no pulls)"
docker compose "${FILES[@]}" up -d --no-build --pull never
echo "==> waiting for backend health"
for _ in $(seq 1 60); do
  docker compose "${FILES[@]}" exec -T backend python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/health')" 2>/dev/null && break
  sleep 5
done

echo "==> self-check"
docker compose "${FILES[@]}" exec -T backend python -m app.selfcheck --json /tmp/selfcheck.json || true
docker compose "${FILES[@]}" cp backend:/tmp/selfcheck.json ./selfcheck.json 2>/dev/null || true
echo
echo "Done. UI: https://<MAMBA_HOSTNAME>/   Report: $DEST/selfcheck.json"
echo "Next: load real read-only credentials into OpenBao (README 'Loading credentials'), then re-run:"
echo "  docker compose exec backend python -m app.selfcheck --ldap-user 'CORP\\you'"
