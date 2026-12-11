#!/usr/bin/env bash
# Restore a backup made by offline/backup.sh (run in the install directory):
#
#   offline/restore.sh BACKUP_DIR [--config] [--yes]
#
# Replaces the OpenBao data, unseal material, AppRole, Postgres data and its secret with the backup.
# --config also restores .env and tls/ from it. Use the same Mamba release as the backup, or newer
# (a newer release migrates the database on start).
set -euo pipefail
cd "$(dirname "$0")/.."
SRC="$(cd "${1:?usage: offline/restore.sh BACKUP_DIR [--config] [--yes]}" && pwd)"
shift
WITH_CONFIG=""; YES=""
for a in "$@"; do case "$a" in --config) WITH_CONFIG=--config ;; --yes) YES=1 ;; *) echo "unknown arg $a"; exit 2 ;; esac; done
VOLUMES=(bao-data bao-keys approle pg-secret pg-data)
TOOL_IMAGE=$(docker compose config --images | grep '^openbao/' | head -1)

echo "==> verifying the backup"
(cd "$SRC" && sha256sum --quiet -c SHA256SUMS)
[[ "$WITH_CONFIG" == --config ]] && { echo "==> restoring .env and tls/"; tar xzf "$SRC/config.tgz"; }

if [[ -z "$YES" ]]; then
  read -r -p "This REPLACES the current Mamba data with $SRC. Type 'restore' to continue: " ok
  [[ "$ok" == restore ]] || { echo "aborted"; exit 1; }
fi

docker compose down
docker compose create --no-build --pull never >/dev/null 2>&1 || docker compose up --no-start --no-build --pull never
PROJECT=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' \
  "$(docker compose ps -aq postgres)")
for v in "${VOLUMES[@]}"; do
  echo "    volume $v"
  docker run --rm --user 0 -v "${PROJECT}_$v:/data" -v "$SRC:/in:ro" --entrypoint sh "$TOOL_IMAGE" \
    -c "find /data -mindepth 1 -delete && tar xzf /in/vol-$v.tgz -C /data"
done
echo "==> starting"
docker compose up -d --no-build --pull never
echo "Restored from $SRC. Check with: docker compose exec backend python -m app.selfcheck"
