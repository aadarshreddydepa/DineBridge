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

`db/migrate.py`, `db/set_app_password.py` and `manage.py` commands other than `runserver`, `run_outbox` and `run_payment_jobs` connect as the owner: `OWNER_DATABASE_URL` if set, else `DATABASE_URL`, else `POSTGRES_USER`/`POSTGRES_PASSWORD`. If `DATABASE_URL` holds the restricted role, `OWNER_DATABASE_URL` must therefore be set wherever these tools run.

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
| `ops` | Only as `docker compose run --rm ops …` | Database owner (`POSTGRES_PASSWORD`), plus `APP_DB_PASSWORD` and `WORKER_DB_PASSWORD` so that `db/set_app_password.py` can apply them, `DJANGO_SECRET_KEY`, `QR_SIGNING_KEY`, the `S3_*` keys and the media volume. Use it for `python db/migrate.py`, `python db/set_app_password.py` and every `python manage.py` command (`bootstrap_tenant`, `staff_reset_link`, `copy_media_to_bucket`, and on a development machine `seed_local_demo` and `seed_e2e_tenant`). `docker compose exec api python manage.py …` no longer works: the API container cannot connect as the owner. The two seed commands create a restaurant with staff accounts and must never be run against a production database; both refuse to run unless `DJANGO_DEBUG=1`, and `compose.aws.yaml` fixes `DJANGO_DEBUG` to `0`. |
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
- **The phase 1 and phase 2 releases can run PostgreSQL out of connections.** They keep each database connection open for 60 seconds after a request (`CONN_MAX_AGE` 60). Under ASGI every request runs in a thread of its own, so a kept connection is never used again and only waits to be closed; a busy minute holds one connection per recent request until PostgreSQL refuses new ones ("remaining connection slots are reserved") and requests fail. It was seen when the browser suite ran against the API, not in a restaurant. The fix is in the phase 3 release (see "Database connections" below); a deployment still on phase 1 or 2 should upgrade rather than raise `max_connections`.

## Changes in the phase 3 release

Phase 3 adds the service flow: a visit gate, waiter calls with one responsible person, delivery tasks, duty and table sections, undo, staff order entry, moving a party, a table-wide guest view and role-specific staff screens. Routes and rules are in [api.md](api.md) ("Service flow"), tables in [schema.md](schema.md). It adds migrations 015 to 020 and **no new environment setting**: nothing has to be added to `.env` or `deploy/aws.env`. The timings of the service flow (`SERVICE_TIMINGS` in `dinebridge/settings.py`) are fixed in the code, one set for every restaurant.

### Database connections

`DB_CONN_MAX_AGE = 0` in `dinebridge/settings.py`: the API keeps no database connection after a request. It is a constant, not an environment setting, and applies to `DATABASE_URL` configurations too. The reason is the one given under the phase 2 limitations: under ASGI a connection kept after its request belongs to a thread that is gone and can never be reused. Every request now opens and closes one connection. If that set-up cost ever matters, put a connection pooler (PgBouncer, or the database provider's) in front of PostgreSQL; do not raise the constant.

### Security notes

A table's QR code is the only thing a guest needs, and since this release it shows more. Anyone who scans a table's QR code, or holds a photo of it, while that table has an active visit can read that table's orders, the notes on them, its calls and the first name of the waiter who answered, and can call or order as that table. Under the visit gate `NONE`, which every existing outlet keeps, the same person can also order to an empty table and the order reaches the kitchen. The gate settings (`ACCEPT_FIRST_ORDER`, `STAFF_OPENS`) protect only a visit's first order: once staff have accepted or opened a table, any phone that scans it orders straight to the kitchen. The only remedy today is for a manager to regenerate the table's QR code in the portal, which ends every phone's access to that table and makes the printed code useless until it is reprinted. A per-table join code is not implemented. The rate limits in [api.md](api.md) bound how fast one phone or one table can call and order; they do not tell a guest from a stranger.

## Upgrading an existing deployment to the phase 3 release

For the single-server Compose path (`compose.aws.yaml`). **Requirement: the phase 2 upgrade is finished and the deployment is healthy.** Check before you begin:

```sh
cd ~/dinebridge
curl -fsS https://YOUR_HOSTNAME/readyz
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml ps
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db \
  psql -At -U dinebridge -d dinebridge -c "SELECT max(version) FROM schema_migration"
```

`/readyz` must answer `"status":"ok"`, `api` and `worker` must be `healthy`, and the last command must print `014_kitchen_pace`. If it prints an earlier version, finish "Upgrading an existing deployment to the phase 2 release" first.

Do this outside service hours. Three things have to change together:

- **Migration 017 and the new API.** Migrations 015, 016, 018, 019 and 020 only add things as far as the phase 2 code is concerned, but once 017 is applied the phase 2 API answers 500 when a second phone at a table calls a waiter while the first call is open. Step 4 therefore applies the migrations and starts the new code in one command.
- **The API and the frontend.** The new screens need routes the phase 2 API does not have. On this path both are replaced by the same `up -d`; never deploy one without the other. A staff or guest tab that was open before the upgrade keeps the old screens until it is reloaded. Tabs from the phase 2 release mostly keep working meanwhile, because every route they call still exists; the exception is a waiter resolving a call, which now needs the waiter to be on duty, and only the new screen has that switch. A staff tab loaded from an earlier build of phase 3 itself (a test deployment of the branch) is different: its "Served" button posts an empty body and gets 400 until the tab is reloaded.
- **Existing outlets keep `visit_gate = NONE`.** Nothing about how a visit starts changes for them until a manager changes the setting. Outlets created after the upgrade (`bootstrap_tenant`) start with `ACCEPT_FIRST_ORDER`: their first orders wait for staff to accept the table.

The site is unavailable for some seconds in step 4 while the `api` and `web` containers are replaced. Nobody has to sign in again.

1. Take a manual dump and copy it off the server. It is the only way back to the phase 2 schema (see "Rolling back").

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db \
     pg_dump --format=custom -U dinebridge dinebridge > ~/dinebridge-before-phase3.dump
   ```

2. See what migration 017 will remove. Until now a table could hold one open call per phone; from now on it holds one per visit and kind. The migration keeps the oldest open call of each visit and kind and deletes the later ones, writing an `audit_event` row (`service_request.duplicate_removed`) for each. This lists the visits concerned; outside service hours it normally prints no rows:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db psql -U dinebridge -d dinebridge -c \
     "SELECT visit_id, kind, count(*) FROM service_request WHERE status = 'OPEN' GROUP BY 1, 2 HAVING count(*) > 1"
   ```

   A row with count 3 means two calls will be deleted. Resolve the calls in the portal first if you would rather nothing were deleted.

3. Update the checkout and build (for a private repository, prefix `git pull` with the `GIT_SSH_COMMAND` used for cloning). The running containers are not touched yet.

   ```sh
   git pull --ff-only origin main
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml config --quiet
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build
   ```

4. Apply migrations 015 to 020 and start the new code, as one command so that nothing runs in between for longer than it must:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/migrate.py \
     && sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d
   ```

   The first half must print `Already applied:` for 001 to 014 and `Applied:` for each of `015_visit_gate_and_states`, `016_floor_duty_and_sections`, `017_service_request_dispatch`, `018_delivery_task`, `019_line_progress_undo` and `020_visit_move_cascades`. Each migration is one transaction, so a failed one changes nothing, the ones before it stay applied, and `up -d` does not run. Migrations 019 and 020 give up after 5 seconds if they cannot lock their table (`Migration failed: … lock timeout`): run the same command again at once. If a migration from 017 on fails for any other reason, the phase 2 code is still running with the limitation described above: fix the cause and run the same command again.

5. Check:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml ps
   curl -fsS https://YOUR_HOSTNAME/readyz
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db psql -At -U dinebridge -d dinebridge \
     -c "SELECT max(version) FROM schema_migration" \
     -c "SELECT count(*) FROM audit_event WHERE action = 'service_request.duplicate_removed'"
   ```

   `api` and `worker` must be `healthy`, `/readyz` must say `"status":"ok"`, and the last command must print `020_visit_move_cascades` and the number of calls step 2 said would be removed.

6. Ask everyone to reload the staff portal, then smoke test on one table: scan, call a waiter before ordering, order, move the order to ready on the kitchen display, mark the delivery served on the Waiter or Floor screen, check out and complete billing.

How a visit starts has not changed at this point: `visit_gate` is `NONE` for every existing outlet. Nobody is on duty and no table has a waiter, so calls and ready food appear as unassigned work. What does change at once, for every restaurant: the staff portal shows the new screens by role; guests can call a waiter before ordering, and a table has one call of each kind, not one per phone; everyone at a table sees the whole table's orders (see "Security notes"); and a waiter has to be on duty to answer or finish a call or a delivery task (owners and managers finish them without being on duty, cashiers resolve calls as before, and marking a single line served needs no duty). Then, per restaurant, in the portal:

7. Waiters switch "On duty" on the Waiter screen and take their tables; from then on calls and ready food at those tables go to them. A waiter must be on duty to claim or finish a task.
8. When the team is ready, a manager chooses "Confirm the first order" under Settings → "Starting a table". It applies to tables that have no visit yet.

### Rolling back

Say what you mean by rolling back, because only some of it is possible.

- **Switching the new behaviour off, without changing code.** A manager sets "Starting a table" back to "No check"; tables already waiting can still be accepted or rejected. Waiters go off duty; work is then unassigned again. This is always possible and is the first thing to try.
- **Returning to the phase 2 code on the new schema.** Possible, with conditions. The phase 2 code does not know `PENDING` visits (it cannot take an order at such a table: it tries to start a second visit, which the database refuses) and can neither show nor resolve an answered call (and the guest who made it gets an error on calling again). Both of these must print 0 first; accept or reject waiting tables and resolve answered calls in the portal until they do:

  ```sql
  SELECT count(*) FROM dining_visit WHERE status = 'PENDING';
  SELECT count(*) FROM service_request WHERE status = 'ACKNOWLEDGED';
  ```

  Then set every outlet's gate back so that no new `PENDING` visit can appear, and go back:

  ```sh
  sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db \
    psql -U dinebridge -d dinebridge -c "UPDATE outlet SET visit_gate = 'NONE' WHERE visit_gate <> 'NONE'"
  git checkout PREVIOUS_COMMIT
  sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build
  sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d
  ```

  While on the phase 2 code: a second phone calling a waiter at a table that already has an open call gets an error (the per-visit unique index stays); guests see only their own phone's orders again; duty, sections and delivery tasks are ignored. The phase 2 code also keeps database connections open (see the limitation above). Delivery tasks it leaves open are closed by the phase 3 code at the next change to that visit's food, and are not listed once their visit has ended.
- **Returning to the phase 2 schema. Not possible in place.** There are no down migrations. The only way back is to restore the dump from step 1 onto an empty database (see "Backups and restore"), which loses every order, bill and menu change made since it was taken. The calls migration 017 deleted exist only in that dump; the `audit_event` rows record their IDs, not their contents.

Prefer fixing forward. None of these rollbacks, nor the upgrade itself from a phase 2 deployment on a server, has been rehearsed: the migrations have been applied to development databases only.

For a local Compose checkout the same upgrade is:

```sh
docker compose build
docker compose run --rm ops python db/migrate.py
docker compose up -d
docker compose ps
```

## Known limitations of the phase 3 release

- **A table's QR code gives access to the whole table**: see "Security notes" above. A phone that scanned a free table also sees the visit of a party that is later moved to it.
- **Alerts are in-app only.** A waiter whose phone is locked or whose tab is closed hears nothing; that is what the escalation times and the manager's "Needs attention" list are for.
- **The browser tests are not part of CI.** They run against a local stack (`frontend/e2e/README.md`), in Chromium only; nobody has yet run a service on real phones.
- **Undo is on the kitchen screen only**, for 10 seconds after one's own tap. The longer windows (2 minutes for one's own move, 15 minutes for a manager with a reason) and undoing a "served" are reachable only through the API.
- **A deactivated member can still sign in**; they see a "no restaurant access" screen and nothing else.
- **Merging two tables into one bill is not possible**; move one party, or settle two visits together at the counter.
- **The timings are the same for every restaurant** and can be changed only in the code.
- **Every request opens its own database connection** (see "Database connections"); there is no pooler in either Compose file.

### Email delivery for staff password links

Set `STAFF_LINK_DELIVERY=email` on the API with `EMAIL_HOST`, `EMAIL_PORT`,
`EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS` and a verified
`DEFAULT_FROM_EMAIL` address. DineBridge sends setup and reset links to the
account address. If the mail server rejects the message, the manager can
request a fresh link from Team. The default, `STAFF_LINK_DELIVERY=manual`,
keeps the copyable one-time link available for local and demo environments.

### Optional outlet features

Set `GAMES_ENABLED=1` to make the Games panel available to owners and managers. Each outlet
starts with games off. Owners and managers can enable Pairs, Four in a Row, Quick Quiz, or Quiz Duel,
set quiet hours, and pause play from Settings. The Games panel shows live matches and recent activity counts. Staff with management access can end a match or block games for a table's current visit. Ordering and billing use their own event stream.
Quiz Duel also requires enabling **Allow table against table** for that outlet.

Set `REPORTS_ENABLED=1` to show outlet reports, including Kitchen and Service, Tables, Staff, and Discounts and Cancellations, to owners and managers. Tenant-wide owners can also open group reports. The reports offer CSV exports. The standalone
Playwright suite exercises both features when their environment flags are set.

Apply migrations 034–039, then run `docker compose run --rm ops python manage.py backfill_stats` to prepare historical report activity. Run the same command periodically to fill newly closed or corrected business dates. Use `--outlet`, `--from`, and `--to` to scope a backfill. The reports read live activity for dates with missing or stale snapshots and read financial figures directly from the ledger.

### Razorpay payments

Apply migrations 040–044 before enabling checkout. Set `ONLINE_PAYMENTS_ENABLED=1` and provide `SECRETS_KEYS` to the API and the payment jobs service. The value is a comma-separated list of versioned AES keys such as `1:<URL-safe-base64-encoded-32-byte-key>`. Store it in the deployment's secret store and keep previous versions while any merchant credentials are encrypted with them. Keep `ALLOW_TEST_GATEWAY=1` limited to a disposable debug stack.

Start the reconciliation service with `docker compose --profile payments up -d payment-jobs`. Use the equivalent AWS Compose manifest on that deployment. The service enumerates due work through the worker database role and processes only the selected tenant through the restricted app role. Leave the service running after disabling new checkout so it can reconcile older attempts and returns.

In **Settings → Online payments**, connect the outlet's account. Register the displayed webhook URL and one-time secret in Razorpay, subscribing to `payment.captured`, `payment.failed`, `order.paid`, `refund.created`, `refund.processed`, and `refund.failed`. Leave old webhook URLs configured while their attempts can still reconcile. Enable guest checkout after checking the merchant account, capture settings, and an end-to-end payment and refund in the merchant's sandbox. [Razorpay Standard Checkout](https://razorpay.com/docs/payments/payment-gateway/web-integration/standard/integration-steps/)

#### Verify the merchant sandbox

1. Choose a designated outlet on a DineBridge staging deployment reachable through public HTTPS. Enable `RAZORPAY_SANDBOX_ENABLED=1` on the API and payment jobs. Keep `DJANGO_DEBUG=0` and guest online payments off for the outlet. [Razorpay webhook testing](https://razorpay.com/docs/webhooks/validate-test)
2. Generate a Test Mode Key ID and Key Secret in the Razorpay Dashboard. As the outlet owner, enter them in DineBridge **Settings → Online payments → Connect Razorpay**. Use the API key only through that secure form. [Razorpay API keys](https://razorpay.com/docs/payments/dashboard/account-settings/api-keys)
3. In the Razorpay **Test Mode** Dashboard, register the webhook URL and the one-time webhook secret shown by DineBridge. Subscribe to the payment and refund events listed above.
4. Open **Test payment** in the outlet's payment settings and complete the ₹1 checkout using a Razorpay test method. Confirm the screen records the verified browser confirmation, capture, and signed webhook. Share the staging URL, outlet name, and test order reference when requesting verification. [Razorpay test checkout](https://razorpay.com/docs/payments/payment-gateway/web-integration/standard/integration-steps/#2-test-integration)

### Guest email receipts

After applying migration 033, set `GUEST_EMAIL_RECEIPTS=1` on the API and
supply a separate, stable random `RECEIPT_HASH_KEY` of at least 32 bytes.
Configure the existing SMTP connection and `DEFAULT_FROM_EMAIL`.
The API sends an A4 PDF after a guest consents on a paid bill. It stores a
keyed recipient fingerprint for deduplication and the attachment's digest.
The address and attachment are sent to the configured mail server and are
never written to DineBridge storage.

Run `python manage.py prune_bill_email_receipts` daily using the same
database owner connection as the billing integrity command. It clears
recipient fingerprints after 30 days and marks interrupted sends uncertain.
The request reserves delivery before SMTP so a timeout or retry cannot
automatically deliver a second copy.

### WhatsApp receipts

Apply migration 045. Set `GUEST_WHATSAPP_RECEIPTS=1` on the API and set the stable `RECEIPT_HASH_KEY`. Supply the platform WhatsApp Business phone number ID in `WHATSAPP_PHONE_NUMBER_ID`, the Cloud API token in `WHATSAPP_ACCESS_TOKEN`, and the Meta App Secret in `WHATSAPP_APP_SECRET`. Choose a separate random `WHATSAPP_VERIFY_TOKEN` for callback setup. Set `WHATSAPP_GRAPH_VERSION` to a supported Graph version if overriding the default. These values belong in the deployment's secret store. [Meta WhatsApp Cloud API](https://developers.facebook.com/documentation/business-messaging/whatsapp/overview/)

In WhatsApp Manager, approve `bill_receipt_v1` as an English (`en`) Utility template with a Document header. Its four positional body parameters are the restaurant trade name, invoice number, total, and business date, in that order. A matching body is `Your bill from {{1}}. Invoice {{2}} for {{3}}, dated {{4}}. Reply STOP to opt out.` Configure `WHATSAPP_TEMPLATE_NAME` or `WHATSAPP_TEMPLATE_LANGUAGE` if the approved values differ. DineBridge uploads the A4 PDF and attaches it to the message. [Meta message template reference](https://developers.facebook.com/docs/graph-api/reference/whats-app-business-hsm)

Set Meta's webhook callback to the public HTTPS `/api/v1/hooks/whatsapp` URL and enter the configured verification token. Subscribe the app to WhatsApp Business Account `messages` events for delivery status and STOP requests. To verify the deployment, request a receipt from a paid staging bill using an opted-in Meta test recipient and check the attached PDF and signed delivery callback. [Meta webhook setup](https://developers.facebook.com/docs/graph-api/webhooks/getting-started/)

Run `python manage.py prune_bill_whatsapp_receipts` daily through the `ops` service. DineBridge stores a keyed recipient fingerprint for deduplication and STOP suppression. The recipient's phone number and the attachment are sent to Meta and kept out of DineBridge storage. If a send's outcome is uncertain, a retry of the same request will not send a second message.


## Monitor payments and recover confirmed returns

Apply migration 046 before deploying the worker. When online payments are enabled, start the
payments profile and use the same Redis database for the API and payment worker. Budget up to
four concurrent application database connections and one enumeration connection per worker.
Use `/healthz` for the API container and monitor `/readyz` separately.

- Alert on a missing worker heartbeat after 120 seconds or work overdue by more than five minutes.
  Both return HTTP 503. Check the payment worker process, Redis, database access and provider response times.
- Watch the JSON status as well. A degraded result can indicate work overdue by 90 seconds,
  a reconciliation error, a return open for more than one day or a request that needs attention.
- In **Online payment activity**, filter by **Needs attention**. Match the invoice and original payment
  to the provider records. A manager can use **Finalize return** once every provider return is processed.
  This records the accounting entries and an audit event without initiating another transfer.
  Escalate unconfirmed or conflicting amounts to the payment operator. Never pay twice to clear an alert.

## Report definitions

The overview uses non-void invoices on their business date for issued sales and the average
before tax. Credits reduce net sales on the credit note date. The average divides issued taxable
value by issued invoice count, rounded to a paise. A period with no issued bills has no average.
Collections include signed payment entries on their own business dates. Tips are shown separately.
Use the issued and credited taxable columns in the CSV to reconcile the net figure.
