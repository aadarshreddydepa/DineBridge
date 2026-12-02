#!/usr/bin/env bash
# Dump the database, prove the dump restores, copy it off the server, prune old dumps.
# Runs in the backup container (deploy/backup/Dockerfile). The connection comes from PG* variables.
#   backup.sh loop     one backup every BACKUP_INTERVAL_SECONDS, forever (the default)
#   backup.sh once     one backup now; exits non-zero if any step fails
#   backup.sh verify   restore-check the newest dump only
set -euo pipefail
umask 077  # a dump holds every tenant's data: readable by this user only

BACKUP_DIR="${BACKUP_DIR:-/backups}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
INTERVAL="${BACKUP_INTERVAL_SECONDS:-86400}"

log() { printf '%s backup: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

# Runs after every cycle, failed or not: repeated failures must not fill the disk.
prune() {
  find "$BACKUP_DIR" -maxdepth 1 \( -name "${PGDATABASE}-*.dump" -o -name "${PGDATABASE}-*.dump.failed" \) \
    -mtime "+${KEEP_DAYS}" -delete || true
  find "$BACKUP_DIR" -maxdepth 1 -name '*.partial' -mmin +120 -delete || true
}

run_once() {
  local stamp file
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  file="$BACKUP_DIR/${PGDATABASE}-${stamp}.dump"
  pg_dump --no-password --format=custom --file "$file.partial"
  mv "$file.partial" "$file"
  log "wrote $file ($(du -h "$file" | cut -f1))"

  # A dump that does not restore is not a backup. Renamed, so the newest *.dump is always one
  # that restored; kept for KEEP_DAYS so the failure can be looked into.
  if ! verify-restore.sh "$file"; then
    mv "$file" "$file.failed"
    log "FAILED: the dump did not pass the restore check; kept as $file.failed"
    return 1
  fi

  if [[ -n "${BACKUP_S3_URI:-}" ]]; then
    local endpoint=()
    if [[ -n "${BACKUP_S3_ENDPOINT_URL:-}" ]]; then endpoint=(--endpoint-url "$BACKUP_S3_ENDPOINT_URL"); fi
    aws "${endpoint[@]}" s3 cp --only-show-errors "$file" "${BACKUP_S3_URI%/}/$(basename "$file")"
    log "uploaded to ${BACKUP_S3_URI%/}/$(basename "$file")"
  fi

  # The books: every bill adds up and every number series is whole (migration 024). Skipped on a
  # database that has not been upgraded yet. The dump above is kept and uploaded either way; a
  # report that is not empty fails the run, so LAST_SUCCESS goes stale and monitoring notices.
  if [[ "$(psql --no-password -XAtc "SELECT to_regprocedure('billing_integrity_report()') IS NOT NULL")" == "t" ]]; then
    local problems
    problems="$(psql --no-password -XAt -v ON_ERROR_STOP=1 -c "SELECT count(*) FROM billing_integrity_report()")"
    if [[ "$problems" != "0" ]]; then
      log "FAILED: billing_integrity_report() returned $problems row(s); run check_billing_integrity through ops"
      return 1
    fi
    log "billing integrity report: empty"
  fi
  date -u +%Y-%m-%dT%H:%M:%SZ > "$BACKUP_DIR/LAST_SUCCESS"
  log "done"
}

case "${1:-loop}" in
  once)
    mkdir -p "$BACKUP_DIR"
    trap prune EXIT  # also when a step above failed and set -e ended the run
    run_once ;;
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
