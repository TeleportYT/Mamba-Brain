#!/usr/bin/env bash
# Back up a Mamba Brain install (run in its directory, e.g. /opt/mamba-brain):
#
#   offline/backup.sh [OUT_DIR]          # default: backups/mamba-<date>
#
# Takes a logical Postgres dump while running, then stops the stack for about a minute and copies
# every stateful volume (OpenBao data + unseal material + AppRole, Postgres, its secret) and the
# config (.env, tls/). Everything comes back up and unseals itself afterwards.
#
# THE BACKUP CONTAINS THE OPENBAO UNSEAL KEY AND ROOT TOKEN. Keep it where only admins can read it.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:-backups/mamba-$(date +%Y%m%d-%H%M%S)}"
VOLUMES=(bao-data bao-keys approle pg-secret pg-data)
TOOL_IMAGE=$(docker compose config --images | grep '^openbao/' | head -1)   # has sh + tar, already loaded
umask 077
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
PROJECT=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' \
  "$(docker compose ps -q postgres)")

echo "==> logical database dump (portable across Postgres versions)"
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$OUT/postgres.dump"

echo "==> stopping the stack for a consistent copy"
docker compose stop
for v in "${VOLUMES[@]}"; do
  echo "    volume $v"
  docker run --rm --user 0 -v "${PROJECT}_$v:/data:ro" -v "$OUT:/out" --entrypoint tar "$TOOL_IMAGE" \
    czf "/out/vol-$v.tgz" -C /data .
done
tar czf "$OUT/config.tgz" .env tls
echo "$PROJECT" > "$OUT/PROJECT"
cat VERSION 2>/dev/null > "$OUT/VERSION" || docker compose config --images | grep '^mamba-brain/backend' > "$OUT/VERSION"
chmod 600 "$OUT"/*
(cd "$OUT" && sha256sum ./* > SHA256SUMS)

echo "==> starting again (OpenBao unseals itself)"
docker compose up -d --no-build --pull never
du -sh "$OUT"
echo "Backup written to $OUT  (contains the OpenBao unseal key: keep it admin-only)"
