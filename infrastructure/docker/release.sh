#!/usr/bin/env bash
# Run in a dedicated, already provisioned split-portal Compose checkout.
set -euo pipefail
target=${1:?Expected tested main SHA}
migration=${2:-no}
[[ $target =~ ^[a-f0-9]{40}$ ]]
[[ $(git branch --show-current) == main ]]
[[ -z $(git status --porcelain) ]] || { echo "Local changes found"; exit 1; }
git fetch origin main
[[ $(git rev-parse origin/main) == "$target" ]] || { echo "Release superseded"; exit 1; }
# A failed release must not advance the comparison point.
previous=$(git rev-parse --verify refs/dinebridge/deployed) || {
  echo "Record the currently verified release first (see docs/architecture.md)."
  exit 1
}
git merge-base --is-ancestor "$previous" "$target"
changed() { ! git diff --quiet "$previous" "$target" -- "$@"; }
if changed database/migrations && [[ $migration != yes ]]; then
  echo "Review the SQL and approve the migration before release."
  exit 1
fi
git merge --ff-only "$target"
[[ $(git rev-parse HEAD) == "$target" ]]
dc() { docker compose --env-file deploy/aws.env -f compose.aws.yaml -f infrastructure/docker/portals.yaml "$@"; }
dc config --quiet
services=()
# Both commands use the API image. Worker-only edits can leave the HTTP process running.
backend=(apps/api apps/__init__.py manage.py database Dockerfile .dockerignore requirements.txt compose.aws.yaml)
if changed "${backend[@]}" apps/worker; then
  dc build api
  if changed "${backend[@]}"; then
    services+=(api worker)
  elif changed apps/worker/outbox.py apps/worker/__init__.py; then
    services+=(worker)
  fi
  if changed "${backend[@]}" apps/worker/payments.py apps/worker/__init__.py; then
    running=$(dc --profile payments ps --services --status running)
    if grep -qx payment-jobs <<<"$running"; then
      services+=(payment-jobs)
    fi
  fi
fi
shared=(frontend/packages/api-client frontend/packages/types frontend/packages/ui frontend/package.json frontend/package-lock.json frontend/public frontend/vite.config.ts
        frontend/tsconfig.app.json frontend/vite-env.d.ts frontend/Dockerfile.aws frontend/.dockerignore
        frontend/infrastructure/portal.caddy infrastructure/docker/portals.yaml compose.aws.yaml)
for portal in guest staff admin; do
  inputs=(frontend/index.html)
  if [[ $portal != guest ]]; then inputs=("frontend/$portal" frontend/packages/workspace); fi
  if changed "${shared[@]}" "frontend/apps/$portal-portal" "${inputs[@]}"; then
    dc build "$portal-portal"
    services+=("$portal-portal")
  fi
done
if changed frontend/Caddyfile.aws frontend/Dockerfile.aws frontend/infrastructure/separate.caddy infrastructure/docker/portals.yaml compose.aws.yaml; then
  dc build web
  services+=(web)
fi
# Finish every build before changing the schema.
if changed database/migrations; then
  dc run --rm --no-deps -T backup once
  dc run --rm --no-deps -T ops python database/migrate.py
fi
if (( ${#services[@]} )); then
  dc --profile payments up --no-deps --no-build -d --wait "${services[@]}"
fi
dc exec -T api python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/readyz', timeout=10)"
git update-ref refs/dinebridge/deployed "$target" "$previous"
