# DineBridge monorepo

DineBridge has three browser applications and two Python runtimes. Keep one checkout and use the root as the working directory. The portals use one origin so a visit, staff login, QR redirect and event stream keep their existing cookie and CSRF behavior.

| Directory | Responsibility |
| --- | --- |
| `apps/api/api` | Django endpoints, tenant security, billing, service rules and command discovery |
| `apps/api/dinebridge` | Django settings, ASGI and routing |
| `apps/worker` | Outbox publisher and optional payment reconciliation command implementations |
| `database` | Ordered SQL, rollback scripts, role provisioning and integrity checks |
| `frontend/apps/guest-portal` | Guest menu, order tracking, games and checkout |
| `frontend/apps/staff-portal` | Setup, floor, kitchen, waiter, tables, QR codes and billing |
| `frontend/apps/admin-portal` | Reports, menu, team and restaurant settings |
| `frontend/packages/workspace` | Shared staff authentication, outlet selection, navigation, account controls and styles |
| `frontend/packages/ui` | Shared styles, fonts, React mount, menu browser and bill components |
| `frontend/packages/api-client` | HTTP client, event streams and checkout integration |
| `frontend/packages/types` | Shared domain and billing contracts |
| `tests` and `tests/e2e` | Backend tests and Playwright journeys |
| `infrastructure/docker` | Split web deployment, release logic and smoke checks |
| `infrastructure/oracle-cloud` | Private demo bundle generator |

The root links `api`, `dinebridge`, `db` and `frontend/e2e` keep old Python imports, runbooks and test commands working. Use a Git checkout with symlinks enabled. Edit only the canonical directories. The Docker build reads canonical paths directly. SQL migration numbers, database names, Docker volumes and role permissions are unchanged. The worker shares the API image and Python dependencies. Only the one-off ops service gets owner credentials.

## Staff workspaces

Owners and managers can switch between Operations and Administration from the sidebar or phone navigation. A switch loads the other application on the same origin. Each app checks the signed-in user and validates the outlet saved in the current tab against the user's current assignments. Both use the existing Django API and database. The API enforces authorization on every protected action.

Administration opens the last permitted screen for that outlet, defaulting to Reports when enabled and Menu otherwise. Team is at `/admin/team`. Previous `/staff/reports/…`, `/staff/menu`, `/staff/settings` and manager `/staff/account` links forward to the corresponding administration screen after sign-in. Other employees keep their personal `/staff/account` screen. Password setup links stay under `/staff/setup`.

## Develop locally

Follow [the local database setup](../README.md#local-database) on first use. Thereafter start the existing stack and all three portals with these commands.

```sh
REPORTS_ENABLED=1 GAMES_ENABLED=1 docker compose up -d --build db redis api worker
npm --prefix frontend ci
npm --prefix frontend run dev
```

Open [operations](http://127.0.0.1:5173/staff), [administration](http://127.0.0.1:5173/admin) or [guest demo](http://127.0.0.1:5173/demo). Vite proxies API, upload and QR requests. All three apps share the lockfile in frontend. Import shared code through `@dinebridge/ui/…`, `@dinebridge/api-client` and `@dinebridge/types`. Keep feature code in the portal that owns it. The isolated Docker builds copy only that portal and shared packages, so a direct import from its sibling fails CI.

| Command | Output |
| --- | --- |
| `npm --prefix frontend run build:staff` | `frontend/dist-staff/staff/index.html` and `/assets/staff/` |
| `npm --prefix frontend run build:admin` | `frontend/dist-admin/admin/index.html` and `/assets/admin/` |
| `npm --prefix frontend run build:guest` | `frontend/dist-guest/index.html` and `/assets/guest/` |
| `npm --prefix frontend run build` | All three HTML entries in `frontend/dist` for the existing web deployment and Vercel |

Run `uv run pytest -q` against a disposable test database. Run `npm --prefix tests/e2e ci` and follow the [browser test guide](../tests/e2e/README.md). Run `bash infrastructure/docker/check-portals.sh` to exercise both Docker routing layouts on temporary loopback ports.

## Run the separate portals locally

After the local database and roles are configured, stop Vite to free port 5173. Run these commands from the repository root. Use the same Compose files throughout this session so the gateway and portal containers stay in scope.

```sh
export COMPOSE_FILE=compose.yaml:infrastructure/docker/local.yaml:infrastructure/docker/portals.yaml
export REPORTS_ENABLED=1 GAMES_ENABLED=1
docker compose build api staff-portal admin-portal guest-portal web
docker compose up -d --wait api worker staff-portal admin-portal guest-portal web
curl --fail http://127.0.0.1:5173/readyz
```

The gateway serves [operations](http://127.0.0.1:5173/staff), [administration](http://127.0.0.1:5173/admin) and [guest demo](http://127.0.0.1:5173/demo) over loopback HTTP. The browser CI job exercises this layout. For a staff-only update run `docker compose up -d --build --no-deps --wait staff-portal`. Substitute `admin-portal` for an administration update or `guest-portal` for a guest-only update. To switch back to hot reload, run the following in the same shell. The database, API and worker keep running.

```sh
docker compose stop web staff-portal admin-portal guest-portal
unset COMPOSE_FILE
npm --prefix frontend run dev
```

## Choose a web deployment

Existing installations of `compose.aws.yaml` can keep the single web container. It bundles all three builds. To deploy each portal independently on one Docker host, use the overlay below for **every** Compose operation on that installation. Start with a configured, backed-up host following the [deployment guide](deployment.md). Keep the existing project name and directory so Compose finds the same data volumes.

```sh
dc() {
  docker compose --env-file deploy/aws.env -f compose.aws.yaml -f infrastructure/docker/portals.yaml "$@"
}
dc config --quiet
dc build api staff-portal admin-portal guest-portal web
dc up -d --wait db redis
dc run --rm -T ops python database/migrate.py
dc run --rm -T ops python database/set_app_password.py
dc up -d --wait api worker backup staff-portal admin-portal guest-portal web
dc ps
```

The gateway handles HTTPS, uploads, QR, health checks, API calls and event streams. Only the gateway publishes web ports. Requests for `/staff`, `/staff/*` and `/assets/staff/*` go to staff-portal. Requests for `/admin`, `/admin/*` and `/assets/admin/*` go to admin-portal. Other browser routes go to guest-portal. Each portal listens internally on port 8080. The public hostname remains the same. To update only the staff portal, run `dc build staff-portal` followed by `dc up -d --no-deps --wait staff-portal`. Use `admin-portal` for an administration change or `guest-portal` for a guest change.

## Release from GitHub

The workflow is opt-in. Use it only for the single-host split deployment above. Local development uses compose.yaml. Give staging and production separate hosts, DNS names, GitHub environments, secrets, databases, volumes and backups. Configure each environment to allow protected main only and require reviewer approval for production. Keep provider test keys in staging.

1. On each host provision a dedicated deploy account with a clean checkout of main in ~/DineBridge, read-only Git access to origin, and permission to run Docker. Docker access is privileged. Keep deploy/aws.env private on that host. Verify HTTPS, /readyz, sign-in, QR ordering, uploaded photos, a bill and backup restore before recording the initial deployed commit with `git update-ref refs/dinebridge/deployed HEAD`.
2. Configure environment secrets `DEPLOY_HOST` (user@hostname), `DEPLOY_SSH_KEY` (dedicated key) and `DEPLOY_KNOWN_HOSTS` (verified host key line). The GitHub runner needs SSH connectivity. Keep firewall restrictions in place. Leave releases disabled if a trusted network path is unavailable.
3. After main CI passes, choose Actions → Release selected services → Run workflow → main → staging. Review SQL and confirm a restorable off-host backup before enabling the migration checkbox. The job compares the tested commit with the last successful release, builds affected services, and requires approval for migration changes. It runs a restore-checked backup before SQL. API changes also restart the worker and an already running payment job service. Changes confined to outbox.py or payments.py only restart the corresponding worker if enabled.
4. Check external /readyz, all three portal URLs, service logs, billing and live updates. Repeat for production after staging passes on the same revision. Infrastructure changes to databases, backups, secrets or external networking require separate operator review.
5. On failure inspect logs privately. The release marker advances only on success. A partial rollout may require recovery. For an application rollback revert the change on main, pass CI, then rebuild the affected services explicitly if the failed attempt already replaced them. Preserve volumes and keys. Review schema compatibility before rolling back application code. Restore to an isolated database when recovery requires an older schema.

## Oracle demo bundles

For a fresh multi-host demo, follow the saved HTML guide for machine addresses and access. **Replace its embedded bundle-generation block** with the command below when using this revision. Substitute a DNS name you own and choose 2, 3 or 4 machines.

```sh
python3 infrastructure/oracle-cloud/bundle.py --machines 4 --domain demo.example.com
```

The placeholder domain is rejected. The generator reads committed HEAD and creates a private ~/DineBridge-OCI directory. It refuses to overwrite an existing deployment. Keep those credentials outside Git. This layout uses the combined web image on app, PostgreSQL on data, optional Redis on cache and optional worker on jobs. Continue with the transfer section of the guide. The single-host release workflow does not manage these separate machines.
