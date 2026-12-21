#!/usr/bin/env bash
# Run from the repository root. No customer data, API keys or database needed.
set -euo pipefail
project="portal-check-$$"
network=$(docker network create "$project")
containers=()
cleanup() {
  for id in "${containers[@]}"; do docker container rm -fv "$id" >/dev/null; done
  docker network rm "$network" >/dev/null
}
trap cleanup EXIT
for target in staff-portal admin-portal guest-portal gateway combined; do
  tag="dinebridge-check:$target"
  docker build -q -f frontend/Dockerfile.aws --target "$target" -t "$tag" frontend
  args=(--network "$network" --network-alias "$target")
  case "$target" in
    gateway|combined) args+=(-e APP_DOMAIN=:80 -p 127.0.0.1::80) ;;
  esac
  id=$(docker run -d "${args[@]}" "$tag")
  containers+=("$id")
  case "$target" in
    staff-portal|admin-portal) docker exec "$id" test ! -e /srv/index.html; continue ;;
    guest-portal) docker exec "$id" test ! -e /srv/staff/index.html; continue ;;
  esac
  origin="http://$(docker port "$id" 80/tcp)"
  curl --retry 8 --retry-all-errors --retry-delay 1 -fsS -o /dev/null "$origin/menu" || {
    docker logs "$id"
    exit 1
  }
  for path in /staff /staff/ "/staff/setup?token=example" /staff/reports/sales /admin /admin/team /admin/reports/sales /admin/settings / /menu /demo; do
    case "$path" in /staff*) app=staff ;; /admin*) app=admin ;; *) app=guest ;; esac
    html=$(curl -fsS "$origin$path")
    script=$(printf '%s' "$html" | grep -oE "/assets/$app/[^\"]+\.js" | head -1)
    curl -fsS -o /dev/null -w '%{content_type}' "$origin$script" | grep -Eq '^(text|application)/javascript'
    [[ $(curl -sS -o /dev/null -w '%{http_code}' "$origin/assets/$app/missing.js") == 404 ]]
    echo "$target $path -> $script"
  done
done
