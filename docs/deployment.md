# Deployment plan

Assumption: “Resin” means **Render**. This document describes a development or demonstration deployment. A live restaurant ordering service needs persistent database backups, a responsive API during service hours, and reliable event delivery.

## What runs where

| Component | Local development | Free demonstration | Live restaurant use |
| --- | --- | --- | --- |
| PostgreSQL | Compose `db` service | External PostgreSQL provider such as Neon Free | Managed PostgreSQL with backups and tested restores |
| Django API | Compose `api` service | Render Free web service using this repository's Dockerfile | Always-on service, monitoring, deployment rollback |
| React customer menu and staff portal | Vite on `127.0.0.1:5173` | Vercel Hobby for personal/noncommercial demonstration | A plan that permits commercial use, or another suitable static host |
| Menu/brand images | Local development storage | External object storage | Durable object storage and CDN |
| Event worker | Future local process/container | No durable free Render worker assumed | Dedicated worker or equivalent reliable process |

The local Compose database is **not** the production database. Render builds the Django application image from `Dockerfile`; its managed database or an external provider supplies `DATABASE_URL`. Vercel builds the React app in `frontend/`. Its small same-origin function forwards `/api/v1/*` and `/q/*` to Render using server-side `API_ORIGIN`. Database credentials and Django secrets stay on Render, never in Vercel frontend variables.

## Deployment sequence

1. Create a PostgreSQL database in a managed provider. Set its region as close to Render as practical. Save its SSL-required connection URL as Render's `DATABASE_URL`.
2. Apply the SQL migrations from a trusted machine as the database owner using `OWNER_DATABASE_URL='...' uv run python db/migrate.py`, then enable the API's restricted role with `OWNER_DATABASE_URL='...' APP_DB_PASSWORD='...' uv run python db/set_app_password.py` (16 or more characters). Migration 008 creates the `dinebridge_app` role, so the owner must be allowed to create roles. Render Free does not provide a pre-deploy command or shell; use a paid pre-deploy step later. Do not put database URLs in version control.
3. Deploy this repository's Dockerfile as a Render web service. Set `DATABASE_URL` to a connection URL for the restricted role (user `dinebridge_app`, password `APP_DB_PASSWORD`), not the owner: with `DJANGO_DEBUG=0`, `/healthz` returns 503 `{"status":"unsafe_database_role"}` while the API is connected as a role that can bypass row-level security. Set `OWNER_DATABASE_URL` as well only if `manage.py` commands will run in that environment. Also configure `REDIS_URL` and `TRUSTED_PROXY_COUNT` (the API refuses to start without both when `DJANGO_DEBUG=0`; see the rate-limit limitation below), `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=0`, `DJANGO_ALLOWED_HOSTS` for the Render hostname, `CSRF_TRUSTED_ORIGINS` for the Vercel frontend origin, `FRONTEND_URL` and `QR_PUBLIC_BASE_URL` both set to the Vercel frontend origin, and `ASSET_BASE_URL`. The image binds to Render's `PORT` on `0.0.0.0`.
4. Deploy the `frontend/` directory to Vercel with Vite build command `npm run build` and output directory `dist`. Set server-side `API_ORIGIN` to the Render API origin, such as `https://example.onrender.com`. Leave `VITE_API_BASE_URL` unset. The frontend calls its own `/api/v1/*`, and table QR links point to its own `/q/*`; `frontend/api/proxy.ts` forwards them to Render so access and CSRF cookies belong to the Vercel site. Keep `COOKIE_SAMESITE=Lax` and HTTPS in production. `frontend/vercel.json` also sets security headers (HSTS, a content security policy, frame and referrer rules) for this host; they have not yet been exercised in a browser.
5. Store logos and menu photos in durable object storage. Do not rely on Render's local filesystem.
6. Before a real restaurant pilot, add backups, restore tests, monitoring, and a durable event worker. Exercise the full scan-to-order-to-billing flow during a Render cold start and database interruption.

## Known limitation: rate limits on the Vercel + Render path

`frontend/api/proxy.ts` forwards only the `accept`, `content-type`, `cookie`, `x-csrftoken`, `idempotency-key` and `origin` request headers. It does not forward the client's address, so on this path the API never sees who is calling, only the proxy: all clients share one rate-limit bucket for each limit that is counted per client address, instead of each client having its own. The per-address staff login protections therefore do not work here, and a single client can exhaust the shared login limit for everyone. Treat the Vercel + Render path as suitable for demonstration only until the proxy forwards the client address together with a shared secret that the API verifies. The single-server path behind Caddy (`compose.aws.yaml`, `TRUSTED_PROXY_COUNT=1`) is not affected.

## Free-tier limits affecting this product

- Render's Free web service spins down after 15 minutes without inbound traffic and can take about a minute to wake. Its local filesystem is ephemeral. This is unsuitable for a kitchen screen that must receive timely orders.
- Render Free PostgreSQL expires after 30 days and has no backups. Use it only for a disposable demonstration, not restaurant order history.
- Vercel Hobby is limited to personal, noncommercial use. A deployed client restaurant portal requires a plan or host whose terms permit commercial use.
- Vercel does not provide its former first-party Postgres product; its Postgres integrations use external providers. The Django API, not the Vercel frontend, should connect to the database.
- A free API instance and free database may both sleep or restart. The production design needs authoritative order snapshots and a durable outbox; SSE is only a delivery channel.

Useful provider references: [Render Free limitations](https://render.com/docs/free), [Render Docker deployment](https://render.com/docs/docker), [Vercel Hobby terms](https://vercel.com/docs/plans/hobby), [Vercel Postgres](https://vercel.com/docs/postgres), [PostgreSQL 18 container data path](https://hub.docker.com/_/postgres).

## Settings added by the phase 1 security release

| Setting | Purpose |
| --- | --- |
| `REDIS_URL` | Rate-limit counters. Required when `DJANGO_DEBUG=0`; the API refuses to start without it. Both Compose files set it to the bundled `redis` service. |
| `TRUSTED_PROXY_COUNT` | Number of reverse proxies in front of the API (1 behind Caddy, 0 if the API is reached directly). Must be set explicitly when `DJANGO_DEBUG=0`; the API refuses to start without it. `compose.aws.yaml` sets it to 1. |
| `APP_DB_USER`, `APP_DB_PASSWORD` | The restricted role the API connects as (`dinebridge_app`) and its password (16 or more characters). When `DATABASE_URL` is used instead, point it at that role and put the owner in `OWNER_DATABASE_URL`. |
| `ALLOW_OWNER_DB_ROLE` | Leave unset. `1` makes `/healthz` accept an API that is connected as the owner; it exists only for step 2 of the upgrade below. |
| `QR_SIGNING_KEY` | Signs table QR tokens; defaults to `DJANGO_SECRET_KEY`. Set it to the current `DJANGO_SECRET_KEY` value before ever rotating the Django secret, or printed QR codes stop working. |

`db/migrate.py`, `db/set_app_password.py` and `manage.py` commands other than `runserver` connect as the owner: `OWNER_DATABASE_URL` if set, else `DATABASE_URL`, else `POSTGRES_USER`/`POSTGRES_PASSWORD`. If `DATABASE_URL` holds the restricted role, `OWNER_DATABASE_URL` must therefore be set wherever these tools run.

## New single-server (AWS) deployment

`deploy/init-aws-env.sh` writes `APP_DB_USER=` empty, and with `DJANGO_DEBUG=0` the API does not report healthy while it is connected as the owner. A new deployment must therefore, in this order: apply all migrations, run `db/set_app_password.py`, then set `APP_DB_USER=dinebridge_app` in `deploy/aws.env` before starting the API. The exact commands are in [aws-trial.md](aws-trial.md), section 4. `frontend/Caddyfile.aws` sets the same security headers as `frontend/vercel.json`; they have not yet been exercised in a browser either.

## Upgrading an existing deployment to the phase 1 security release

All staff must sign in again after step 2 (the session cookie format changed).

1. Back up the database.
2. Update the checkout on the server and rebuild the images first (commands below); otherwise the migrations run from the old image, which does not contain them. Add the new settings to the API's environment: `REDIS_URL` and `TRUSTED_PROXY_COUNT` (both Compose files already supply them), a new `APP_DB_PASSWORD` of 16 or more characters, `APP_DB_USER` empty, and **temporarily** `ALLOW_OWNER_DB_ROLE=1`. Apply the migrations (`python db/migrate.py`) and deploy the new code. The runner applies every pending migration, 006 through 012, in one go; that is safe at this point because the API still connects as the owner, which row-level security does not restrict. Without `ALLOW_OWNER_DB_ROLE=1`, `/healthz` would return 503 here and the `web` container in `compose.aws.yaml`, which waits for a healthy API, would not start. Verify sign-in, an order, and kitchen progress.
3. Run `python db/set_app_password.py` with `APP_DB_PASSWORD` set. This lets `dinebridge_app` log in.
4. Set `APP_DB_USER=dinebridge_app` (or point `DATABASE_URL` at that role and `OWNER_DATABASE_URL` at the owner), **delete the `ALLOW_OWNER_DB_ROLE` line**, and recreate the API container so it picks up both changes. Check that `/healthz` returns `{"status":"ok"}`, then verify sign-in, an order, and kitchen progress again. Row-level security is now enforced.
5. If anything misbehaves: clear `APP_DB_USER`, set `ALLOW_OWNER_DB_ROLE=1` again, and recreate the API container; it is back on the owner role at once. `db/rollback/009_disable_rls.sql` turns row-level security off entirely if needed; it is not in the API image, so run it from the checkout (command below). When the problem is fixed, repeat step 4 so the flag is removed again.

With `compose.aws.yaml`, step 2 begins on the server with (for a private repository, prefix `git pull` with the same `GIT_SSH_COMMAND` used for cloning):

```sh
cd ~/dinebridge
git pull --ff-only origin main
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build api web
```

Then edit `deploy/aws.env`. Steps 2 and 3 run as `sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm api python db/migrate.py` and `... run --rm api python db/set_app_password.py`, and "deploy the new code" or "recreate the API container" is `sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d api web`.

The rollback file in step 5 is piped from the checkout into `psql` in the `db` container (database and owner are both `dinebridge` in `compose.aws.yaml`):

```sh
cd ~/dinebridge
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db \
  psql -v ON_ERROR_STOP=1 -U dinebridge -d dinebridge < db/rollback/009_disable_rls.sql
```
