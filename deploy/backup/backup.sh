#!/usr/bin/env bash
# Dump the database, prove the dump restores, copy it off the server, prune old dumps.
# Runs in the backup container (deploy/backup/Dockerfile). The connection comes from PG* variables.
#   backup.sh loop     one backup every BACKUP_INTERVAL_SECONDS, forever (the default)
#   backup.sh once     one backup now; exits non-zero if any step fails
#   backup.sh verify   restore-check the newest dump only
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/backups}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
INTERVAL="${BACKUP_INTERVAL_SECONDS:-86400}"

log() { printf '%s backup: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

run_once() {
  local stamp file
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  file="$BACKUP_DIR/${PGDATABASE}-${stamp}.dump"
  mkdir -p "$BACKUP_DIR"
  pg_dump --no-password --format=custom --file "$file.partial"
  mv "$file.partial" "$file"
  log "wrote $file ($(du -h "$file" | cut -f1))"

  # A dump that does not restore is not a backup.
  verify-restore.sh "$file"

  if [[ -n "${BACKUP_S3_URI:-}" ]]; then
    local endpoint=()
    if [[ -n "${BACKUP_S3_ENDPOINT_URL:-}" ]]; then endpoint=(--endpoint-url "$BACKUP_S3_ENDPOINT_URL"); fi
    aws "${endpoint[@]}" s3 cp --only-show-errors "$file" "${BACKUP_S3_URI%/}/$(basename "$file")"
    log "uploaded to ${BACKUP_S3_URI%/}/$(basename "$file")"
  fi

  find "$BACKUP_DIR" -maxdepth 1 -name "${PGDATABASE}-*.dump" -mtime "+${KEEP_DAYS}" -delete
  find "$BACKUP_DIR" -maxdepth 1 -name '*.partial' -mmin +120 -delete
  date -u +%Y-%m-%dT%H:%M:%SZ > "$BACKUP_DIR/LAST_SUCCESS"
  log "done"
}

case "${1:-loop}" in
  once) run_once ;;
  verify) verify-restore.sh ;;
  loop)
    trap 'exit 0' TERM INT
    log "one backup every ${INTERVAL}s, keeping ${KEEP_DAYS} days in ${BACKUP_DIR}"
    while true; do
      # A child process, so that set -e stops a failed run at the step that failed.
      if ! "$0" once; then log "FAILED; next attempt in ${INTERVAL}s"; fi
      sleep "$INTERVAL" &
      wait $!
    done ;;
  *) echo "usage: backup.sh [loop|once|verify]" >&2; exit 2 ;;
esac
