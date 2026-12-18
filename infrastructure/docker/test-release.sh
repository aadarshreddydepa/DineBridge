#!/usr/bin/env bash
# Test change selection without connecting to a deployment host or running Docker.
set -euo pipefail
script=$(cd "$(dirname "$0")" && pwd)/release.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
git init -q -b main
git config user.name 'Test'
git config user.email 'test@example.invalid'
git remote add origin .
git commit -q --allow-empty -m base
git update-ref refs/dinebridge/deployed HEAD
mkdir -p bin
printf 'bin/\ncalls\n' >> .git/info/exclude
cat >bin/docker <<'MOCK'
#!/usr/bin/env bash
echo "$*" >> calls
if [[ $* == *"ps --services --status running" && ${PAYMENTS:-} == on ]]; then
  echo payment-jobs
fi
if [[ $* == *"exec -T api"* && ${FAIL_READY:-} == yes ]]; then
  exit 1
fi
MOCK
chmod +x bin/docker
export PATH="$work/bin:$PATH"
exercise() {
  local file=$1 expected=$2
  mkdir -p "$(dirname "$file")"
  touch "$file"
  git add "$file"
  git commit -qm change
  : >calls
  if [[ $file == database/migrations/* ]]; then
    if bash "$script" "$(git rev-parse HEAD)" no; then exit 1; fi
    test ! -s calls
  fi
  bash "$script" "$(git rev-parse HEAD)" yes
  grep -Fqx "compose --env-file deploy/aws.env -f compose.aws.yaml -f infrastructure/docker/portals.yaml --profile payments up --no-deps --no-build -d --wait $expected" calls
  [[ $(git rev-parse refs/dinebridge/deployed) == "$(git rev-parse HEAD)" ]]
}
exercise frontend/apps/guest-portal/App.tsx guest-portal
exercise frontend/apps/staff-portal/StaffApp.tsx staff-portal
exercise frontend/apps/admin-portal/AdminApp.tsx admin-portal
exercise frontend/packages/workspace/Workspace.tsx 'staff-portal admin-portal'
exercise frontend/packages/ui/mount.tsx 'guest-portal staff-portal admin-portal'
exercise apps/api/api/orders.py 'api worker'
exercise apps/worker/outbox.py worker
PAYMENTS=on exercise apps/worker/payments.py payment-jobs
PAYMENTS=on exercise apps/api/api/billing/service.py 'api worker payment-jobs'
exercise frontend/infrastructure/separate.caddy web
exercise database/migrations/001.sql 'api worker'
grep -q 'backup once' calls
grep -q 'python database/migrate.py' calls
previous=$(git rev-parse HEAD)
touch frontend/index.html
git add frontend/index.html
git commit -qm guest
if FAIL_READY=yes bash "$script" "$(git rev-parse HEAD)" no; then exit 1; fi
[[ $(git rev-parse refs/dinebridge/deployed) == "$previous" ]]
bash "$script" "$(git rev-parse HEAD)" no
[[ $(git rev-parse refs/dinebridge/deployed) == "$(git rev-parse HEAD)" ]]
