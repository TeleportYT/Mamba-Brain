#!/usr/bin/env bash
# Lab-only TLS: a throwaway CA + server cert for the proxy and the simulator.
# On-prem, replace tls/server.crt|key with a cert from your internal CA and
# tls/ca.pem with that CA's chain (see tls/README.md).
#   offline/make-lab-certs.sh [hostname]
set -euo pipefail
HOST="${1:-${MAMBA_HOSTNAME:-mamba.lab}}"
DIR="$(cd "$(dirname "$0")/.." && pwd)/tls"
mkdir -p "$DIR" && cd "$DIR"
if [[ -f server.crt ]]; then echo "tls/server.crt exists; delete it to regenerate"; exit 0; fi
openssl req -x509 -newkey rsa:3072 -nodes -days 825 -keyout ca.key -out ca.pem \
  -subj "/CN=Mamba Lab CA" -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -keyout server.key -out server.csr -subj "/CN=$HOST" 2>/dev/null
cat > san.ext <<EXT
basicConstraints=CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:$HOST,DNS:localhost,DNS:sim,DNS:proxy,IP:127.0.0.1
EXT
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 825 -out server.crt -extfile san.ext 2>/dev/null
rm -f server.csr san.ext ca.srl
chmod 600 ca.key server.key
chmod 644 server.key  # nginx/sim containers run as non-root
echo "lab certs written to $DIR (CA: ca.pem, server: server.crt for $HOST)"
