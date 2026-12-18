# Browser tests

Playwright tests of the guest menu, operations and administration portals, run in Chromium against a stack on this
machine. CI runs the standard suite through the [split Docker gateway](../../docs/architecture.md#run-the-separate-portals-locally). For local testing use that setup and skip steps 1 and 2, or use Vite as shown below. Run it locally before opening a pull
request that touches `frontend/` or a route the screens call, and say in the pull request that you did.

## Run

```sh
# 1. The stack, from the repository root (DJANGO_DEBUG=1 in .env: seeding is refused otherwise; see below)
docker compose up -d --build db redis api worker
docker compose run --rm ops python database/migrate.py

# 2. The frontend dev server, in another terminal
cd frontend && npm ci && npm run dev

# 3. The tests
cd tests/e2e
npm ci
npx playwright install chromium     # once per machine
npm test                            # about two minutes
npm run test:slow                   # the escalation timers: waits out the real 60 and 120 seconds
npm run report                      # the HTML report of the last run, with traces of failures
```

Run one file with `npx playwright test specs/03-waiter.spec.ts`, and watch it with `--headed`.

`08-billing` and `09-guest-bill` issue bills and download one as a PDF. The PDF is rendered by
WeasyPrint inside the API container, so step 1 must build the image of this branch (`--build`, as
above): an image from before phase 4 lacks the system libraries and the fonts, and the download
answers 500. With the API outside Compose, install them first (`docs/deployment.md`, "Bill PDFs").

## How they stay independent

- **Each spec file seeds its own restaurant** in `beforeAll` with
  `docker compose run --rm -T -e E2E_SEED=1 ops python manage.py seed_e2e_tenant`: a new tenant,
  six free tables (T1 to T6), three dishes, and one account per role with fresh email addresses.
  Nothing depends on data left by a person or by another spec.
- **The seed command refuses unless three things hold**, because it runs as the database owner and
  prints working credentials: `DJANGO_DEBUG=1`; `E2E_SEED=1` in its environment (the suite passes
  it); and a database host that is local (`127.0.0.1`, `localhost`, `::1`, a Unix socket path, or
  the Compose service `db`). `E2E_SEED_REMOTE=1` lifts the last one, for a throwaway database
  somewhere else.
- **Seeded restaurants accumulate.** Every spec file of every run leaves a tenant named `e2e-…` in
  the local database, and there is no command that removes them: a tenant owns append-only ledgers
  and rows that other rows refer to with `RESTRICT`, so it cannot simply be deleted. They are
  small. To clear them, recreate the local database volume (`docker compose down -v`, then bring
  the stack up and migrate again as in "Run"); that removes everything else in it too.
- If the API runs outside Compose (`uv run python manage.py runserver`), seed with
  `E2E_SEED_COMMAND="E2E_SEED=1 uv run python manage.py seed_e2e_tenant" npm test`.
- **Rate limits are real.** Sign-in allows 20 attempts a minute per address and 10 per account in
  15 minutes, so `staffPage()` signs in once per person per restaurant and gives every later page
  of that person the same session; a guest's browser may place 10 orders and 6 calls a minute, and
  one table takes 12 calls a minute. One worker, no retries.
- **A scan is not followed to `FRONTEND_URL`.** `/q/<token>` redirects to `FRONTEND_URL`, which on
  a developer's machine is often the LAN address real phones use. `guestPage()` makes the scan
  without following the redirect and opens the same path on the address under test.
- **A phone that scanned an empty table learns of its first visit by asking** (every 15 seconds),
  unless it started the visit on its own screen; from then on changes are pushed. Tests that mean
  "pushed" wait 5 seconds at most, and say so; the one wait for that first poll allows 20.
- Setup that is not the subject of a test goes through the API (`orderByApi`, `makeReady`,
  `goOnDuty`, `setGate`, `enableBilling`, `serveEverything`, `billByApi`, `payByApi` in `support/world.ts`); the thing under test goes through the screen.
- **Nothing goes wrong quietly.** Every page made by the helpers is watched: an uncaught page
  error, a console error, a failed request, or any 4xx or 5xx answer to a request the page itself
  made fails the test in `afterEach` (`expectNoProblems()`). A refusal a test provokes on purpose
  is named in that test, for the one page it is provoked on, with
  `allowOn(page, /^401 GET \/api\/v1\/table$/)`; nothing is allowed by default.
  Pages are closed in `afterAll` (`closeAll()`), and a phone whose access a test ends is put away
  with `leave(page)`, so one file's pages never report into another's tests.
- The billing specs share one restaurant per file and build on each other's bills, because
  consecutive bill numbers (`000001`, `000002`, ...) are part of what they check. Like every
  other file they run in serial mode; run those files whole.
- `timed(label, ...)` writes how long a pushed change took to reach another screen into the report
  (the `delay` annotations, also printed by the list reporter).
- New controls are checked with `expectTapTarget` and, for every button of a view at once,
  `expectTapTargets` (at least 44 by 44 CSS pixels) on a 390 by 844 phone; `expectFullText` checks
  that a label is not cut with an ellipsis.

## Feature flags and extra checks

To include the feature-flagged Pairs and reports cases, start the API with
`GAMES_ENABLED=1` and `REPORTS_ENABLED=1`, and set `E2E_GAMES=1 E2E_REPORTS=1` for Playwright.
The Reports checks cover all ten submodules, applied date and outlet filters, CSV exports,
deep links and browser history, the collapsible sidebar, item search, and delayed or failed
responses. Chart fixtures additionally cover refunds, reversals, negative sales and missing
service samples. Item filter checks verify that category, measure, chart values, displayed totals
and the displayed-item CSV agree; mobile checks expand the compact filter panel. Geometry checks at 15 widths, including 600/601,
820/821 and 1100/1101 px, reject page overflow, controls outside card padding, and overlapping controls. Run them alone with `E2E_REPORTS=1 npm test -- 11-reports`.

When the API runs on a different local port, start Vite with
`DINEBRIDGE_DEV_API_URL=http://127.0.0.1:<api-port>`; for a different Vite origin, include that
origin in the API's `CSRF_TRUSTED_ORIGINS` and set `E2E_BASE_URL` to the same origin.

The receipt browser check also requires `E2E_GUEST_EMAIL_RECEIPTS=1`,
`GUEST_EMAIL_RECEIPTS=1`, a test `RECEIPT_HASH_KEY`, and a **local mail
catcher**. Use the isolated test stack for this case.

For online-payment browser tests, use an isolated localhost database and run Gunicorn with the
same ASGI worker and host options as the normal suite, substituting `tests.payment_browser_asgi:application`
for `dinebridge.asgi:application`. Set `DJANGO_DEBUG=1 ONLINE_PAYMENTS_ENABLED=1 ALLOW_TEST_GATEWAY=1
E2E_ONLINE_PAYMENTS=1` and a disposable versioned `SECRETS_KEYS` value on that API process. Set
`E2E_ONLINE_PAYMENTS=1` on Playwright. The fixture rejects live keys and blocks outbound provider requests.

The same ASGI fixture can simulate Meta Cloud API. Set `E2E_GUEST_WHATSAPP_RECEIPTS=1` and an
absolute, new temporary `E2E_WHATSAPP_SEND_LOG` path on both the API and Playwright. On the API,
also enable `GUEST_WHATSAPP_RECEIPTS=1` and provide disposable WhatsApp config and
`RECEIPT_HASH_KEY` values. The fixture records the template and invoice number after checking the
PDF upload. It performs no external delivery.
