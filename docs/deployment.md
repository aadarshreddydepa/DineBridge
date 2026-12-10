# Deployment plan

Assumption: “Resin” means **Render**. This document describes a development or demonstration deployment. A live restaurant ordering service needs persistent database backups, a responsive API during service hours, and reliable event delivery.

## What runs where

| Component | Local development | Free demonstration | Live restaurant use |
| --- | --- | --- | --- |
| PostgreSQL | Compose `db` service | External PostgreSQL provider such as Neon Free | Managed PostgreSQL with backups and tested restores |
| Django API | Compose `api` service | Render Free web service using this repository's Dockerfile | Always-on service, monitoring, deployment rollback |
| React customer menu and staff portal | Vite on `127.0.0.1:5173` | Vercel Hobby for personal/noncommercial demonstration | A plan that permits commercial use, or another suitable static host |
| Menu/brand images | Compose media volume (`MEDIA_STORAGE=local`) | S3-compatible bucket (`MEDIA_STORAGE=s3`) | S3-compatible bucket with public read for `uploaded/*`, or a CDN in front |
| Event worker | Compose `worker` service | None, and no event streams: build the frontend with `VITE_EVENT_STREAMS=0` so it polls | Compose `worker` service, or a background worker running `python manage.py run_outbox` with `WORKER_DATABASE_URL` and `REDIS_URL` |
| Backups | `docker compose run --rm --build backup once` | Provider's | Compose `backup` service with `BACKUP_S3_URI`, or the managed provider's backups and point-in-time recovery |

The local Compose database is **not** the production database. Render builds the Django application image from `Dockerfile`; its managed database or an external provider supplies `DATABASE_URL`. Vercel builds the React app in `frontend/`. Its small same-origin function forwards `/api/v1/*` and `/q/*` to Render using server-side `API_ORIGIN`. Database credentials and Django secrets stay on Render, never in Vercel frontend variables.

## Deployment sequence

1. Create a PostgreSQL database in a managed provider. Set its region as close to Render as practical. Save its SSL-required connection URL as Render's `DATABASE_URL`.
2. Apply the SQL migrations from a trusted machine as the database owner using `OWNER_DATABASE_URL='...' uv run python db/migrate.py`, then enable the API's restricted role with `OWNER_DATABASE_URL='...' APP_DB_PASSWORD='...' uv run python db/set_app_password.py` (16 or more characters; add `WORKER_DB_PASSWORD='...'` to the same command if an outbox worker will run). Migrations 008 and 013 create the `dinebridge_app` and `dinebridge_worker` roles, so the owner must be allowed to create roles. Render Free does not provide a pre-deploy command or shell; use a paid pre-deploy step later. Do not put database URLs in version control.
3. Deploy this repository's Dockerfile as a Render web service. Set `DATABASE_URL` to a connection URL for the restricted role (user `dinebridge_app`, password `APP_DB_PASSWORD`), not the owner: with `DJANGO_DEBUG=0`, `/healthz` returns 503 `{"status":"unsafe_database_role"}` while the API is connected as a role that can bypass row-level security. Set `OWNER_DATABASE_URL` as well only if `manage.py` commands will run in that environment. Also configure `REDIS_URL` and `TRUSTED_PROXY_COUNT` (the API refuses to start without both when `DJANGO_DEBUG=0`; see the rate-limit limitation below), `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=0`, `DJANGO_ALLOWED_HOSTS` for the Render hostname, `CSRF_TRUSTED_ORIGINS` for the Vercel frontend origin, `FRONTEND_URL` and `QR_PUBLIC_BASE_URL` both set to the Vercel frontend origin, and `ASSET_BASE_URL`. The image binds to Render's `PORT` on `0.0.0.0`.
4. Deploy the `frontend/` directory to Vercel with Vite build command `npm run build` and output directory `dist`. Set server-side `API_ORIGIN` to the Render API origin, such as `https://example.onrender.com`. Leave `VITE_API_BASE_URL` unset. The frontend calls its own `/api/v1/*`, and table QR links point to its own `/q/*`; `frontend/api/proxy.ts` forwards them to Render so access and CSRF cookies belong to the Vercel site. Keep `COOKIE_SAMESITE=Lax` and HTTPS in production. `frontend/vercel.json` also sets security headers (HSTS, a content security policy, frame and referrer rules) for this host; they have not yet been exercised in a browser.
5. Store menu photos in a bucket: set `MEDIA_STORAGE=s3`, `S3_BUCKET`, `MEDIA_PUBLIC_BASE_URL` and credentials on Render. Do not rely on Render's local filesystem.
6. On Vercel, set the build variable `VITE_EVENT_STREAMS=0`. Real-time streams are not supported on this path: `frontend/api/proxy.ts` does not forward `Last-Event-ID` and a serverless function is not meant to hold a response open for minutes, so the screens stay on polling (10 seconds staff, 15 seconds guests).
7. `/healthz` and `/readyz` are not forwarded by the Vercel function; point monitors at the Render origin. Without an outbox worker nothing ever marks outbox entries as delivered, so `/readyz` answers 503 from one minute after the first event: on this path monitor `/healthz`, or run the worker (a Render background worker with `WORKER_DATABASE_URL`, `REDIS_URL`, `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=0` and `TRUSTED_PROXY_COUNT`).
8. Managed PostgreSQL deployments rely on the provider's backups; perform one restore from them before a pilot. Exercise the full scan-to-order-to-billing flow during a Render cold start and database interruption.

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
| `APP_DB_USER`, `APP_DB_PASSWORD` | The restricted role the API connects as (`dinebridge_app`) and its password (16 or more characters). Since the phase 2 release both Compose files set `APP_DB_USER` to `dinebridge_app` themselves and read only `APP_DB_PASSWORD` from the environment file. When `DATABASE_URL` is used instead, point it at that role and put the owner in `OWNER_DATABASE_URL`. |
| `ALLOW_OWNER_DB_ROLE` | Leave unset. `1` makes `/healthz` accept an API that is connected as the owner; it exists only for step 2 of the phase 1 upgrade below. Since the phase 2 release the Compose files do not pass it to the API, which has no owner credentials to use. |
| `QR_SIGNING_KEY` | Signs table QR tokens; defaults to `DJANGO_SECRET_KEY`. Set it to the current `DJANGO_SECRET_KEY` value before ever rotating the Django secret, or printed QR codes stop working. |

`db/migrate.py`, `db/set_app_password.py` and `manage.py` commands other than `runserver` and `run_outbox` connect as the owner: `OWNER_DATABASE_URL` if set, else `DATABASE_URL`, else `POSTGRES_USER`/`POSTGRES_PASSWORD`. If `DATABASE_URL` holds the restricted role, `OWNER_DATABASE_URL` must therefore be set wherever these tools run.

## New single-server (AWS) deployment

The exact commands are in [aws-trial.md](aws-trial.md), section 4. The order is: build, start `db` and `redis`, apply all migrations and run `db/set_app_password.py` through the one-off `ops` service, then start everything. `deploy/init-aws-env.sh` generates the owner password, `APP_DB_PASSWORD` and `WORKER_DB_PASSWORD`; the migrations create `dinebridge_app` and `dinebridge_worker` without a login, and until `db/set_app_password.py` has run, the API and the worker cannot connect. `frontend/Caddyfile.aws` sets the same security headers as `frontend/vercel.json`; they have not yet been exercised in a browser either.

## Upgrading an existing deployment to the phase 1 security release

All staff must sign in again after step 2 (the session cookie format changed).

These steps apply to the phase 1 release itself (the `phase1-hardening` branch), not to the newest code. From the phase 2 release on, the Compose files give the API no owner credentials and run migrations through the `ops` service, so the temporary owner mode in step 2, the fallback in step 5 and the `run --rm api python …` commands below do not exist there. A deployment that predates phase 1 must check out the phase 1 release (`git fetch origin && git checkout origin/phase1-hardening` instead of the `git pull` below), finish this upgrade, and only then follow "Upgrading an existing deployment to the phase 2 release".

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

## Settings added by the phase 2 release

| Setting | Purpose |
| --- | --- |
| `WORKER_DB_PASSWORD` | Password of `dinebridge_worker`, the outbox worker's role (16 or more characters). `db/set_app_password.py` applies it when it is set. `WORKER_DB_USER` defaults to `dinebridge_worker`; `WORKER_DATABASE_URL` replaces both where a URL is used. |
| `MEDIA_STORAGE`, `S3_BUCKET`, `S3_REGION`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `MEDIA_PUBLIC_BASE_URL` | Photo storage: `local` (default, `MEDIA_ROOT`) or `s3`. With `s3`, `S3_BUCKET` and `MEDIA_PUBLIC_BASE_URL` are required and the API refuses to start without them; empty keys use the machine's own AWS credentials (for example an instance role). Photos are read by browsers from `MEDIA_PUBLIC_BASE_URL/uploaded/…`, never through the API, and the API sends no ACL with an upload: public read must come from a bucket policy for the `uploaded/` prefix or from a CDN. The credentials need `s3:PutObject`, `s3:GetObject` and `s3:DeleteObject` on the objects, and `s3:ListBucket` on the bucket (without it S3 answers 403 instead of 404 for a missing object, which `copy_media_to_bucket` reports as an error). |
| `LOG_FORMAT`, `LOG_LEVEL` | `json` or `text`; the default is `text` when `DJANGO_DEBUG=1` and `json` otherwise (`compose.aws.yaml` fixes it to `json`). The level defaults to `INFO`. |
| `SENTRY_DSN`, `SENTRY_ENVIRONMENT` | Optional error reporting, off when the DSN is empty. No request bodies, cookies or local variables are sent. The environment name defaults to `production` (`local` in `compose.yaml`). |
| `OUTBOX_LAG_WARN_SECONDS`, `OUTBOX_LAG_FAIL_SECONDS` | `/readyz` thresholds for the age of the oldest undelivered event, default 10 and 60. |
| `BACKUP_INTERVAL_SECONDS`, `BACKUP_KEEP_DAYS`, `BACKUP_S3_URI`, `BACKUP_S3_ENDPOINT_URL`, `BACKUP_S3_ACCESS_KEY_ID`, `BACKUP_S3_SECRET_ACCESS_KEY`, `BACKUP_S3_REGION` | Backup service: interval (default 86400, one day), local retention (default 14 days), and the optional bucket the dumps are copied to (`s3://bucket/prefix`). Retention in the bucket is a lifecycle rule on the bucket. |
| `VITE_EVENT_STREAMS` | Frontend build setting. `0` keeps a build on polling. |

## Services and who holds which credential

Both Compose files follow the same split. `api`, `worker` and `ops` run the same image (`dinebridge-app` locally, `dinebridge-aws-app` on the server), so `docker compose build` also refreshes what a later `run --rm ops …` uses.

| Service | Runs | Credentials in its environment |
| --- | --- | --- |
| `db` | Always | The owner password (`POSTGRES_PASSWORD`). |
| `api` | Always | Database: `dinebridge_app` only (`APP_DB_PASSWORD`). `POSTGRES_PASSWORD` is not in its environment. Also `DJANGO_SECRET_KEY`, `QR_SIGNING_KEY`, the `S3_*` keys, `GROQ_API_KEY`, `SENTRY_DSN`. |
| `worker` | Always | Database: `dinebridge_worker` only (`WORKER_DB_PASSWORD`). A placeholder Django secret, and `SENTRY_DSN`. |
| `ops` | Only as `docker compose run --rm ops …` | Database owner (`POSTGRES_PASSWORD`), plus `APP_DB_PASSWORD` and `WORKER_DB_PASSWORD` so that `db/set_app_password.py` can apply them, `DJANGO_SECRET_KEY`, `QR_SIGNING_KEY`, the `S3_*` keys and the media volume. Use it for `python db/migrate.py`, `python db/set_app_password.py` and every `python manage.py` command (`bootstrap_tenant`, `staff_reset_link`, `seed_local_demo`, `copy_media_to_bucket`). `docker compose exec api python manage.py …` no longer works: the API container cannot connect as the owner. |
| `backup` | Always on the server; only as `docker compose run --rm backup …` locally | Database owner (`pg_dump` must read every tenant's rows, and the restore check creates and drops a scratch database), and the `BACKUP_S3_*` keys. |
| `web` (server only) | Always | None. |

The worker's container health check reads the age of `/tmp/outbox.alive`, which the worker touches at least every 5 seconds. The API's health check is `/healthz`; do not change it to `/readyz`, or a stalled worker would restart the API.

## Backups and restore

The `backup` service runs `pg_dump --format=custom` when it starts and then once every `BACKUP_INTERVAL_SECONDS` into the `backup_data` volume. After each dump it restores the file into a scratch database (`dinebridge_restore_check`) on the same server, compares it with the live database (same number of applied migrations, tenants present, no more orders than live), drops the scratch database, copies the dump to `BACKUP_S3_URI` if set, and deletes local dumps older than `BACKUP_KEEP_DAYS` (also after a failed run). A dump that fails the check is renamed `….dump.failed`, so the newest `.dump` file is always one that restored; `.failed` files are deleted on the same schedule. The check needs free disk space for a second copy of the database. `LAST_SUCCESS` and `LAST_VERIFIED` in the volume hold the time of the last good run; `… logs backup` shows `verify-restore: ok …` or `FAILED` lines.

```sh
# one backup now (do not start it while the daily run is in progress: both use the same scratch database)
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm backup once
# re-check the newest dump, list the volume, copy a dump out of it
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm backup verify
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm --entrypoint ls backup -l /backups
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm -T --entrypoint cat backup \
  /backups/dinebridge-YYYYMMDDTHHMMSSZ.dump > dinebridge-YYYYMMDDTHHMMSSZ.dump
```

Locally the same commands are `docker compose run --rm --build backup once` and so on; the service is in a profile there, so `docker compose up` does not start it.

To restore onto a new server (a new `deploy/aws.env` from `deploy/init-aws-env.sh`, images built): start `db`, create the two roles the dump refers to, restore, then give the roles their passwords.

```sh
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d db
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db \
  psql -v ON_ERROR_STOP=1 -U dinebridge -d dinebridge \
  -c "CREATE ROLE dinebridge_app NOLOGIN" -c "CREATE ROLE dinebridge_worker NOLOGIN"
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db \
  pg_restore --no-owner --exit-on-error -U dinebridge -d dinebridge < dinebridge-YYYYMMDDTHHMMSSZ.dump
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/set_app_password.py
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d
```

The database must be empty before `pg_restore` (do not run `db/migrate.py` first). Printed QR codes keep working only if the new server uses the old `DJANGO_SECRET_KEY` (or `QR_SIGNING_KEY`) and hostname, so keep a private copy of `deploy/aws.env` with the backups. Photos are not in the dump: with `MEDIA_STORAGE=s3` they are in the bucket, which should have versioning enabled. With `MEDIA_STORAGE=local` they exist only in the `media_data` volume and are not backed up by this service.

## Upgrading an existing deployment to the phase 2 release

**Requirement: the phase 1 upgrade is finished.** The API must already be running as `dinebridge_app`. The phase 2 Compose files give the API no owner credentials, so there is no owner mode to start in and none to fall back to. Check before you begin:

```sh
cd ~/dinebridge
grep -E '^(APP_DB_USER|ALLOW_OWNER_DB_ROLE)=' deploy/aws.env
curl -fsS https://YOUR_HOSTNAME/healthz
```

`grep` must print exactly `APP_DB_USER=dinebridge_app` and no `ALLOW_OWNER_DB_ROLE` line, and `/healthz` must answer `{"status":"ok"}`. If not, finish "Upgrading an existing deployment to the phase 1 security release" on the phase 1 release first.

The site is unavailable for some seconds in step 5 while the `api` and `web` containers are replaced; open pages recover by themselves. Nobody has to sign in again.

1. Take a manual dump and copy it off the server:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db \
     pg_dump --format=custom -U dinebridge dinebridge > ~/dinebridge-before-phase2.dump
   ```

2. Update the checkout (for a private repository, prefix `git pull` with the `GIT_SSH_COMMAND` used for cloning):

   ```sh
   git pull --ff-only origin main
   ```

3. Add the worker's password to `deploy/aws.env` and build. Leave the `APP_DB_USER=dinebridge_app` line where it is: this release ignores it, and the previous release needs it if you roll back.

   ```sh
   printf 'WORKER_DB_PASSWORD=%s\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(36))')" >> deploy/aws.env
   chmod 600 deploy/aws.env
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml config --quiet
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build
   ```

4. Apply migrations 013 and 014 and enable the worker role. The old API keeps running meanwhile and is not affected: both migrations only add things.

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/migrate.py
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/set_app_password.py
   ```

   The second command must print `dinebridge_app can now log in.` and `dinebridge_worker can now log in.` Migration 013 marks every outbox entry written before this release as processed, so the worker does not publish old history.

5. Start everything:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml ps
   curl -fsS https://YOUR_HOSTNAME/readyz
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml logs --tail=20 backup
   ```

   `api` and `worker` must be `healthy`, `/readyz` must say `"status":"ok"`, and the backup log must end with `verify-restore: ok …` and `backup: done` (the service takes its first backup as it starts). Place an order from a phone: it should appear on the kitchen screen within about a second, with the alert sound once the kitchen tab has been clicked. Then confirm that the API holds no owner password; this must print `0`:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T api env | grep -c POSTGRES_PASSWORD
   ```

6. Move photos to a bucket. Create the bucket (public read for `uploaded/*`, or a CDN in front), add `S3_BUCKET`, `S3_REGION`, `MEDIA_PUBLIC_BASE_URL` and credentials to `deploy/aws.env` but leave `MEDIA_STORAGE=local` for now, then:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python manage.py copy_media_to_bucket --dry-run
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python manage.py copy_media_to_bucket
   sed -i '/^MEDIA_STORAGE=/d' deploy/aws.env
   echo 'MEDIA_STORAGE=s3' >> deploy/aws.env
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d api
   ```

   Check that an existing photo and a newly uploaded one both load. A photo uploaded between the copy and the restart is still on the volume: run `copy_media_to_bucket` once more afterwards.

7. Off-server backups. Add `BACKUP_S3_URI` and its credentials to `deploy/aws.env`, then recreate the service, which takes a backup at once:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d backup
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml logs --tail=20 backup
   ```

   The log must show `verify-restore: ok …`, `uploaded to …` and `backup: done`, and the dump must be in the bucket.

8. Point an uptime monitor at `https://YOUR_HOSTNAME/readyz` and alert on any answer other than 200. Set `SENTRY_DSN` if you use Sentry and run `up -d` again so `api` and `worker` pick it up.

**Rolling back.** The phase 1 fallback (running the API as the owner) is gone. Rolling back phase 2 means returning to the previous release, which keeps running as `dinebridge_app`; the migrations stay, and the old code ignores what they added.

```sh
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml rm --stop --force worker backup
git checkout PREVIOUS_COMMIT
grep '^APP_DB_USER=dinebridge_app$' deploy/aws.env || printf 'APP_DB_USER=dinebridge_app\n' >> deploy/aws.env
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build api web
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d api web
```

- A smaller step that often suffices: `… stop worker`. Screens then update within about 15 seconds instead of one, and `/readyz` answers 503 after a minute.
- Events written while rolled back are published when a worker next starts. They are signals only, so this is harmless.
- If photos were already moved (step 6), do not roll back past that point: the previous release cannot serve photos from the bucket. Fix forward instead.
- If row-level security itself is the problem, `db/rollback/009_disable_rls.sql` (see the phase 1 section above) still applies; it is run through the `db` container and needs nothing from `api`.

For a local Compose checkout the same upgrade is: make sure `.env` has `APP_DB_PASSWORD` and `WORKER_DB_PASSWORD` (16 or more characters each), then

```sh
docker compose build
docker compose run --rm ops python db/migrate.py
docker compose run --rm ops python db/set_app_password.py
docker compose up -d
docker compose ps
```

## Known limitations of the phase 2 release

- **No real-time streams on the Vercel + Render path.** It stays on polling; set `VITE_EVENT_STREAMS=0` there.
- **The S3 adapter has not been exercised against a real bucket**, neither uploads nor `copy_media_to_bucket`; the tests use a stand-in client. The same holds for the bucket copy of backups (`BACKUP_S3_URI`).
- **Sentry delivery has not been exercised** against a real DSN.
- **Streams through Caddy have been checked only with `curl`** against a throwaway local stack (`compose.aws.yaml`, hostname `localhost`, Caddy's own certificate, HTTP/2): the first frame, a live event and the 15-second heartbeat each arrived as they were sent, without `Content-Encoding`. Not checked: a browser, a public certificate, HTTP/3, the five-minute reconnect, or many streams at once.
- **Nobody has verified the new screens in a browser**: stream-driven refresh, the kitchen alert sound, the ready-time labels and the kitchen pace form.
- **The rollback above has not been rehearsed.** The fresh install, the restore onto an empty server and the local upgrade have been run once each on a development machine, not on EC2.
- **One server.** The restore check proves a dump restores on the same PostgreSQL server; rehearse a restore onto a different machine before a pilot.
