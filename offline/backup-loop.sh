#!/bin/sh
# Scheduled backups, run by the `backup` service in docker-compose.yml (M3). Every day at MAMBA_BACKUP_TIME
# (local time, MAMBA_TZ) it writes backups/mamba-auto-<date>/ in the install folder and keeps the newest
# MAMBA_BACKUP_KEEP. Same layout as offline/backup.sh, so offline/restore.sh restores either kind:
#
#   postgres.dump           logical dump (pg_dump -Fc), taken while Mamba runs: nothing stops
#   vol-bao-data.tgz ...    OpenBao data, unseal material, AppRole, the Postgres secret
#   config.tgz              .env and tls/
#
# Unlike offline/backup.sh it never stops the stack, so it copies the database as a dump only (no raw
# pg-data volume); restore.sh loads the dump into a fresh database.
# THE BACKUP HOLDS THE OPENBAO UNSEAL KEY AND ROOT TOKEN: the folder is admin-only (mode 700/600).
# The result of every run goes to /status/backup.json, which the Health page reads.
set -u
OUT_ROOT=/backups
STATUS=/status/backup.json
KEEP="${MAMBA_BACKUP_KEEP:-7}"
AT="${MAMBA_BACKUP_TIME:-03:30}"
mkdir -p /status "$OUT_ROOT"
umask 077
status() { printf '%s\n' "$1" > "$STATUS" && chmod 644 "$STATUS"; }  # the backend (not root) reads it

json() {  # ok error dir size_mb took_s
  next="$(next_run_iso)"
  printf '{"at": "%s", "ok": %s, "error": "%s", "dir": "%s", "size_mb": %s, "took_s": %s, "next": "%s", "keep": %s, "time": "%s"}\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$(printf '%s' "$2" | tr '"\\\n' "'/ " | cut -c1-300)" "$3" "${4:-0}" "${5:-0}" \
    "$next" "$KEEP" "$AT" > "$STATUS.tmp" && chmod 644 "$STATUS.tmp" && mv "$STATUS.tmp" "$STATUS"
}

next_epoch() {
  now=$(date +%s)
  t=$(date -d "today $AT" +%s 2>/dev/null) || return 1
  [ "$t" -le "$now" ] && t=$((t + 86400))
  echo "$t"
}
next_run_iso() { e=$(next_epoch) && date -u -d "@$e" +%Y-%m-%dT%H:%M:%SZ; }

if [ "$AT" = "off" ] || [ -z "$AT" ]; then
  status '{"disabled": true, "time": "off"}'
  echo "scheduled backups are off (MAMBA_BACKUP_TIME=off)"; exec sleep infinity
fi
if ! next_epoch >/dev/null; then
  status "{\"disabled\": true, \"error\": \"MAMBA_BACKUP_TIME=$AT is not HH:MM\"}"
  echo "MAMBA_BACKUP_TIME=$AT is not HH:MM"; exec sleep infinity
fi
# keep the last result across restarts; only write "scheduled" when there is none yet
[ -s "$STATUS" ] || status "{\"scheduled\": true, \"next\": \"$(next_run_iso)\", \"keep\": $KEEP, \"time\": \"$AT\"}"

run_backup() {
  start=$(date +%s)
  dir="mamba-auto-$(date +%Y%m%d-%H%M%S)"
  out="$OUT_ROOT/$dir"
  mkdir -p "$out" || { json false "cannot create $out" "" 0 0; return 1; }
  chmod 700 "$out"
  err=""
  PGPASSWORD="$(cat /run/pg-secret/password)" pg_dump -h postgres -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc \
    -f "$out/postgres.dump" 2>"$out/.err" || err="database dump failed: $(head -c 200 "$out/.err")"
  for v in bao-data bao-keys approle pg-secret; do
    [ -n "$err" ] && break
    tar czf "$out/vol-$v.tgz" -C "/vol/$v" . 2>"$out/.err" || err="copy of $v failed: $(head -c 200 "$out/.err")"
  done
  cfg=""; for f in .env tls; do [ -e "/install/$f" ] && cfg="$cfg $f"; done
  # shellcheck disable=SC2086
  [ -z "$err" ] && [ -n "$cfg" ] && { tar czf "$out/config.tgz" -C /install $cfg 2>"$out/.err" || err="copy of .env/tls failed: $(head -c 200 "$out/.err")"; }
  rm -f "$out/.err"
  if [ -n "$err" ]; then
    rm -rf "$out"
    json false "$err" "" 0 $(( $(date +%s) - start ))
    echo "backup FAILED: $err"; return 1
  fi
  echo "auto" > "$out/PROJECT"
  echo "mamba-brain/backend:${MAMBA_VERSION:-unknown}" > "$out/VERSION"
  chmod 600 "$out"/*
  (cd "$out" && sha256sum ./* > SHA256SUMS && chmod 600 SHA256SUMS)
  # keep the newest $KEEP automatic backups; backups made by hand (offline/backup.sh) are never touched
  ls -1d "$OUT_ROOT"/mamba-auto-* 2>/dev/null | sort -r | tail -n +"$((KEEP + 1))" | while read -r old; do rm -rf "$old"; done
  size=$(du -sm "$out" | cut -f1)
  json true "" "backups/$dir" "$size" $(( $(date +%s) - start ))
  echo "backup written to backups/$dir (${size} MB)"
}

[ "${1:-}" = "--now" ] && { run_backup; exit $?; }
echo "scheduled backups daily at $AT ($(date +%Z)), keeping $KEEP"
while :; do
  e=$(next_epoch); sleep $(( e - $(date +%s) ))
  run_backup || true
  sleep 61  # never twice in the same minute
done
