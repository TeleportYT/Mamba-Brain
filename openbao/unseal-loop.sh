#!/bin/sh
# Keeps OpenBao unsealed (runs in the openbao-unseal container, restart: unless-stopped).
#
# After a host or Docker restart, Docker brings every service back by its restart policy, but OpenBao starts
# SEALED and openbao-init (a one-shot) does not run again: every secret read failed until someone ran
# `docker compose up -d`. This loop unseals it within seconds with the same key openbao-init stored in the
# private bao-keys volume (see the LAB NOTE in bootstrap.sh; if that file was deleted, it only reports).
KEYS=/keys/init.txt
warned=""
echo "[bao-unseal] watching $BAO_ADDR"
while :; do
  if bao status -format=json 2>/dev/null | grep -q '"sealed": true'; then
    if [ -s "$KEYS" ]; then
      KEY=$(awk -F': ' '/Unseal Key 1/ {print $2}' "$KEYS")
      if bao operator unseal "$KEY" >/dev/null 2>&1; then
        echo "[bao-unseal] OpenBao was sealed (restart?): unsealed"
      else
        echo "[bao-unseal] OpenBao is sealed and the stored key did not unseal it"
      fi
    elif [ -z "$warned" ]; then
      echo "[bao-unseal] OpenBao is sealed and $KEYS is gone: unseal it by hand (bao operator unseal)"
      warned=1
    fi
  fi
  sleep 5
done
