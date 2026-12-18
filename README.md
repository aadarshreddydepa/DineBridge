# DineBridge

The repository contains the PostgreSQL schema, Django REST API, mobile-first React customer menu, and separate staff operations and administration portals.

See [the monorepo guide](docs/architecture.md) for the application boundaries, independent builds, Docker routing and release instructions.

To run the three portals as separate local services, follow [the Docker setup](docs/architecture.md#run-the-separate-portals-locally). For the user journeys, screen states and a prompt for Figma, see [the design brief](docs/figma-design-brief.md).

## Guest, operations and administration portals

Run the API, then start Vite in another terminal:

```sh
cd frontend
npm ci
npm run dev
```

Open [http://127.0.0.1:5173/demo?intro=1](http://127.0.0.1:5173/demo?intro=1) for a design preview, including the QR arrival animation. This preview uses sample food and disables checkout. A real table QR opens `/q/{token}`, creates a browser access cookie, and redirects to `/menu?outlet={id}`. The real page loads all restaurant identity and menu content from the API. Vite proxies `/api` and `/q` to the local API on port 8000. Use `127.0.0.1` consistently for both services.

The customer UI includes responsive menu browsing, search, dietary and category filters, item options, persistent basket, idempotent checkout, live order status with an estimated ready time, and service requests. Guests call a waiter with one tap from the header as soon as they have scanned, see the first name of the waiter who answered, and see every order of their table, from any phone or entered by the team, under "Our table". Anyone who scans a table's QR code during a visit sees that table's orders and notes; see "Security notes" in [docs/deployment.md](docs/deployment.md). Its arrival animation runs once per browser session per outlet and respects reduced-motion settings.

## Staff portal

Open [http://127.0.0.1:5173/staff](http://127.0.0.1:5173/staff) after starting Vite. Staff sign in, select an assigned outlet and see the views of the roles they hold there: a kitchen display with one ticket per order (`/staff/kitchen`), a phone-first waiter view with duty, table sections, calls, deliveries and tables waiting to be confirmed (`/staff/waiter`), a floor view for owners and managers with every table, what needs attention and who is on duty (`/staff/floor`), and the billing tables with checkout and external POS billing for cashiers (`/staff/tables`). Waiters and managers can open, accept, reject and release tables and enter an order for a table from its sheet; managers can also move a party to a free table. Owners and managers can create and print table QRs here. Staff without an active assignment see a no-access screen. An event stream keeps operations current, with polling every 10 seconds when disconnected. The kitchen display sounds an alert for new orders.

Owners and managers can select **Administration** in the sidebar or **Admin** on a phone to open [Administration](http://127.0.0.1:5173/admin) with the same login and outlet. Use **Reports** for analytics when enabled, **Menu** for dishes and pricing, **Team** for roles and invitations, and **Settings** for ordering, branding and billing. Choose **Operations** or **Ops** to return to service. Password setup links still use `/staff/setup?token=…`. Staff can change their password and sign out of all devices from Team or their personal Account.

For a local demonstration on an **empty** database, run:

```sh
docker compose run --rm -T ops python manage.py seed_local_demo > .local-demo-credentials.json
```

The command works only with `DJANGO_DEBUG=1` and returns a generated local owner password and three table QR URLs in the ignored credentials file. Set `ASSET_BASE_URL=https://images.unsplash.com` in local `.env` to display the seed's sample menu photos. The command refuses to run again after the demo tenant exists. The demo outlet, like every outlet created since migration 015, starts with the visit gate "Confirm the first order": a table's first order waits until someone accepts the table on the Waiter or Floor screen. Change it under Settings → "Starting a table". For a real tenant, use `bootstrap_tenant` below and enter real menu content in the portal. Owner/manager staff can add categories, dishes, and up to 10 photos per dish (JPEG, PNG, WebP, or HEIC; 12 MB per file). The optional **Polish with AI** button requires `GROQ_API_KEY` in `.env` or `deploy/aws.env`; the key stays on the API server.

Browser tests of all three apps live in `tests/e2e` (Playwright, Chromium): the guest's call and table view, the kitchen, waiter and floor screens, staff order entry, the role-to-view rules, and the escalation timers. The standard suite runs in CI against a disposable stack with reports and games enabled. Local runs require `DJANGO_DEBUG=1`. With the stack up and Vite running: `cd tests/e2e && npm ci && npx playwright install chromium && npm test`, then `npm run test:slow` for the timers. Each spec file seeds a throwaway restaurant with `seed_e2e_tenant` through the `ops` service; that command, like `seed_local_demo`, refuses to run unless `DJANGO_DEBUG=1` and must never be pointed at a production database. Details are in `tests/e2e/README.md`.

## Local database

Requires Docker Desktop or another Docker engine with Compose.

1. Copy the example environment file and replace `POSTGRES_PASSWORD`, `APP_DB_PASSWORD` and `WORKER_DB_PASSWORD` (16 or more characters each) and `DJANGO_SECRET_KEY` with long random values:

   ```sh
   cp .env.example .env
   ```

2. Start PostgreSQL and Redis, apply migrations, enable the two restricted database roles, and start the API and the outbox worker:

   ```sh
   docker compose up -d db redis
   docker compose build
   docker compose run --rm ops python database/migrate.py
   docker compose run --rm ops python database/set_app_password.py
   docker compose up -d
   docker compose ps
   ```

   The API connects as `dinebridge_app` and the outbox worker as `dinebridge_worker`; neither can bypass row-level security. The migrations create both roles without a login, and `database/set_app_password.py` gives them the passwords in `APP_DB_PASSWORD` and `WORKER_DB_PASSWORD`. Until that script has run, neither can connect to the database. Migrations and `manage.py` commands run in the one-off `ops` service, the only application container that has the owner's password (`POSTGRES_USER`/`POSTGRES_PASSWORD`); `docker compose exec api python manage.py …` does not work. `worker` publishes order and kitchen events to Redis so open screens update within about a second; without it they still update, by reading the database about every 15 seconds.

3. Open a SQL shell:

   ```sh
   docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
   ```

4. Apply any pending schema migrations from the host or the `ops` container:

   ```sh
   uv run python database/migrate.py
   # or: docker compose run --rm ops python database/migrate.py
   ```

The migration runner records applied versions in `schema_migration` and skips them on later runs. The schema includes migrations 001 through 020; 006–012 add staff sessions, tenant-level audit rows, the restricted database role, row-level security and the staff-account policies, 013 adds the outbox worker's role and delivery trigger, 014 adds the kitchen pace settings, and 015–020 add the service flow (the visit gate and the `PENDING` and `VOID` visit states, duty and table sections, call assignment, delivery tasks, undo on the progress ledger, and the cascades that let a visit change table). Migrations 019 and 020 set a 5-second `lock_timeout`; if one stops with a lock timeout on a busy database, run the command again. New table QRs can be viewed and printed again. Tables created before migration 005 need one QR regeneration because their original token was stored only as a hash. QR tokens are signed with `QR_SIGNING_KEY`, which defaults to `DJANGO_SECRET_KEY`; changing the key in use invalidates printed QR codes, so set `QR_SIGNING_KEY` to the current `DJANGO_SECRET_KEY` value before ever rotating the Django secret. To rerun the rollback-only database integrity checks:

```sh
docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < database/tests/001_integrity.sql
```

The schema and its key constraints are described in [docs/schema.md](docs/schema.md).

The API health check is [http://127.0.0.1:8000/healthz](http://127.0.0.1:8000/healthz). [http://127.0.0.1:8000/readyz](http://127.0.0.1:8000/readyz) also reports Redis and outbox delivery lag. API routes, cookies, roles, and the next work items are in [docs/api.md](docs/api.md). Run the test suite from the host while the `db` container is running. It drops and rebuilds a separate `dinebridge_test` database from `database/migrations/` on every run and connects as the restricted `dinebridge_app` role:

```sh
uv sync
uv run pytest -q
```

The suite refuses to run unless the owner connection points at a local database server (`ALLOW_REMOTE_TEST_DB=1` overrides this). It sets the passwords of the server-wide `dinebridge_app` and `dinebridge_worker` roles to `APP_DB_PASSWORD` and `WORKER_DB_PASSWORD`, so keep both values in `.env`. Rate-limit counters use an in-process cache unless `TEST_REDIS_URL` is set, so the tests never touch the Redis in `REDIS_URL`; CI sets `TEST_REDIS_URL`. One test that needs a real Redis is skipped unless `TEST_REDIS_URL` is set, for example `TEST_REDIS_URL=redis://127.0.0.1:6379/15 uv run pytest -q` with the port in `REDIS_PORT`; point it only at the Compose Redis and a database number nothing else uses.

Create the first tenant and owner interactively after migrations:

```sh
docker compose run --rm ops python manage.py bootstrap_tenant \
  --tenant-slug example-client --legal-name "Example Client" \
  --brand-slug example-brand --brand-name "Example Kitchen" \
  --outlet-slug main --outlet-name "Main Outlet" \
  --owner-email owner@example.com
```

This command prompts for an owner password of 12 or more characters. It does not seed a restaurant automatically. The new outlet starts with the visit gate "Confirm the first order" (see the staff portal section above).

Add further staff in the portal under Team. If an owner is locked out, run `docker compose run --rm ops python manage.py staff_reset_link --email owner@example.com` and open the printed link, which is valid for one hour.

The database listens only on `127.0.0.1` at `POSTGRES_PORT` (default `5432`). On the current development machine, `.env` uses **55432** because another local PostgreSQL server already uses 5432. Host tools such as `uv run python database/migrate.py` and `uv run pytest` read that port from `.env`; the API container uses hostname `db` and port `5432` instead. Redis is published the same way on `127.0.0.1` at `REDIS_PORT` (default `6379`); change it in `.env` if another Redis already uses that port. The containers always reach Redis at `redis:6379`, so `REDIS_PORT` matters only for host tools.

Named Docker volumes preserve database data, uploaded menu photos (while `MEDIA_STORAGE=local`) and local backups across `docker compose down` and container recreation. `docker compose down --volumes` deletes all of them. The PostgreSQL 18 image stores its data under `/var/lib/postgresql/18/docker`, so the volume is mounted at `/var/lib/postgresql`.

Take a restore-checked backup at any time with `docker compose run --rm --build backup once`; it writes a dump to the `backup_data` volume and proves it restores. To run the outbox worker outside Docker: `REDIS_URL=redis://127.0.0.1:6379/0 uv run python manage.py run_outbox` with the port in `REDIS_PORT` (it also needs `WORKER_DB_PASSWORD` in `.env`); only one worker delivers per database, so it stands by while the Compose `worker` is running.

Configuration, the services and their credentials, backups, the upgrade procedures for each release (the newest is "Upgrading an existing deployment to the phase 3 release") and the known limitations are in [docs/deployment.md](docs/deployment.md).

For an Oracle Free Tier demo on one ARM VM, follow [docs/oracle-demo.md](docs/oracle-demo.md). It starts with 1 OCPU, 4 GB RAM and a 50 GB disk, and supports a temporary hostname until your domain is ready.

For a hands-on single-server AWS trial, follow [docs/aws-trial.md](docs/aws-trial.md). It uses `compose.aws.yaml` to run the database, Redis, API, outbox worker, backups and built frontend behind HTTPS on one EC2 instance. This is separate from the local Compose setup and does not require Vercel or Render.
