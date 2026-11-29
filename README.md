# DineBridge

The repository contains the PostgreSQL schema, Django REST API, mobile-first React customer menu, and a staff portal for restaurant operations.

## Customer frontend

Run the API, then start Vite in another terminal:

```sh
cd frontend
npm ci
npm run dev
```

Open [http://127.0.0.1:5173/demo?intro=1](http://127.0.0.1:5173/demo?intro=1) for a design preview, including the QR arrival animation. This preview uses sample food and disables checkout. A real table QR opens `/q/{token}`, creates a browser access cookie, and redirects to `/menu?outlet={id}`. The real page loads all restaurant identity and menu content from the API. Vite proxies `/api` and `/q` to the local API on port 8000. Use `127.0.0.1` consistently for both services.

The customer UI includes responsive menu browsing, search, dietary and category filters, item options, persistent basket, idempotent checkout, order polling, and service requests. Its arrival animation runs once per browser session per outlet and respects reduced-motion settings.

## Staff portal

Open [http://127.0.0.1:5173/staff](http://127.0.0.1:5173/staff) after starting Vite. Staff can sign in, select an assigned outlet, view active tables and kitchen work, acknowledge orders, progress dishes, resolve service requests, manage checkout and external POS billing, create and print table QRs, edit menu availability and prices, and control outlet branding and ordering. Tenant owners and managers can also add categories and dishes, and manage the team under **Team**: add staff, change roles, deactivate people and issue one-time password links, which open `/staff/setup?token=…`. Every staff member can change their own password and sign out of all devices there. The portal refreshes operational data every 10 seconds.

For a local demonstration on an **empty** database, run:

```sh
docker compose exec -T api python manage.py seed_local_demo > .local-demo-credentials.json
```

The command works only with `DJANGO_DEBUG=1` and returns a generated local owner password and three table QR URLs in the ignored credentials file. Set `ASSET_BASE_URL=https://images.unsplash.com` in local `.env` to display the seed's sample menu photos. The command refuses to run again after the demo tenant exists. For a real tenant, use `bootstrap_tenant` below and enter real menu content in the portal. Owner/manager staff can add categories, dishes, and up to 10 photos per dish (JPEG, PNG, WebP, or HEIC; 12 MB per file). The optional **Polish with AI** button requires `GROQ_API_KEY` in `.env` or `deploy/aws.env`; the key stays on the API server.

## Local database

Requires Docker Desktop or another Docker engine with Compose.

1. Copy the example environment file and replace `POSTGRES_PASSWORD`, `APP_DB_PASSWORD` (16 or more characters) and `DJANGO_SECRET_KEY` with long random values:

   ```sh
   cp .env.example .env
   ```

2. Start PostgreSQL and Redis, apply migrations, enable the API's restricted database role, and start the API:

   ```sh
   docker compose up -d db redis
   docker compose build api
   docker compose run --rm api python db/migrate.py
   docker compose run --rm api python db/set_app_password.py
   docker compose up -d api
   docker compose ps
   ```

   The API connects as `dinebridge_app` (`APP_DB_USER` in `.env`), a role that cannot bypass row-level security. Migration 008 creates that role without a login; `db/set_app_password.py` gives it the password in `APP_DB_PASSWORD`. Until that script has run, the API cannot connect to the database. Migrations and `manage.py` commands other than `runserver` connect as the owner (`POSTGRES_USER`).

3. Open a SQL shell:

   ```sh
   docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
   ```

4. Apply any pending schema migrations from the host or API container:

   ```sh
   uv run python db/migrate.py
   # or: docker compose run --rm api python db/migrate.py
   ```

The migration runner records applied versions in `schema_migration` and skips them on later runs. The schema includes migrations 001 through 011; 006–011 add staff sessions, tenant-level audit rows, the restricted database role, row-level security and the staff-account policies. New table QRs can be viewed and printed again. Tables created before migration 005 need one QR regeneration because their original token was stored only as a hash. QR tokens are signed with `QR_SIGNING_KEY`, which defaults to `DJANGO_SECRET_KEY`; changing the key in use invalidates printed QR codes, so set `QR_SIGNING_KEY` to the current `DJANGO_SECRET_KEY` value before ever rotating the Django secret. To rerun the rollback-only database integrity checks:

```sh
docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/tests/001_integrity.sql
```

The schema and its key constraints are described in [docs/schema.md](docs/schema.md).

The API health check is [http://127.0.0.1:8000/healthz](http://127.0.0.1:8000/healthz). API routes, cookies, roles, and the next work items are in [docs/api.md](docs/api.md). Run the test suite from the host while the `db` container is running. It drops and rebuilds a separate `dinebridge_test` database from `db/migrations/` on every run and connects as the restricted `dinebridge_app` role:

```sh
uv sync
uv run pytest -q
```

The suite refuses to run unless the owner connection points at a local database server (`ALLOW_REMOTE_TEST_DB=1` overrides this). It sets the password of the server-wide `dinebridge_app` role to `APP_DB_PASSWORD`, so keep that value in `.env`. Rate-limit counters use an in-process cache unless `TEST_REDIS_URL` is set, so the tests never touch the Redis in `REDIS_URL`; CI sets `TEST_REDIS_URL`.

Create the first tenant and owner interactively after migrations:

```sh
docker compose exec api python manage.py bootstrap_tenant \
  --tenant-slug example-client --legal-name "Example Client" \
  --brand-slug example-brand --brand-name "Example Kitchen" \
  --outlet-slug main --outlet-name "Main Outlet" \
  --owner-email owner@example.com
```

This command prompts for an owner password of 12 or more characters. It does not seed a restaurant automatically.

Add further staff in the portal under Team. If an owner is locked out, run `docker compose exec api python manage.py staff_reset_link --email owner@example.com` and open the printed link, which is valid for one hour.

The database listens only on `127.0.0.1` at `POSTGRES_PORT` (default `5432`). On the current development machine, `.env` uses **55432** because another local PostgreSQL server already uses 5432. Host tools such as `uv run python db/migrate.py` and `uv run pytest` read that port from `.env`; the API container uses hostname `db` and port `5432` instead. Redis is published the same way on `127.0.0.1` at `REDIS_PORT` (default `6379`); change it in `.env` if another Redis already uses that port. The API container always reaches Redis at `redis:6379`, so `REDIS_PORT` matters only for host tools.

Named Docker volumes preserve database data and uploaded menu photos across `docker compose down` and container recreation. `docker compose down --volumes` deletes both. The PostgreSQL 18 image stores its data under `/var/lib/postgresql/18/docker`, so the volume is mounted at `/var/lib/postgresql`.

Configuration and deployment choices are in [docs/deployment.md](docs/deployment.md).

For a hands-on single-server AWS trial, follow [docs/aws-trial.md](docs/aws-trial.md). It uses `compose.aws.yaml` to run the database, API and built frontend behind HTTPS on one EC2 instance. This is separate from the local Compose setup and does not require Vercel or Render.
