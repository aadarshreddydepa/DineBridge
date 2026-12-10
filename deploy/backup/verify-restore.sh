#!/usr/bin/env bash
# Restore a dump into a scratch database, compare it with the live one, drop the scratch database.
#   verify-restore.sh [dump-file]     default: the newest dump in BACKUP_DIR
set -euo pipefail
umask 077

BACKUP_DIR="${BACKUP_DIR:-/backups}"
SCRATCH="${PGDATABASE}_restore_check"

dump="${1:-}"
if [[ -z "$dump" ]]; then
  dump="$(ls -1t "$BACKUP_DIR"/"$PGDATABASE"-*.dump 2>/dev/null | head -n 1 || true)"
fi
if [[ -z "$dump" || ! -f "$dump" ]]; then
  echo "verify-restore: no dump found in $BACKUP_DIR" >&2
  exit 1
fi

sql() { psql --no-password -v ON_ERROR_STOP=1 -AtX -d "$1" -c "$2"; }
drop_scratch() { dropdb --no-password --if-exists --force "$SCRATCH"; }
fail() { echo "verify-restore: FAILED for $dump: $*" >&2; exit 1; }
trap drop_scratch EXIT

drop_scratch
createdb --no-password "$SCRATCH"
# The dump holds grants and policies for dinebridge_app and dinebridge_worker; on this server
# those roles exist. On a new server create them (NOLOGIN) before restoring.
pg_restore --no-password --no-owner --exit-on-error --dbname "$SCRATCH" "$dump"

COUNTS="SELECT (SELECT count(*) FROM schema_migration), (SELECT count(*) FROM tenant), (SELECT count(*) FROM orders)"
IFS='|' read -r live_migrations live_tenants live_orders <<<"$(sql "$PGDATABASE" "$COUNTS")"
IFS='|' read -r migrations tenants orders <<<"$(sql "$SCRATCH" "$COUNTS")"

# A failed count query leaves these empty; two empty strings must not compare as equal.
[[ "$migrations" =~ ^[0-9]+$ && "$live_migrations" =~ ^[0-9]+$ ]] || fail "could not count rows in the restored or the live database"
[[ "$migrations" == "$live_migrations" ]] || fail "restored $migrations migrations, live has $live_migrations"
if (( live_tenants > 0 && tenants == 0 )); then fail "restored no tenants, live has $live_tenants"; fi
if (( orders > live_orders )); then fail "restored $orders orders, live has only $live_orders"; fi

date -u +%Y-%m-%dT%H:%M:%SZ > "$BACKUP_DIR/LAST_VERIFIED"
echo "verify-restore: ok $dump migrations=$migrations tenants=$tenants orders=$orders"
