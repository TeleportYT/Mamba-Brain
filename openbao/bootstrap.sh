#!/bin/sh
# Idempotent OpenBao bootstrap for Mamba Brain (runs in the openbao-init container).
#
# LAB NOTE: for a single-node lab this stores the unseal key in a private
# docker volume so the stack can restart unattended. In production, use
# Shamir shares held by people or a transit/HSM auto-unseal, and delete
# /keys/init.txt after first boot.
set -eu

KEYS=/keys/init.txt
APPROLE_DIR=/run/mamba-approle
PG_SECRET_DIR=/run/pg-secret

rand() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c "${1:-40}"; }

status_json=$(bao status -format=json 2>/dev/null || true)

if echo "$status_json" | grep -q '"initialized": false'; then
  echo "[bao-init] initialising OpenBao"
  bao operator init -key-shares=1 -key-threshold=1 > "$KEYS"
  chmod 600 "$KEYS"
fi

UNSEAL_KEY=$(awk -F': ' '/Unseal Key 1/ {print $2}' "$KEYS")
ROOT_TOKEN=$(awk -F': ' '/Initial Root Token/ {print $2}' "$KEYS")

if bao status -format=json 2>/dev/null | grep -q '"sealed": true'; then
  echo "[bao-init] unsealing"
  bao operator unseal "$UNSEAL_KEY" >/dev/null
fi

export BAO_TOKEN="$ROOT_TOKEN"

# KV v2 at secret/
bao secrets list -format=json | grep -q '"secret/"' || bao secrets enable -path=secret kv-v2

# Policies
bao policy write mamba-backend-ro /bootstrap/init-policies.hcl
bao policy write mamba-admin-seed /bootstrap/admin-seed-policy.hcl

# AppRole for the backend
bao auth list -format=json | grep -q '"approle/"' || bao auth enable approle
bao write auth/approle/role/mamba-backend \
  token_policies=mamba-backend-ro \
  token_ttl=1h token_max_ttl=24h \
  secret_id_num_uses=0 secret_id_ttl=0 >/dev/null

mkdir -p "$APPROLE_DIR" "$PG_SECRET_DIR"
bao read -field=role_id auth/approle/role/mamba-backend/role-id > "$APPROLE_DIR/role_id"
if [ ! -s "$APPROLE_DIR/secret_id" ]; then
  bao write -f -field=secret_id auth/approle/role/mamba-backend/secret-id > "$APPROLE_DIR/secret_id"
fi
chmod 644 "$APPROLE_DIR/role_id" "$APPROLE_DIR/secret_id"

# Platform secrets (generated once)
if ! bao kv get secret/mamba/platform >/dev/null 2>&1; then
  echo "[bao-init] generating platform secrets"
  bao kv put secret/mamba/platform \
    db_password="$(rand 32)" \
    jwt_secret="$(rand 64)" \
    grafana_webhook_secret="$(rand 40)" >/dev/null
fi
bao kv get -field=db_password secret/mamba/platform > "$PG_SECRET_DIR/password"
chmod 644 "$PG_SECRET_DIR/password"

# Demo placeholders for infra creds so the stack boots. Real values are loaded
# by an admin with the mamba-admin-seed policy (see README "Loading credentials").
if [ "${MAMBA_DEMO_MODE:-true}" = "true" ]; then
  for p in apic avi grafana smb ldap; do
    bao kv get "secret/mamba/$p" >/dev/null 2>&1 || bao kv put "secret/mamba/$p" placeholder=true >/dev/null
  done
fi

echo "[bao-init] done"
