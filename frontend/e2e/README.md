# Browser tests

Playwright tests of the guest menu and the staff portal, run in Chromium against a stack on this
machine. They are not part of CI yet (see "Why not in CI" below): run them before opening a pull
request that touches `frontend/` or a route the screens call, and say in the pull request that you did.

## Run

```sh
# 1. The stack, from the repository root (DJANGO_DEBUG=1 in .env: seeding is refused otherwise)
docker compose up -d --build db redis api worker
docker compose run --rm ops python db/migrate.py

# 2. The frontend dev server, in another terminal
cd frontend && npm ci && npm run dev

# 3. The tests
cd frontend/e2e
npm ci
npx playwright install chromium     # once per machine
npm test                            # about three minutes
npm run test:slow                   # the escalation timers: waits out the real 60 and 120 seconds
npm run report                      # the HTML report of the last run, with traces of failures
```

Run one file with `npx playwright test specs/03-waiter.spec.ts`, and watch it with `--headed`.

## How they stay independent

- **Each spec file seeds its own restaurant** in `beforeAll` with
  `docker compose run --rm -T ops python manage.py seed_e2e_tenant`: a new tenant, six free tables
  (T1 to T6), three dishes, and one account per role with fresh email addresses. Nothing depends on
  data left by a person or by another spec. The restaurants stay in the local database; they are
  small, and `docker compose down -v` removes everything.
- If the API runs outside Compose (`uv run python manage.py runserver`), seed with
  `E2E_SEED_COMMAND="uv run python manage.py seed_e2e_tenant" npm test`.
- **Rate limits are real.** Sign-in allows 20 attempts a minute per address, so `staffPage()` is
  called once per person per spec file and the page is kept; a guest's browser may place 10 orders
  and 6 calls a minute. One worker, no retries.
- Setup that is not the subject of a test goes through the API (`orderByApi`, `makeReady`,
  `goOnDuty`, `setGate` in `support/world.ts`); the thing under test goes through the screen.
- Every spec fails on a page error or a 5xx response from any page it opened.
- New controls of the staff screens are checked with `expectTapTarget` (at least 44 by 44 CSS
  pixels) on a 390 by 844 phone.

## Why not in CI

A reliable job needs PostgreSQL, Redis, the API under gunicorn with uvicorn workers (streams need
ASGI), the outbox worker, the Vite server and a Chromium download, and several assertions here are
about seconds. Until that job has been built and watched for flakiness on its own, a red suite
would block unrelated work. The API suites and `npm run build` stay the gate; this suite is run by
hand and recorded in the pull request.
