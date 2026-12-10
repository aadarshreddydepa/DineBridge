# Phase 4 Billing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ] `) syntax for tracking.

**Goal:** DineBridge becomes the restaurant's billing system. An outlet states its legal identity once; a cashier issues a GST bill for a table with a consecutive number, records cash, card-machine and UPI payments (split tenders included), and the table closes exactly when the bill is paid. Staff and guests read the bill and download it as a PDF that prints ₹ and Indian scripts correctly, on A4 or an 80 mm roll. An issued bill can never be edited, by the API, by mistake or on purpose: corrections are new rows (void and reissue before payment, a full credit note after). An outlet that has not completed its legal profile behaves exactly as it does today.

**Architecture:** The database is built first and carries the rules: fifteen tables with row-level security, column-level grants, guard triggers that fire for every role, and deferred constraint triggers that refuse to commit a bill whose lines, adjustments, taxes, round-off and payments do not add up. All bill arithmetic is one pure function of integers (`api/billing/tax.py::compute`), used for the staff preview, the guest's estimate and the issue, and tested before any table exists. While a visit is open there is no bill row: the preview is computed on request, and issuing writes the bill once, complete, in one transaction that also takes the next number of the outlet's series. Payments are an insert-only ledger; the payment that brings a bill to its total sets it `PAID` and closes the visit in the same transaction. PDFs are rendered on demand from the frozen rows and never stored. The legacy external-bill flow (`closure_record`, `complete_billing`) keeps working behind a per-outlet `billing_mode`, which an owner switches once the legal profile and tax settings exist. Events stay signals: screens refetch snapshots.

**Tech Stack:** Django 5.2 + DRF (raw SQL through `api/db.py`, no ORM models), PostgreSQL 18 (row-level security, column grants, constraint triggers, `xid8`), psycopg 3, WeasyPrint 70.0 with bundled Noto fonts (Pango and HarfBuzz from an apt layer), pypdf 7.2.0 and hypothesis 6 for tests, pytest + pytest-django, React 19 + Vite + TypeScript (strict), Playwright 1.65 (Chromium).

**Spec:** `docs/superpowers/specs/2026-11-30-phase4-billing-design.md` (revised on 2026-12-02 while this plan was written; its last section lists the revisions).

## Ground rules for this repository

- **Work on a branch:** `git switch phase3-service-flow && git switch -c phase4-billing` before Task 1. The phase 3 screens must be on that branch first: when this plan was written, `phase3-frontend` had just been merged into `phase3-service-flow` (check with `ls frontend/src/staff/WaiterView.tsx frontend/e2e/specs/07-guest-table.spec.ts`; if either is missing, merge `phase3-frontend` first). Commit after every task. The full suite must be green before each commit.
- **Stage by explicit path.** Every commit step lists its files. Never `git add -A` or `git add .`; other work may be in the tree.
- **Run Python through uv:** `uv run pytest`, `uv run python db/migrate.py`.
- **SQL migrations own the schema.** Add numbered files in `db/migrations/`; never run `makemigrations` or `migrate`. This plan uses **021 to 024**. Run `ls db/migrations` first: the newest file must be `020_visit_move_cascades.sql`. If 021 is already taken, add the same offset to all four numbers everywhere in this plan (file names, the `schema_migration` insert inside each file, `db/rollback/024_…`, comments that name a migration, and the docs in Task 21).
- **Every new table gets row-level security, a policy and explicit REVOKEs in the same migration.** Migration 008 gives `dinebridge_app` full DML on every new table by default. This plan creates fifteen tables (Tasks 1, 3 and 4); each task states the privilege matrix and proves it from the catalog. Each table with a `tenant_id` must be added to `TENANT_TABLES` in `tests/test_isolation.py` and seeded in `_seed_every_tenant_table` in the same task; `gst_state` joins `NON_TENANT_RLS`.
- **Money is integer paise, and only `api/billing/tax.py` computes it.** No `float`, no `Decimal`, no arithmetic on amounts in views, templates or TypeScript. `sum()` of a `bigint` column is a `numeric` in PostgreSQL: cast it (`::bigint`) before it reaches Python.
- **Bill tables are written once.** API code inserts into `bill`, `bill_line`, `bill_tax_group`, `bill_adjustment`, `credit_note`, `payment`, `tip`, `tip_share` and never updates or deletes them; the only updates are the state columns of `bill`, `invoice_series.next_serial`, and the removal or revocation columns of `visit_adjustment` and `bill_share_link`.
- **Tests need tenant context.** Tests connect as `dinebridge_app`. Any direct SQL in a test must be preceded by `set_ctx(tenant_id)` from `tests/factory.py`, and by `set_ctx(tenant_id, staff_id)` for writing any bill table and for reading `invoice_series`, `tip`, `tip_share`, `bill_share_link`, `staff_user`; again after every client request, because the middleware clears the context. The helpers of `tests/billing.py` set the context they need.
- **Deferred checks and tests.** A test runs in one transaction that never commits. The billing consistency triggers are deferred, so they fire when a test calls `billing.flush_constraints()` and once more when the test ends (Django checks constraints before rolling back). Put a deliberately wrong row inside `with pytest.raises(DatabaseError), transaction.atomic():` so that it is rolled back; otherwise the test fails at teardown.
- **Inside one test everything happens at the same instant.** `now()` and every timestamp a test writes are equal. Never rely on the order of two rows made in one test; never `time.sleep`.
- **Tests that commit** (Task 11) use real connections on real threads: mark them `django_db(transaction=True)`, take the `committed` fixture, use a restaurant with a unique slug, and give every thread its own `set_ctx`, a `lock_timeout` and `connections.close_all()`. A bill committed by a test must be a real one (issued by `service.issue`): Task 14 checks every committed bill's hash.
- **Stream tests** open a stream with `HTTP_ACCEPT="text/event-stream"`; PDF routes are declared with `pdf=True` and tested with a browser's `Accept` header too. Do not add `pytest-asyncio`.
- **Management commands and migrations on the Compose stack run through `ops`:** `docker compose run --rm ops python db/migrate.py`, `docker compose run --rm ops python manage.py check_billing_integrity`. The `api` container has no owner credentials.
- **Local services:** `docker compose up -d db redis` must be running for pytest. `.env` supplies `POSTGRES_*`. Never print `.env` values. **Never point anything at port 6379 on this machine** (it belongs to an unrelated Redis): use `REDIS_PORT` from `.env`, e.g. `TEST_REDIS_URL=redis://127.0.0.1:$REDIS_PORT/15`.
- **PDF rendering needs Pango** from Task 12 on: `brew install pango` on macOS (Task 12, Step 1). The Docker image and CI install it themselves.
- **Nothing of a bill's content goes into a log.** Log lines name a bill by ID and a check by name; amounts, names, GSTINs and reasons never. The share token is redacted like the table token (Task 13).
- **Lock order, for every billing transaction:** the `dining_table` row, then the `dining_visit` row (`staff.locked_visit`), then `order_line` and `service_request` rows, then the `bill` row, then the `invoice_series` row, and `append_event` (which locks `outlet_event_mutex`) last. A configuration write locks the outlet's `outlet_billing_settings` row first; issuing holds that row `FOR SHARE`.
- **Long JSX lines.** `frontend/src/App.tsx`, `StaffApp.tsx`, `MenuStudio.tsx` and `TableOrders.tsx` contain lines several thousand characters long. Every frontend edit below names a string that occurs exactly once in the file at that point of the plan, or the start of a line that must be replaced whole. Do not reformat those files. Other work was still landing on `phase3-service-flow` while this plan was written: if an anchor does not match exactly once, read the surrounding code and apply the same change by hand.

## What was checked while writing this plan, and what was not

- **Checked by execution.** The arithmetic module and its 18 tests, including the property test over generated bills, were run and pass; every worked example of the spec was recomputed by hand and by the module (all are right as printed). The GSTIN module's tests that need no database were run. The four migrations, `db/tests/002_billing_integrity.sql`, the rollback script and every SQL string in the Python of this plan were parsed with PostgreSQL's own parser (libpg_query through `pglast` 8.9), including every PL/pgSQL and SQL function body. The expressions the triggers rely on, the date and year arithmetic, the integer tax formula of check C7 and the catalog functions the privilege tests use were run as read-only queries on the development database; the service queries that touch only existing tables were run through `EXPLAIN` there. All Python in the plan was compiled and linted (`pyflakes`), including each intermediate version of the modules that grow over several tasks. Every numeric expectation in the tests was computed with `tax.compute`. The PDF document was rendered for all three document types and both templates with WeasyPrint 70.0 and the bundled fonts, and its 32 database-free tests pass (Task 12). Every frontend edit was applied, task by task, to a copy of `frontend/` as it stood on `phase3-service-flow` at commit `c34d937` plus the uncommitted work in the tree, with the project's type-check passing after each of Tasks 15 to 20, `vite build` passing at the end, and the Playwright files type-checked against Playwright 1.65.1; every anchor matched exactly once.
- **Not executed.** No migration of this plan has been applied to any database, `pytest` was not run, the Docker image was not built, CI was not run, and the Playwright suite was not run: the tables, routes and screens did not exist. Steps whose first real proof is the run in that step are marked **Unverified:** with what to look for. Treat the first red run of each new test file as information about either the test or the code, read the failure, and fix whichever is wrong; do not weaken an assertion to get to green, least of all one about money.

## File structure

| File | Responsibility |
|---|---|
| `db/migrations/021_billing_reference.sql` | `gst_state` and its seed; `gstin_check_char`, `gstin_valid` |
| `db/migrations/022_billing_config.sql` | `tax_category` (seeded, immutable rate), `outlet_legal_profile`, `outlet_billing_settings`, `menu_item.tax_category_id`, `outlet_business_date()` |
| `db/migrations/023_billing_documents.sql` | `invoice_series`, `visit_adjustment`, `bill`, `bill_line`, `bill_tax_group`, `bill_adjustment`, `credit_note`, `payment`, `tip`, `tip_share`, `bill_share_link`; guards, policies, privileges, reporting indexes |
| `db/migrations/024_billing_functions.sql` | `billing_violations`, `bill_assert_consistent` and the deferred triggers, the visit and order-line guards, `billing_integrity_report`, `resolve_bill_share`, `resolve_entity` with four new kinds |
| `db/rollback/024_disable_billing_consistency.sql` | Emergency switch for the commit-time checks |
| `db/tests/002_billing_integrity.sql` | A bill built by SQL, the guards, and an empty integrity report |
| `api/billing/tax.py` | `compute`, `rhu`, `allocate`; the only bill arithmetic |
| `api/billing/gstin.py` | The GSTIN check character and form errors |
| `api/billing/numbering.py` | `fy_start_year`, `format_number`, `allocate`, `peek` |
| `api/billing/guard.py` | `bill_in_force`, `require_no_bill`, `require_order_unbilled` |
| `api/billing/config.py` | Legal profile, billing settings, tax categories, `public_billing` |
| `api/billing/integrity.py` | `content_hash`, `recomputed`, `problems` |
| `api/billing/service.py` | `draft_of`, `figures_json`, `load_bill`, `bill_json`, `visit_bill`, adjustments, `issue`, `settle`, `close_visit`, `outlet_bills`, `void_bill`, `close_empty`, `guest_bill` |
| `api/billing/payments.py` | `PaymentService.record`, `reverse`, `tip`, `credit_note`; `reverse_tips` |
| `api/billing/links.py` | Share links: `create`, `revoke_all`, `resolve` |
| `api/billing/document.py`, `render_check.py`, `templates/billing/v1/`, `fonts/` | The PDF: `render`, `render_data`, `pdf_response`, `amount_in_words`; the image check; the template, two stylesheets and twenty font files |
| `api/billing/views.py`, `api/billing/serializers.py` | The routes and their inputs |
| `api/management/commands/check_billing_integrity.py` | The report, every hash and every recomputation; exit status |
| `api/lines.py`, `api/staff.py` | (modify) the bill guard in `apply_move` and `cancel_checkout`; the mode check in `complete_billing` |
| `api/admin_views.py`, `api/views.py`, `api/catalog.py`, `api/serializers.py` | (modify) a dish's tax category; the catalogue; `billing` on the public config |
| `api/errors.py`, `api/logs.py`, `api/streams.py`, `api/storage.py`, `api/security/limits.py`, `api/security/policy.py` | (modify) the critical log line for a failed check; share-token redaction; the guest allow-list; `read(key)`; five limits; `LABELS` and `pdf=True` |
| `dinebridge/urls.py` | (modify) 21 staff route and method combinations, two guest routes, one public route |
| `Dockerfile`, `.github/workflows/ci.yml`, `deploy/backup/backup.sh`, `pyproject.toml`, `uv.lock`, `requirements.txt` | (modify) the Pango layer; apt, the image job and the integrity steps in CI; the daily report; `weasyprint`, `pypdf`, `hypothesis` |
| `tests/billing.py` | Helpers: `enable_billing`, `served_visit`, `raw_bill`, `raw_settled_bill`, `issue`, `billed_visit`, `pay`, `flush_constraints`, `violations`, `privileges`, `updatable_columns` |
| `tests/test_tax.py`, `test_gstin.py`, `test_billing_schema.py`, `test_billing_config.py`, `test_bill_preview.py`, `test_bill_issue.py`, `test_payments.py`, `test_bill_corrections.py`, `test_billing_concurrency.py`, `test_bill_document.py`, `test_guest_bill.py`, `test_billing_integrity.py` | New suites |
| `tests/test_isolation.py`, `tests/test_route_isolation.py`, `tests/test_storage.py` | (modify) fifteen new tables; four new URL parameters and the route count; `read` |
| `frontend/src/money.ts`, `frontend/src/billing/types.ts`, `BillView.tsx`, `billing.css` | Two-decimal money; the API's shapes; the read-only bill view shared by staff and guests |
| `frontend/src/staff/gstin.ts`, `LegalProfile.tsx`, `BillingSettings.tsx`, `BillingSetup.tsx`, `billing-setup.css` | The two owner panels under Settings |
| `frontend/src/staff/VisitBill.tsx`, `PaymentSheet.tsx`, `BillDialogs.tsx`, `BillsList.tsx`, `visit-bill.css` | The cashier's billing flow and the day's bills |
| `frontend/src/GuestBillSection.tsx` | "View bill" for guests |
| `frontend/src/App.tsx`, `StaffApp.tsx`, `MenuStudio.tsx`, `MenuBrowser.tsx`, `TableOrders.tsx`, `api.ts`, `types.ts`, `guest-table.css`, `menu-studio.css` | (modify) |
| `frontend/e2e/support/world.ts`, `specs/08-billing.spec.ts`, `specs/09-guest-bill.spec.ts`, `README.md` | Browser tests of the billing flows |
| `README.md`, `docs/api.md`, `docs/schema.md`, `docs/deployment.md`, `docs/compliance.md`, `.claude/napkin.md` | Documentation, the upgrade procedure, the accountant's checklist |

Names used across tasks (do not rename):

- A bill is **in force** while its status is `ISSUED` or `PAID` (not `VOID`). `guard.bill_in_force(visit_id)` returns it.
- Role sets: `policy.ALL_STAFF`, `policy.MANAGERS` (owner, manager), `billing.views.TILL` (owner, manager, cashier), `billing.views.OWNERS`.
- `service.draft_of(visit, settings=None)` returns a `Draft` (`settings`, `seller`, `lines`, `adjustments`, `outstanding`, `blockers`, `figures`); `service.figures_json(draft)` is the `Figures` shape; `service.load_bill(bill_id)` returns the bill's rows (`bill`, `lines`, `groups`, `adjustments`, `payments`, `credit_note`, `replaces_invoice_number`, `timezone`, `issued_by_name`); `service.bill_json(loaded, staff=False)` is the `Bill` shape; `service.bill_detail(bill_id)` is `{bill, tips, visit_closed}`.
- `service.issue(visit_id, actor_id, expected_total_paise, buyer=None)` returns `(bill_id, created)`. `service.settle(target, table, visit, bill, actor_id)` and `service.close_visit(target, table, visit, actor_id, action="visit.closed", after=None)` return events for the caller to append.
- `PaymentService.record(bill_id, tenders, tip, actor_id, idempotency_key)`, `.reverse(payment_id, actor_id, reason, replacement, idempotency_key)`, `.tip(bill_id, amount_paise, method, staff_user_id, actor_id, idempotency_key)`, `.credit_note(bill_id, actor_id, reason, refunds, idempotency_key)`: each returns `(bill_id, created)`.
- `document.render(bill_id, template)`, `document.pdf_response(pdf, invoice_number)`, `document.TEMPLATES`; `views._template(request, outlet_id)`.
- Events are `(event_type, payload)` pairs appended last with `services.emit(tenant_id, outlet_id, events, visit_id)`.
- Test data: `billing.GSTIN = "29ABCDE1234F1ZW"` (Karnataka), `billing.FSSAI`; the standard order is 2 × Biryani at ₹299.00, whose bill at 5% before tax is `billing.BASE` (taxable 598.00, CGST 14.95, SGST 14.95, round-off +0.10, total 628.00).
- Frontend: `rupees(paise)` (`money.ts`) on every billing screen; the menu keeps `formatMoney`. Types are in `frontend/src/billing/types.ts`.

Every task ends with the whole API suite green (`uv run pytest -q`), and from Task 15 on with `cd frontend && npm run build` green too. The count of staff route and method combinations asserted by `tests/test_route_isolation.py` changes in the tasks that add routes: 58 → 64 (Task 6) → 67 (Task 7) → 70 (Task 8) → 73 (Task 9) → 76 (Task 10) → 77 (Task 12) → 79 (Task 13). If it is not 58 when you start, phase 3 has added routes since this plan was written: add the difference to every number.

---

### Task 1: Reference data and the GSTIN check

The first billing objects have no tenant and no money: the list of GST state codes, and the function that says whether a GSTIN is well formed. Everything later leans on both (the legal profile's constraints in Task 3, the buyer's GSTIN on a bill in Task 4, the settings form in Task 16).

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| `gst_state` holds the 36 current codes; `uses_utgst` is true for exactly `04`, `26`, `31`, `35`, `38`; the retired codes 25 and 28 are absent | `test_the_state_list_is_seeded_with_the_union_territories_that_charge_utgst` |
| `gst_state` is protected by row-level security with a read-only policy; the API role may `SELECT` and nothing else; it is readable with no tenant context | `test_every_table_is_protected` (the table joins `NON_TENANT_RLS`), `test_reference_data_is_read_only_for_the_api_role` |
| The check character is right for the published sample, and every single-character change of a valid number is refused | `test_known_numbers_pass_and_every_single_character_change_fails` |
| The SQL functions and `api/billing/gstin.py` agree on 300 generated strings | `test_sql_and_python_agree_on_generated_strings` |
| A buyer's number may be a special registration (UIN); a seller's may not | `test_a_buyer_number_may_be_a_special_registration_but_a_seller_number_may_not` |

**Files:**
- Create: `db/migrations/021_billing_reference.sql`, `api/billing/__init__.py`, `api/billing/gstin.py`, `tests/test_gstin.py`
- Modify: `tests/test_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_gstin.py`:

```python
"""GSTIN checks: the Python used for form errors and the SQL used by table constraints agree."""
import random

from api.billing import gstin
from api.db import all_rows, one
from tests.factory import set_ctx

KNOWN_GOOD = ["27AAPFU0939F1ZV",   # the sample every public validator publishes
              "29ABCDE1234F1ZW", "04AABCU9603R1ZV", "33AAACB7890K2ZE"]


def test_known_numbers_pass_and_every_single_character_change_fails():
    for number in KNOWN_GOOD:
        assert gstin.valid_seller(number) and gstin.valid_buyer(number), number
        for position in range(15):
            for char in gstin.ALPHABET:
                if char != number[position]:
                    changed = number[:position] + char + number[position + 1:]
                    assert not gstin.valid_seller(changed), changed
                    assert not gstin.valid_buyer(changed), changed


def test_malformed_values_are_refused_without_an_error():
    for value in ("", None, "27AAPFU0939F1Z", "27AAPFU0939F1ZVX", "27aapfu0939f1zv", "27AAPFU0939F1ZV ",
                  "२७AAPFU0939F1ZV", "27AAPFU0939F0ZV"):
        assert gstin.valid_seller(value) is False, value
        assert gstin.valid_buyer(value) is False, value


def test_a_buyer_number_may_be_a_special_registration_but_a_seller_number_may_not():
    uin = "0717USA00041UN"  # a UIN-style body: digits where a seller has letters
    number = uin + gstin.check_char(uin)
    assert gstin.valid_buyer(number) and not gstin.valid_seller(number)


def test_seller_problems_name_the_state_and_the_pan():
    assert gstin.seller_problems("29ABCDE1234F1ZW", "29", "ABCDE1234F") == []
    assert gstin.seller_problems("29ABCDE1234F1ZW", "29") == []
    assert len(gstin.seller_problems("29ABCDE1234F1ZW", "27")) == 1
    assert "state code" in gstin.seller_problems("29ABCDE1234F1ZW", "27")[0]
    assert "PAN" in gstin.seller_problems("29ABCDE1234F1ZW", "29", "ABCDE1234G")[0]
    assert "check character" in gstin.seller_problems("29ABCDE1234F1ZX", "29")[0]
    assert "15 characters" in gstin.seller_problems("29ABCDE", "29")[0]


def test_sql_and_python_agree_on_generated_strings():
    rng = random.Random(4)
    bodies = ["".join(rng.choice(gstin.ALPHABET) for _ in range(14)) for _ in range(300)]
    for body in bodies:
        assert one("SELECT gstin_check_char(%s) AS c", [body])["c"] == gstin.check_char(body), body
    candidates = KNOWN_GOOD + [body + rng.choice(gstin.ALPHABET) for body in bodies] + [
        number[:14] + "0" for number in KNOWN_GOOD]
    for candidate in candidates:
        assert one("SELECT gstin_valid(%s) AS ok", [candidate])["ok"] is gstin.valid_seller(candidate), candidate


def test_the_state_list_is_seeded_with_the_union_territories_that_charge_utgst():
    set_ctx()  # reference data needs no tenant
    states = {row["code"]: row for row in all_rows("SELECT code, name, uses_utgst FROM gst_state")}
    assert len(states) == 36
    assert {code for code, row in states.items() if row["uses_utgst"]} == {"04", "26", "31", "35", "38"}
    assert states["07"]["name"] == "Delhi" and states["29"]["name"] == "Karnataka"
    assert "25" not in states and "28" not in states  # retired codes
```

In `tests/test_isolation.py`, replace the `NON_TENANT_RLS` line with:

```python
NON_TENANT_RLS = {"tenant", "staff_user", "staff_session", "staff_credential_token", "outbox_entry", "gst_state"}
```

and add below `test_floor_tables_are_written_but_never_deleted_from`:

```python
def test_reference_data_is_read_only_for_the_api_role():
    """gst_state has no tenant: everyone reads it, only a migration changes it."""
    assert (_can("gst_state", "SELECT"), _can("gst_state", "INSERT"), _can("gst_state", "UPDATE"),
            _can("gst_state", "DELETE")) == (True, False, False, False)
    set_ctx()
    assert one("SELECT count(*) AS n FROM gst_state")["n"] == 36
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("UPDATE gst_state SET uses_utgst = true WHERE code = '29'")
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_gstin.py tests/test_isolation.py -q`
Expected: collection of `tests/test_gstin.py` fails with `ModuleNotFoundError: No module named 'api.billing'`; `test_reference_data_is_read_only_for_the_api_role` fails with `relation "gst_state" does not exist`.

- [ ] **Step 3: The migration**

`db/migrations/021_billing_reference.sql`:

```sql
BEGIN;

-- GST state codes: the first two digits of a GSTIN, and which territories charge UTGST instead of
-- SGST (the union territories without a legislature). Reference data, the same for every tenant.
-- Not seeded: the retired codes 25 (Daman and Diu, merged into 26) and 28 (Andhra Pradesh before
-- its division), and the non-territorial codes 97 and 99. A restaurant cannot be registered there.
CREATE TABLE gst_state (
  code char(2) PRIMARY KEY CHECK (code ~ '^[0-9]{2}$'),
  name text NOT NULL UNIQUE CHECK (length(btrim(name)) > 0),
  uses_utgst boolean NOT NULL
);
INSERT INTO gst_state(code, name, uses_utgst) VALUES
  ('01', 'Jammu and Kashmir', false),
  ('02', 'Himachal Pradesh', false),
  ('03', 'Punjab', false),
  ('04', 'Chandigarh', true),
  ('05', 'Uttarakhand', false),
  ('06', 'Haryana', false),
  ('07', 'Delhi', false),
  ('08', 'Rajasthan', false),
  ('09', 'Uttar Pradesh', false),
  ('10', 'Bihar', false),
  ('11', 'Sikkim', false),
  ('12', 'Arunachal Pradesh', false),
  ('13', 'Nagaland', false),
  ('14', 'Manipur', false),
  ('15', 'Mizoram', false),
  ('16', 'Tripura', false),
  ('17', 'Meghalaya', false),
  ('18', 'Assam', false),
  ('19', 'West Bengal', false),
  ('20', 'Jharkhand', false),
  ('21', 'Odisha', false),
  ('22', 'Chhattisgarh', false),
  ('23', 'Madhya Pradesh', false),
  ('24', 'Gujarat', false),
  ('26', 'Dadra and Nagar Haveli and Daman and Diu', true),
  ('27', 'Maharashtra', false),
  ('29', 'Karnataka', false),
  ('30', 'Goa', false),
  ('31', 'Lakshadweep', true),
  ('32', 'Kerala', false),
  ('33', 'Tamil Nadu', false),
  ('34', 'Puducherry', false),
  ('35', 'Andaman and Nicobar Islands', true),
  ('36', 'Telangana', false),
  ('37', 'Andhra Pradesh', false),
  ('38', 'Ladakh', true);

-- No tenant_id: everyone may read it, nobody but a migration may change it. Migration 008 gives
-- the API role full DML on every new table.
ALTER TABLE gst_state ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_all ON gst_state FOR SELECT USING (true);
REVOKE INSERT, UPDATE, DELETE ON gst_state FROM dinebridge_app;

-- The 15th character of a GSTIN: "Luhn mod 36" over the first 14. Not in the Act or the Rules;
-- it is the check every public validator uses (27AAPFU0939F1ZV is the published sample).
-- api/billing/gstin.py computes the same thing for form errors.
CREATE FUNCTION gstin_check_char(p text) RETURNS text LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  alphabet constant text := '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ';
  total integer := 0;
  product integer;
BEGIN
  FOR i IN 1..14 LOOP
    product := (strpos(alphabet, substr(p, i, 1)) - 1) * (CASE WHEN i % 2 = 0 THEN 2 ELSE 1 END);
    total := total + product / 36 + product % 36;
  END LOOP;
  RETURN substr(alphabet, ((36 - total % 36) % 36) + 1, 1);
END $$;

-- A seller's GSTIN: state code, PAN, entity character, Z, check character.
CREATE FUNCTION gstin_valid(p text) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
  SELECT p ~ '^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$' AND right(p, 1) = gstin_check_char(p) $$;

INSERT INTO schema_migration(version) VALUES ('021_billing_reference');
COMMIT;
```

The seed and the five UTGST flags are item 10 of the list for the chartered accountant (`docs/compliance.md`, Task 21): confirm them against the GST portal's list before the first pilot outlet in a union territory.

- [ ] **Step 4: The Python check**

Create `api/billing/__init__.py` as an empty file.

`api/billing/gstin.py`:

```python
"""GSTIN checks for form errors. The database repeats them (gstin_valid, migration 021).

A GSTIN is 15 characters: state code (2), PAN (10), entity number (1), 'Z', check character.
The check character is "Luhn mod 36" over the first 14. It proves a number is well formed,
not that the registration is active.
"""
import re

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
SELLER = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
# UIN and other special registrations do not follow the seller pattern.
BUYER = re.compile(r"[0-9]{2}[0-9A-Z]{13}")
PAN = re.compile(r"[A-Z]{5}[0-9]{4}[A-Z]")


def check_char(first14):
    """The 15th character for the first 14 of a GSTIN (upper-case letters and digits)."""
    total = 0
    for position, char in enumerate(first14[:14], start=1):
        product = ALPHABET.index(char) * (2 if position % 2 == 0 else 1)
        total += product // 36 + product % 36
    return ALPHABET[(36 - total % 36) % 36]


def valid_seller(gstin):
    return bool(SELLER.fullmatch(gstin or "")) and gstin[14] == check_char(gstin)


def valid_buyer(gstin):
    return bool(BUYER.fullmatch(gstin or "")) and gstin[14] == check_char(gstin)


def seller_problems(gstin, state_code, pan=None):
    """What is wrong with a seller's GSTIN, as field errors for the legal-profile form. [] if fine."""
    if not SELLER.fullmatch(gstin or ""):
        return ["A GSTIN has 15 characters: 2 digits, the 10-character PAN, an entity character, Z and a check character."]
    problems = []
    if gstin[14] != check_char(gstin):
        problems.append("This GSTIN's check character does not match. Check it for a typing mistake.")
    if state_code and gstin[:2] != state_code:
        problems.append("The first two digits of the GSTIN must be the state code of the outlet's address.")
    if pan and gstin[2:12] != pan:
        problems.append("Characters 3 to 12 of the GSTIN must be the PAN.")
    return problems
```

- [ ] **Step 5: Run**

Run: `uv run pytest tests/test_gstin.py tests/test_isolation.py -q`
Expected: every test passes (`tests/test_gstin.py`: 6 passed).

Run: `uv run pytest -q`
Expected: every test passes.

Checked while writing this plan: the migration parses with PostgreSQL's parser, including the PL/pgSQL body; the four tests of `tests/test_gstin.py` that need no database were executed against `api/billing/gstin.py` and pass (each of the four known numbers survives none of its 525 single-character changes). **Unverified:** the two tests that call the SQL functions and the seed count. If `test_sql_and_python_agree_on_generated_strings` fails, the two implementations differ: compare them character by character against the algorithm in the spec, section 1; do not loosen the test.

- [ ] **Step 6: Commit**

```bash
git add db/migrations/021_billing_reference.sql api/billing/__init__.py api/billing/gstin.py tests/test_gstin.py tests/test_isolation.py
git commit -m "feat(billing): GST state codes and the GSTIN check, in SQL and in Python"
```

---

### Task 2: Bill arithmetic as a pure function

One function computes every bill: the staff preview, the guest's estimate and the issue all call `api/billing/tax.py::compute`. It takes and returns Python `int` paise only, reads nothing and imports nothing from Django, so it is tested here without a database, before any table exists: every worked example of the spec to the paisa, and for hundreds of generated bills the invariants the database will later enforce (C1 to C8 of the spec, section 9).

Every expected figure below was derived twice while this plan was written: by hand from the spec's algorithm, and by running the module. The spec's six examples and its tip example are right as printed.

| Example (spec, section 2) | Figures asserted, in paise |
|---|---|
| A: exclusive, 5% | taxable 111100, CGST 2778, SGST 2778, round-off +44, total 116700 |
| B: inclusive, 5% | each half 1926, taxable 77048, total 80900 |
| C: complimentary unit, 15% line discount, 10% bill discount | shares 8500 / 1573 / 2600 / 1490, taxable 127462, each half 3187, round-off −36, total 133800 |
| D: 18%, 10% service charge | service charge 19850, taxable 218350, each half 19652, round-off +46, total 257700 |
| E: inclusive, fixed ₹100 off | shares 5706 / 3435 / 859, each half 2257, taxable 90286, total 94800 |
| F: composition | no tax, round-off −25, total 50500 |
| Tip of ₹150 over 7, 3 and 2 units | 8750, 3750, 2500 |

**Files:**
- Create: `api/billing/tax.py`, `tests/test_tax.py`
- Modify: `pyproject.toml`, `uv.lock`, `requirements.txt`

- [ ] **Step 1: The property-testing library**

```bash
uv add --dev "hypothesis>=6.130,<7"
uv export --no-hashes --format requirements-txt -o requirements.txt
```

`hypothesis` generates the random bills. It is a development dependency; `requirements.txt` is regenerated with the command in its own header, as after every dependency change. (This plan was written against hypothesis 6.170.24.)

- [ ] **Step 2: Write the failing tests**

`tests/test_tax.py`:

```python
"""api/billing/tax.py: the worked examples of the design, to the paisa, and the properties that
hold for every bill. No database: the module is a pure function of integers."""
import random

import pytest
from hypothesis import given, settings as hypothesis_settings
from hypothesis import strategies as st

from api.billing.tax import Adjustment, Line, Seller, Settings, allocate, compute, rhu

REGULAR = Seller("REGULAR", False)
EXCLUSIVE = Settings(prices_include_tax=False, round_to_rupee=True)
INCLUSIVE = Settings(prices_include_tax=True, round_to_rupee=True)
MONEY = ("gross_paise", "line_discount_paise", "bill_discount_paise", "net_paise", "service_charge_paise",
         "taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise", "round_off_paise", "total_paise")


def line(number, rupees_paise, quantity, rate_bp=500, hsn_sac="996331"):
    return Line(number, f"line-{number}", rupees_paise, quantity, rate_bp, hsn_sac)


def money(figures):
    return {name: getattr(figures, name) for name in MONEY}


# --- the worked examples of the design, section 2 ----------------------------------------------

def test_example_a_exclusive_prices_at_5_percent():
    figures = compute([line(1, 28900, 2), line(2, 24900, 1), line(3, 5500, 3), line(4, 11900, 1)], [], EXCLUSIVE, REGULAR)
    assert money(figures) == {
        "gross_paise": 111100, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 111100,
        "service_charge_paise": 0, "taxable_paise": 111100, "cgst_paise": 2778, "sgst_paise": 2778,
        "utgst_paise": 0, "round_off_paise": 44, "total_paise": 116700}
    assert [entry.gross_paise for entry in figures.lines] == [57800, 24900, 16500, 11900]


def test_example_b_inclusive_prices_never_change_what_the_guest_pays():
    figures = compute([line(1, 35000, 1), line(2, 18000, 2), line(3, 9900, 1)], [], INCLUSIVE, REGULAR)
    assert money(figures) == {
        "gross_paise": 80900, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 80900,
        "service_charge_paise": 0, "taxable_paise": 77048, "cgst_paise": 1926, "sgst_paise": 1926,
        "utgst_paise": 0, "round_off_paise": 0, "total_paise": 80900}
    assert rhu(77048 * 250, 10000) == 1926  # the check in the design: 770.48 at 2.5% is 19.26


def test_example_c_a_complimentary_unit_a_line_discount_and_a_bill_discount():
    adjustments = [Adjustment("LINE_DISCOUNT", "line-2", "PERCENT", value_bp=1500),
                   Adjustment("COMPLIMENTARY", "line-4", units=1),
                   Adjustment("BILL_DISCOUNT", None, "PERCENT", value_bp=1000)]
    figures = compute([line(1, 42500, 2), line(2, 18500, 1), line(3, 6500, 4), line(4, 14900, 2)],
                      adjustments, EXCLUSIVE, REGULAR)
    assert [(entry.gross_paise, entry.line_discount_paise, entry.bill_discount_share_paise, entry.net_paise)
            for entry in figures.lines] == [(85000, 0, 8500, 76500), (18500, 2775, 1573, 14152),
                                            (26000, 0, 2600, 23400), (29800, 14900, 1490, 13410)]
    assert [entry.complimentary_qty for entry in figures.lines] == [0, 0, 0, 1]
    assert money(figures) == {
        "gross_paise": 159300, "line_discount_paise": 17675, "bill_discount_paise": 14163, "net_paise": 127462,
        "service_charge_paise": 0, "taxable_paise": 127462, "cgst_paise": 3187, "sgst_paise": 3187,
        "utgst_paise": 0, "round_off_paise": -36, "total_paise": 133800}
    assert {entry.adjustment.kind: entry.amount_paise for entry in figures.adjustments} == {
        "LINE_DISCOUNT": 2775, "COMPLIMENTARY": 14900, "BILL_DISCOUNT": 14163}


def test_example_d_specified_premises_with_a_service_charge_the_guest_agreed_to():
    figures = compute([line(1, 65000, 2, 1800), line(2, 32500, 1, 1800), line(3, 18000, 2, 1800)],
                      [Adjustment("SERVICE_CHARGE", None, "PERCENT", value_bp=1000)], EXCLUSIVE, REGULAR)
    assert money(figures) == {
        "gross_paise": 198500, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 198500,
        "service_charge_paise": 19850, "taxable_paise": 218350, "cgst_paise": 19652, "sgst_paise": 19652,
        "utgst_paise": 0, "round_off_paise": 46, "total_paise": 257700}
    assert [(group.rate_bp, group.base_paise, group.service_charge_share_paise) for group in figures.groups] == [
        (1800, 218350, 19850)]


def test_example_e_inclusive_prices_with_a_fixed_discount():
    figures = compute([line(1, 29900, 2), line(2, 12000, 3), line(3, 4500, 2)],
                      [Adjustment("BILL_DISCOUNT", None, "FIXED", value_paise=10000)], INCLUSIVE, REGULAR)
    assert [(entry.bill_discount_share_paise, entry.net_paise) for entry in figures.lines] == [
        (5706, 54094), (3435, 32565), (859, 8141)]
    assert money(figures) == {
        "gross_paise": 104800, "line_discount_paise": 0, "bill_discount_paise": 10000, "net_paise": 94800,
        "service_charge_paise": 0, "taxable_paise": 90286, "cgst_paise": 2257, "sgst_paise": 2257,
        "utgst_paise": 0, "round_off_paise": 0, "total_paise": 94800}


def test_example_f_a_composition_dealer_shows_no_tax():
    figures = compute([line(1, 24950, 1), line(2, 8525, 3)], [], INCLUSIVE, Seller("COMPOSITION", False))
    assert money(figures) == {
        "gross_paise": 50525, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 50525,
        "service_charge_paise": 0, "taxable_paise": 50525, "cgst_paise": 0, "sgst_paise": 0,
        "utgst_paise": 0, "round_off_paise": -25, "total_paise": 50500}
    assert figures.prices_include_tax is False  # ignored for a seller that is not REGULAR
    assert [(group.rate_bp, group.taxable_paise) for group in figures.groups] == [(0, 50525)]


def test_the_tip_example_of_section_3_uses_the_same_allocation():
    assert allocate(15000, [7, 3, 2]) == [8750, 3750, 2500]


# --- single rules -------------------------------------------------------------------------------

def test_rounding_is_half_up_in_integers():
    assert [rhu(a, 2) for a in (0, 1, 2, 3)] == [0, 1, 1, 2]
    assert rhu(111100 * 250, 10000) == 2778   # 27.775 goes up
    assert rhu(127462 * 250, 10000) == 3187   # 31.8655 goes up
    assert rhu(4, 10) == 0 and rhu(5, 10) == 1


def test_allocation_gives_the_spare_paise_to_the_largest_remainders_and_ties_to_the_lower_index():
    assert allocate(100, [1, 1, 1]) == [34, 33, 33]
    assert allocate(14163, [85000, 15725, 26000, 14900]) == [8500, 1573, 2600, 1490]
    assert allocate(0, [5, 0]) == [0, 0]
    assert allocate(7, [0, 3, 0]) == [0, 7, 0]


def test_a_union_territory_charges_utgst_in_place_of_sgst():
    figures = compute([line(1, 10000, 1)], [], EXCLUSIVE, Seller("REGULAR", True))
    assert (figures.cgst_paise, figures.sgst_paise, figures.utgst_paise) == (250, 0, 250)


def test_two_rates_make_two_groups_and_share_the_service_charge():
    figures = compute([line(1, 10001, 1, 500), line(2, 20002, 1, 1800)],
                      [Adjustment("SERVICE_CHARGE", None, "PERCENT", value_bp=1000)], EXCLUSIVE, REGULAR)
    assert figures.service_charge_paise == 3000  # 10% of 300.03 is 30.003
    assert [(group.rate_bp, group.service_charge_share_paise, group.base_paise, group.cgst_paise)
            for group in figures.groups] == [(500, 1000, 11001, 275), (1800, 2000, 22002, 1980)]


def test_without_rounding_the_total_keeps_its_paise():
    figures = compute([line(1, 28900, 2)], [], Settings(False, False), REGULAR)
    assert (figures.round_off_paise, figures.total_paise) == (0, 57800 + 2 * 1445)


def test_a_fixed_discount_never_takes_more_than_there_is():
    figures = compute([line(1, 5000, 1)], [Adjustment("BILL_DISCOUNT", None, "FIXED", value_paise=999999)],
                      EXCLUSIVE, REGULAR)
    assert (figures.bill_discount_paise, figures.net_paise, figures.total_paise) == (5000, 0, 0)


def test_complimentary_units_are_clamped_to_the_units_still_billable():
    figures = compute([line(1, 5000, 2)], [Adjustment("COMPLIMENTARY", "line-1", units=5)], EXCLUSIVE, REGULAR)
    assert (figures.lines[0].complimentary_qty, figures.net_paise) == (2, 0)


def test_an_adjustment_of_a_line_that_is_no_longer_billable_applies_to_nothing():
    figures = compute([line(1, 5000, 1)], [Adjustment("LINE_DISCOUNT", "cancelled-line", "PERCENT", value_bp=5000)],
                      EXCLUSIVE, REGULAR)
    assert figures.adjustments == () and figures.net_paise == 5000


def test_amounts_are_ints_and_nothing_else_is_accepted():
    with pytest.raises(TypeError):
        compute([Line(1, "a", 289.0, 2, 500, "996331")], [], EXCLUSIVE, REGULAR)
    with pytest.raises(TypeError):
        compute([Line(1, "a", 28900, True, 500, "996331")], [], EXCLUSIVE, REGULAR)
    with pytest.raises(TypeError):
        rhu(1.5, 2)
    with pytest.raises(ValueError):
        compute([], [], EXCLUSIVE, REGULAR)
    with pytest.raises(ValueError):
        compute([line(1, 100, 1, rate_bp=501)], [], EXCLUSIVE, REGULAR)
    with pytest.raises(ValueError):
        compute([line(1, 100, 1)], [Adjustment("BILL_DISCOUNT", None, "PERCENT", value_bp=1),
                                    Adjustment("BILL_DISCOUNT", None, "PERCENT", value_bp=2)], EXCLUSIVE, REGULAR)


# --- properties, for generated bills -----------------------------------------------------------

discounts = st.one_of(
    st.none(),
    st.builds(lambda bp: ("PERCENT", bp, None), st.integers(1, 10000)),
    st.builds(lambda paise: ("FIXED", None, paise), st.integers(1, 10_000_000)))
bill_lines = st.lists(
    st.tuples(st.integers(0, 5_000_000), st.integers(1, 20), st.sampled_from([0, 500, 1800]),
              st.sampled_from(["996331", "2106"]), discounts, st.one_of(st.none(), st.integers(1, 25))),
    min_size=1, max_size=40)


def build(rows, bill_discount, service_charge_bp):
    lines, adjustments = [], []
    for number, (price, quantity, rate, hsn_sac, discount, free) in enumerate(rows, start=1):
        lines.append(Line(number, number, price, quantity, rate, hsn_sac))
        if discount:
            adjustments.append(Adjustment("LINE_DISCOUNT", number, discount[0], discount[1], discount[2]))
        if free:
            adjustments.append(Adjustment("COMPLIMENTARY", number, units=free))
    if bill_discount:
        adjustments.append(Adjustment("BILL_DISCOUNT", None, bill_discount[0], bill_discount[1], bill_discount[2]))
    if service_charge_bp:
        adjustments.append(Adjustment("SERVICE_CHARGE", None, "PERCENT", value_bp=service_charge_bp))
    return lines, adjustments


@hypothesis_settings(max_examples=400, deadline=None)
@given(rows=bill_lines, bill_discount=discounts, service_charge_bp=st.one_of(st.none(), st.integers(1, 2000)),
       inclusive=st.booleans(), rounding=st.booleans(), utgst=st.booleans(),
       registration=st.sampled_from(["REGULAR", "COMPOSITION", "UNREGISTERED"]), seed=st.integers(0, 2**32))
def test_every_generated_bill_adds_up(rows, bill_discount, service_charge_bp, inclusive, rounding, utgst,
                                      registration, seed):
    lines, adjustments = build(rows, bill_discount, service_charge_bp)
    settings, seller = Settings(inclusive, rounding), Seller(registration, utgst)
    bill = compute(lines, adjustments, settings, seller)
    regular = registration == "REGULAR"
    applied = {}
    for entry in bill.adjustments:
        applied[entry.adjustment.kind] = applied.get(entry.adjustment.kind, 0) + entry.amount_paise

    # Lines (C1 to C4 of the design, section 9).
    assert [entry.gross_paise for entry in bill.lines] == [entry.unit_price_paise * entry.quantity for entry in lines]
    assert sum(entry.gross_paise for entry in bill.lines) == bill.gross_paise
    assert (sum(entry.line_discount_paise for entry in bill.lines) == bill.line_discount_paise
            == applied.get("LINE_DISCOUNT", 0) + applied.get("COMPLIMENTARY", 0))
    assert (sum(entry.bill_discount_share_paise for entry in bill.lines) == bill.bill_discount_paise
            == applied.get("BILL_DISCOUNT", 0))
    assert all(entry.net_paise == entry.gross_paise - entry.line_discount_paise - entry.bill_discount_share_paise
               for entry in bill.lines)
    assert sum(entry.net_paise for entry in bill.lines) == bill.net_paise
    assert bill.net_paise == bill.gross_paise - bill.line_discount_paise - bill.bill_discount_paise
    # No share of the bill discount is more than its proportional share rounded up.
    before = [entry.gross_paise - entry.line_discount_paise for entry in bill.lines]
    if sum(before):
        assert all(entry.bill_discount_share_paise <= -(-bill.bill_discount_paise * value // sum(before))
                   for entry, value in zip(bill.lines, before))

    # Groups (C5 to C8).
    assert (sum(group.service_charge_share_paise for group in bill.groups) == bill.service_charge_paise
            == applied.get("SERVICE_CHARGE", 0))
    assert {(group.rate_bp, group.hsn_sac) for group in bill.groups} == {
        (entry.tax_rate_bp, entry.hsn_sac) for entry in bill.lines}
    for group in bill.groups:
        of_group = sum(entry.net_paise for entry in bill.lines
                       if (entry.tax_rate_bp, entry.hsn_sac) == (group.rate_bp, group.hsn_sac))
        assert group.base_paise == of_group + group.service_charge_share_paise
        half = group.rate_bp // 2
        if bill.prices_include_tax:
            assert group.cgst_paise == (2 * group.base_paise * half + 10000 + group.rate_bp) // (2 * (10000 + group.rate_bp))
            assert group.taxable_paise + 2 * group.cgst_paise == group.base_paise
        else:
            assert group.taxable_paise == group.base_paise
            assert group.cgst_paise == (2 * group.taxable_paise * half + 10000) // 20000
        assert group.cgst_paise == group.sgst_paise + group.utgst_paise
        assert (group.sgst_paise if utgst else group.utgst_paise) == 0
    for name in ("taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise"):
        assert sum(getattr(group, name) for group in bill.groups) == getattr(bill, name)

    # The bill.
    assert bill.cgst_paise == bill.sgst_paise + bill.utgst_paise
    assert bill.prices_include_tax == (inclusive and regular)
    if bill.prices_include_tax:
        assert bill.taxable_paise + 2 * bill.cgst_paise == bill.net_paise + bill.service_charge_paise
    else:
        assert bill.taxable_paise == bill.net_paise + bill.service_charge_paise
    if not regular:
        assert bill.cgst_paise == 0 and all(entry.tax_rate_bp == 0 for entry in bill.lines)
    assert bill.total_paise == bill.taxable_paise + 2 * bill.cgst_paise + bill.round_off_paise
    assert -49 <= bill.round_off_paise <= 50
    assert bill.total_paise % 100 == 0 if rounding else bill.round_off_paise == 0

    # Integers only, none negative except the round-off.
    amounts = [getattr(bill, name) for name in MONEY]
    amounts += [value for entry in bill.lines for value in (
        entry.gross_paise, entry.line_discount_paise, entry.bill_discount_share_paise, entry.net_paise,
        entry.complimentary_qty)]
    amounts += [value for group in bill.groups for value in (
        group.base_paise, group.service_charge_share_paise, group.taxable_paise, group.cgst_paise,
        group.sgst_paise, group.utgst_paise)]
    amounts += [entry.amount_paise for entry in bill.adjustments]
    assert all(type(value) is int for value in amounts)
    assert all(value >= 0 for value in amounts if value is not bill.round_off_paise) and bill.total_paise >= 0

    # The order the lines arrive in does not matter: they are taken in line_no order.
    shuffled = list(lines)
    random.Random(seed).shuffle(shuffled)
    assert compute(shuffled, list(reversed(adjustments)), settings, seller) == bill


@given(amount=st.integers(0, 10**12), weights=st.lists(st.integers(0, 10**9), min_size=1, max_size=60))
def test_allocation_always_adds_up_and_never_exceeds_the_ceiling(amount, weights):
    if sum(weights) == 0:
        amount = 0
    shares = allocate(amount, weights)
    assert sum(shares) == amount and all(type(share) is int and share >= 0 for share in shares)
    if amount:
        total = sum(weights)
        assert all(amount * weight // total <= share <= -(-amount * weight // total)
                   for share, weight in zip(shares, weights))
```

- [ ] **Step 3: Run to confirm failure**

Run: `uv run pytest tests/test_tax.py -q`
Expected: collection fails with `ModuleNotFoundError: No module named 'api.billing.tax'`.

- [ ] **Step 4: Implement**

`api/billing/tax.py`:

```python
"""Bill arithmetic. One function, compute(), for the staff preview, the guest view and the issue.

Every amount is a Python int of paise; this module contains no float and no Decimal, and it reads
nothing: callers hand it the lines, the visit's adjustments, two settings and the seller.

The steps (the numbers are the ones in the design, section 2):
  1   line gross              g = unit price * billable units
  2a  complimentary units     comp = unit price * units given free
  2b  line discount           on what is left of the line
  3   bill discount           on the sum of the lines, shared out by largest remainder
  4   service charge          on the net, shared out over the rate groups by largest remainder
  5-6 tax per rate group      each half (CGST, SGST or UTGST) rounded half-up to the paisa
  7-8 bill sums, round-off    the total rounded half-up to the rupee when the outlet asks for it
"""
from dataclasses import dataclass

CALC_VERSION = 1
KINDS = ("BILL_DISCOUNT", "LINE_DISCOUNT", "COMPLIMENTARY", "SERVICE_CHARGE")


def _int(value, name):
    # bool is an int in Python; a float that happens to be whole is still a float.
    if type(value) is not int:
        raise TypeError(f"{name} must be an int of paise or units, not {type(value).__name__}")
    return value


def rhu(a, b):
    """a / b rounded half-up, for a >= 0 and b > 0, in integer arithmetic."""
    if _int(a, "a") < 0 or _int(b, "b") <= 0:
        raise ValueError("rhu needs a >= 0 and b > 0")
    return (2 * a + b) // (2 * b)


def allocate(amount, weights):
    """Spread amount over weights by largest remainder. The shares add up to amount exactly, and
    none is more than its proportional share rounded up. Ties go to the lower index."""
    _int(amount, "amount")
    total = sum(_int(weight, "weight") for weight in weights)
    if amount < 0 or any(weight < 0 for weight in weights):
        raise ValueError("allocate needs a non-negative amount and non-negative weights")
    if amount == 0:
        return [0] * len(weights)
    if total == 0:
        raise ValueError("nothing to allocate over")
    shares = [amount * weight // total for weight in weights]
    leftover = amount - sum(shares)
    by_remainder = sorted(range(len(weights)), key=lambda index: (-(amount * weights[index] % total), index))
    for index in by_remainder[:leftover]:
        shares[index] += 1
    return shares


@dataclass(frozen=True)
class Line:
    """One order line with billable units. key identifies it to the caller (the order_line ID)."""
    line_no: int
    key: object
    unit_price_paise: int
    quantity: int      # units ordered minus units cancelled; at least 1
    rate_bp: int       # the tax category's total GST rate, in basis points
    hsn_sac: str


@dataclass(frozen=True)
class Adjustment:
    """One active visit_adjustment. line_key is the Line.key of a line kind, else None."""
    kind: str
    line_key: object = None
    method: str | None = None      # PERCENT or FIXED, for the two discounts
    value_bp: int | None = None
    value_paise: int | None = None
    units: int | None = None       # COMPLIMENTARY
    ref: object = None             # the caller's own handle (the visit_adjustment ID)


@dataclass(frozen=True)
class Settings:
    prices_include_tax: bool
    round_to_rupee: bool


@dataclass(frozen=True)
class Seller:
    registration_type: str         # REGULAR, COMPOSITION or UNREGISTERED
    uses_utgst: bool


@dataclass(frozen=True)
class LineFigures:
    line_no: int
    key: object
    unit_price_paise: int
    quantity: int
    complimentary_qty: int
    tax_rate_bp: int               # the effective rate: 0 unless the seller is REGULAR
    hsn_sac: str
    gross_paise: int
    line_discount_paise: int       # complimentary value plus line discount
    bill_discount_share_paise: int
    net_paise: int


@dataclass(frozen=True)
class GroupFigures:
    rate_bp: int
    hsn_sac: str
    base_paise: int
    service_charge_share_paise: int
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    utgst_paise: int


@dataclass(frozen=True)
class AppliedAdjustment:
    adjustment: Adjustment
    amount_paise: int


@dataclass(frozen=True)
class BillFigures:
    calc_version: int
    prices_include_tax: bool       # as applied: always False for a seller that is not REGULAR
    round_to_rupee: bool
    lines: tuple
    groups: tuple
    adjustments: tuple
    gross_paise: int
    line_discount_paise: int
    bill_discount_paise: int
    net_paise: int
    service_charge_paise: int
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    utgst_paise: int
    round_off_paise: int
    total_paise: int


def _discount(base, adjustment):
    """A PERCENT or FIXED discount on base paise, never more than base."""
    if adjustment.method == "PERCENT":
        if not 1 <= _int(adjustment.value_bp, "value_bp") <= 10000:
            raise ValueError("a percent discount is 1 to 10000 basis points")
        return rhu(base * adjustment.value_bp, 10000)
    if adjustment.method == "FIXED":
        if _int(adjustment.value_paise, "value_paise") < 1:
            raise ValueError("a fixed discount is at least one paisa")
        return min(adjustment.value_paise, base)
    raise ValueError(f"unknown discount method {adjustment.method!r}")


def _one(adjustments, kind, line_key=None):
    found = [entry for entry in adjustments if entry.kind == kind and entry.line_key == line_key]
    if len(found) > 1:
        raise ValueError(f"more than one {kind} for the same target")
    return found[0] if found else None


def compute(lines, adjustments, settings, seller):
    """The figures of a bill. lines: Line objects with quantity >= 1, any order (they are taken in
    line_no order). adjustments: the visit's active Adjustment objects. Raises ValueError on input
    that the database constraints would never let through, TypeError on a non-int amount."""
    lines = sorted(lines, key=lambda line: line.line_no)
    if not lines:
        raise ValueError("a bill needs at least one line")
    if len({line.line_no for line in lines}) != len(lines) or len({line.key for line in lines}) != len(lines):
        raise ValueError("line numbers and keys must be unique")
    regular = seller.registration_type == "REGULAR"
    inclusive = bool(settings.prices_include_tax) and regular
    keys = {line.key for line in lines}
    for entry in adjustments:
        if entry.kind not in KINDS:
            raise ValueError(f"unknown adjustment kind {entry.kind!r}")
        if (entry.kind in ("LINE_DISCOUNT", "COMPLIMENTARY")) != (entry.line_key is not None):
            raise ValueError(f"{entry.kind} has the wrong target")
    # An adjustment of a line that is no longer billable (every unit cancelled) applies to nothing.
    adjustments = [entry for entry in adjustments if entry.line_key is None or entry.line_key in keys]
    applied = []

    # Steps 1 and 2: each line by itself.
    after, staged = [], []
    for line in lines:
        price, quantity = _int(line.unit_price_paise, "unit_price_paise"), _int(line.quantity, "quantity")
        rate = _int(line.rate_bp, "rate_bp")
        if price < 0 or quantity < 1 or rate < 0 or rate % 2:
            raise ValueError("a line needs a price >= 0, a quantity >= 1 and an even rate >= 0")
        gross = price * quantity
        free = _one(adjustments, "COMPLIMENTARY", line.key)
        free_units = min(_int(free.units, "units"), quantity) if free else 0
        if free and free.units < 1:
            raise ValueError("complimentary units start at 1")
        comp = price * free_units
        if free:
            applied.append(AppliedAdjustment(free, comp))
        discount = _one(adjustments, "LINE_DISCOUNT", line.key)
        off = _discount(gross - comp, discount) if discount else 0
        if discount:
            applied.append(AppliedAdjustment(discount, off))
        after.append(gross - comp - off)
        staged.append((line, gross, free_units, comp + off, rate if regular else 0))

    # Step 3: the bill discount, shared out over the lines.
    subtotal = sum(after)
    bill_discount = _one(adjustments, "BILL_DISCOUNT")
    discount_total = _discount(subtotal, bill_discount) if bill_discount else 0
    if bill_discount:
        applied.append(AppliedAdjustment(bill_discount, discount_total))
    shares = allocate(discount_total, after)
    line_figures = tuple(
        LineFigures(line.line_no, line.key, line.unit_price_paise, line.quantity, free_units, rate, line.hsn_sac,
                    gross, line_off, share, value - share)
        for (line, gross, free_units, line_off, rate), value, share in zip(staged, after, shares))
    net = sum(line.net_paise for line in line_figures)

    # Step 4: the service charge, shared out over the rate groups.
    charge = _one(adjustments, "SERVICE_CHARGE")
    if charge and not 1 <= _int(charge.value_bp, "value_bp") <= 2000:
        raise ValueError("a service charge is 1 to 2000 basis points")
    service_charge = rhu(net * charge.value_bp, 10000) if charge else 0
    if charge:
        applied.append(AppliedAdjustment(charge, service_charge))
    group_keys = sorted({(line.tax_rate_bp, line.hsn_sac) for line in line_figures})
    group_net = [sum(line.net_paise for line in line_figures if (line.tax_rate_bp, line.hsn_sac) == key)
                 for key in group_keys]
    charge_shares = allocate(service_charge, group_net)

    # Steps 5 and 6: tax per rate group, each half rounded by itself.
    groups = []
    for (rate, hsn_sac), lines_net, charge_share in zip(group_keys, group_net, charge_shares):
        base = lines_net + charge_share
        half = rate // 2
        if inclusive:
            tax = rhu(base * half, 10000 + rate)
            taxable = base - 2 * tax
        else:
            taxable = base
            tax = rhu(taxable * half, 10000)
        groups.append(GroupFigures(rate, hsn_sac, base, charge_share, taxable, tax,
                                   0 if seller.uses_utgst else tax, tax if seller.uses_utgst else 0))

    # Steps 7 and 8.
    taxable = sum(group.taxable_paise for group in groups)
    cgst = sum(group.cgst_paise for group in groups)
    before_rounding = taxable + 2 * cgst
    total = (before_rounding + 50) // 100 * 100 if settings.round_to_rupee else before_rounding
    return BillFigures(
        calc_version=CALC_VERSION, prices_include_tax=inclusive, round_to_rupee=bool(settings.round_to_rupee),
        lines=line_figures, groups=tuple(groups), adjustments=tuple(applied),
        gross_paise=sum(line.gross_paise for line in line_figures),
        line_discount_paise=sum(line.line_discount_paise for line in line_figures),
        bill_discount_paise=discount_total, net_paise=net, service_charge_paise=service_charge,
        taxable_paise=taxable, cgst_paise=cgst,
        sgst_paise=sum(group.sgst_paise for group in groups), utgst_paise=sum(group.utgst_paise for group in groups),
        round_off_paise=total - before_rounding, total_paise=total)
```

Three decisions the spec leaves to the code, each with a test above: a seller that is not `REGULAR` is computed with rate 0 and `prices_include_tax` reported as `False` (the listed price is the price); complimentary units beyond what is still billable are clamped; an adjustment of a line whose units were all cancelled applies to nothing.

- [ ] **Step 5: Run**

Run: `uv run pytest tests/test_tax.py -q`
Expected: `18 passed` (the property test runs 400 generated bills; a few seconds).

Run: `uv run pytest -q`
Expected: every test passes.

Checked while writing this plan: this module and all 18 tests were executed (hypothesis 6.170.24, Python 3.14) and pass. If a property fails on your machine, hypothesis prints the smallest bill that breaks it: that is a real counter-example, fix `compute`, never the property.

- [ ] **Step 6: Commit**

```bash
git add api/billing/tax.py tests/test_tax.py pyproject.toml uv.lock requirements.txt
git commit -m "feat(billing): one integer function for every bill figure, with the spec's examples and property tests"
```

---

### Task 3: Tax categories, legal profile and billing settings in the database

Three tables say what an outlet's bills are made from. Nothing reads them yet, and every existing outlet gets a settings row in `EXTERNAL` mode, so nothing changes for anyone.

**Privileges of the API role (`dinebridge_app`).** Migration 008 grants it full DML on every new table; this migration takes back what the API must not do.

| Table | May | Enforced by |
|---|---|---|
| `tax_category` | `SELECT`, `INSERT`, `UPDATE (name, active, updated_at)` | `REVOKE UPDATE, DELETE`, a column grant, and the trigger `tax_category_immutable` (fires for the owner too) |
| `outlet_legal_profile` | `SELECT`, `INSERT`, `UPDATE` | `REVOKE DELETE`; row constraints (GSTIN check character, state, PAN, FSSAI, pincode) |
| `outlet_billing_settings` | `SELECT`, `INSERT`, `UPDATE` | `REVOKE DELETE`; row constraints; trigger: no `DINEBRIDGE` mode without a legal profile |

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| Every tenant, existing and new, has `GST5` and `GST18` | `test_every_tenant_starts_with_the_two_restaurant_rates` |
| A category's rate, code and HSN/SAC never change; rows are never deleted; privileges are exactly the three columns | `test_a_tax_category_can_be_renamed_or_retired_but_its_rate_code_and_sac_never_change` |
| A dish cannot point at another tenant's category | `test_an_item_can_only_point_at_a_tax_category_of_its_own_tenant` |
| Every outlet, existing and new, has a settings row with the spec's defaults, mode `EXTERNAL` | `test_every_outlet_has_billing_settings_and_starts_in_external_mode` |
| `DINEBRIDGE` needs a legal profile and a default category | `test_dinebridge_mode_needs_a_legal_profile_and_a_default_tax_category` |
| The profile refuses a GSTIN with a wrong check character, of another state, or not containing the PAN; a registered seller without one; an unregistered seller with one | `test_the_legal_profile_refuses_numbers_that_cannot_be_right` |
| The business date is the outlet's local date moved back by `day_start` | `test_the_business_date_follows_the_outlets_clock_and_its_day_start` |
| All three tables have row-level security and a policy; another tenant sees no row | `test_every_table_is_protected`, `test_rows_of_another_tenant_are_invisible` |

Settled while writing this plan (the spec is updated to match): the profile stores `serves_alcohol`, the owner's answer to the alcohol question, so the instruction stays on the screen; the two triggers that create rows (`seed_tax_categories`, `create_outlet_billing_settings`) are `SECURITY DEFINER`, so the rows are written whoever creates the tenant or outlet and whatever context is set.

**Files:**
- Create: `db/migrations/022_billing_config.sql`, `tests/billing.py`, `tests/test_billing_schema.py`
- Modify: `tests/test_isolation.py`

- [ ] **Step 1: Test helpers**

`tests/billing.py` (later tasks append to it):

```python
"""Billing helpers for tests. Like tests/factory.py, every helper sets the context it needs."""
from django.test import Client

from api import staff
from api.db import all_rows, execute, one
from tests.factory import scan_and_order, set_ctx

GSTIN = "29ABCDE1234F1ZW"   # Karnataka (29); the check character is right
FSSAI = "12345678901234"


def insert(table, row, returning="id"):
    """INSERT one row given as {column: value}. Column names come from the test, never from input."""
    columns = ", ".join(row)
    return one(f"INSERT INTO {table}({columns}) VALUES ({', '.join(['%s'] * len(row))}) RETURNING {returning}",
               list(row.values()))


def privileges(table):
    """What the API role may do to a table: {privilege: bool} for the four kinds of DML."""
    return {name: one("SELECT has_table_privilege(current_user, %s, %s) AS ok", [table, name])["ok"]
            for name in ("SELECT", "INSERT", "UPDATE", "DELETE")}


def updatable_columns(table):
    """The columns the API role may UPDATE, whether through a table grant or a column grant."""
    return {row["attname"] for row in all_rows(
        """SELECT a.attname FROM pg_attribute a
           WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
             AND has_column_privilege(current_user, a.attrelid, a.attnum, 'UPDATE')""", [table])}


def category(r, code="GST5"):
    set_ctx(r.tenant_id, r.owner_id)
    return one("SELECT id FROM tax_category WHERE tenant_id = %s AND code = %s", [r.tenant_id, code])["id"]


def profile_row(r, registration_type="REGULAR", **overrides):
    """The outlet's legal profile, written by SQL: a Bengaluru restaurant unless overridden."""
    set_ctx(r.tenant_id, r.owner_id)
    row = {"outlet_id": r.outlet_id, "tenant_id": r.tenant_id, "registration_type": registration_type,
           "legal_name": "Smoke Foods Private Limited", "trade_name": "Smoke Kitchen",
           "gstin": None if registration_type == "UNREGISTERED" else GSTIN, "pan": "ABCDE1234F",
           "fssai_number": FSSAI, "address_line1": "12 MG Road", "city": "Bengaluru", "state_code": "29",
           "pincode": "560001", "updated_by_id": r.owner_id, **overrides}
    insert("outlet_legal_profile", row, returning="outlet_id")


def enable_billing(r, registration_type="REGULAR", profile=None, **settings):
    """Put the outlet in DINEBRIDGE mode: a legal profile, GST5 as the default category, and any
    outlet_billing_settings columns given as keyword arguments."""
    profile_row(r, registration_type, **(profile or {}))
    values = {"billing_mode": "DINEBRIDGE", "default_tax_category_id": category(r), **settings}
    assignments = ", ".join(f"{column} = %s" for column in values)
    execute(f"UPDATE outlet_billing_settings SET {assignments} WHERE outlet_id = %s", [*values.values(), r.outlet_id])


def served_visit(r, qr_raw=None, key="bill-order"):
    """A visit ready to be billed: one order of 2 x Biryani at 299.00, every unit served, the
    visit in CHECKOUT. Returns the order as the guest API returned it (id, visit_id, lines)."""
    order = scan_and_order(Client(), r, key=key, qr_raw=qr_raw)
    set_ctx(r.tenant_id, r.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], r.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], r.owner_id)
    return order
```

- [ ] **Step 2: Write the failing tests**

`tests/test_billing_schema.py` (Tasks 4 and 5 append to it; a few of its imports are first used there):

```python
"""The billing tables themselves: constraints, triggers, privileges and policies, by SQL alone.
What the API does with them is tested in the suites of the later tasks."""
import logging

import pytest
from django.db import DatabaseError, transaction
from django.test import Client
from psycopg.types.json import Jsonb

from api import staff
from api.db import all_rows, execute, one
from api.errors import exception_handler
from tests import billing
from tests.factory import make_staff, scan_and_order, set_ctx, sibling_outlet

READ_WRITE_NO_DELETE = {"SELECT": True, "INSERT": True, "UPDATE": True, "DELETE": False}
INSERT_ONLY = {"SELECT": True, "INSERT": True, "UPDATE": False, "DELETE": False}


def refused(statement, params=()):
    """The statement fails, and the test's transaction survives it."""
    with pytest.raises(DatabaseError), transaction.atomic():
        execute(statement, params)


# --- tax categories, legal profile, billing settings (migration 022) ---------------------------

def test_every_tenant_starts_with_the_two_restaurant_rates(alpha):
    set_ctx(alpha.tenant_id)
    rows = all_rows("SELECT code, name, rate_bp, hsn_sac, active FROM tax_category ORDER BY rate_bp")
    assert rows == [
        {"code": "GST5", "name": "Restaurant service 5%", "rate_bp": 500, "hsn_sac": "996331", "active": True},
        {"code": "GST18", "name": "Restaurant service 18% (specified premises)", "rate_bp": 1800,
         "hsn_sac": "996331", "active": True}]


def test_a_tax_category_can_be_renamed_or_retired_but_its_rate_code_and_sac_never_change(alpha):
    category_id = billing.category(alpha)
    assert billing.privileges("tax_category") == INSERT_ONLY  # no table-wide UPDATE: three columns only
    assert billing.updatable_columns("tax_category") == {"name", "active", "updated_at"}
    assert execute("UPDATE tax_category SET name = 'Food 5%%', active = false, updated_at = now() WHERE id = %s",
                   [category_id]) == 1
    for assignment in ("rate_bp = 1200", "code = 'GST12'", "hsn_sac = '9963'", "tenant_id = gen_random_uuid()"):
        refused(f"UPDATE tax_category SET {assignment} WHERE id = %s", [category_id])
    refused("DELETE FROM tax_category WHERE id = %s", [category_id])
    refused("""INSERT INTO tax_category(tenant_id, code, name, rate_bp, hsn_sac)
               VALUES (%s, 'ODD', 'Odd rate', 501, '996331')""", [alpha.tenant_id])
    refused("""INSERT INTO tax_category(tenant_id, code, name, rate_bp, hsn_sac)
               VALUES (%s, 'GST5', 'Twice', 500, '996331')""", [alpha.tenant_id])
    # The trigger, not only the missing privilege, protects the columns: it is there and enabled.
    assert one("""SELECT tgenabled FROM pg_trigger WHERE tgrelid = 'tax_category'::regclass
                  AND tgname = 'tax_category_immutable'""")["tgenabled"] == "O"


def test_an_item_can_only_point_at_a_tax_category_of_its_own_tenant(alpha, beta):
    theirs = billing.category(beta, "GST18")
    ours = billing.category(alpha, "GST18")
    assert execute("UPDATE menu_item SET tax_category_id = %s WHERE id = %s", [ours, alpha.item_id]) == 1
    refused("UPDATE menu_item SET tax_category_id = %s WHERE id = %s", [theirs, alpha.item_id])


def test_every_outlet_has_billing_settings_and_starts_in_external_mode(alpha):
    second = sibling_outlet(alpha)
    set_ctx(alpha.tenant_id)
    rows = all_rows("""SELECT outlet_id, billing_mode, prices_include_tax, default_tax_category_id, round_to_rupee,
                              service_charge_enabled, service_charge_bp, tip_enabled, cashier_discount_limit_bp,
                              invoice_prefix, credit_note_prefix, default_bill_template, share_link_days,
                              day_start::text AS day_start, version
                       FROM outlet_billing_settings""")
    assert {row["outlet_id"] for row in rows} == {alpha.outlet_id, second.outlet_id}
    for row in rows:
        row.pop("outlet_id")
        assert row == {"billing_mode": "EXTERNAL", "prices_include_tax": False, "default_tax_category_id": None,
                       "round_to_rupee": True, "service_charge_enabled": False, "service_charge_bp": 0,
                       "tip_enabled": True, "cashier_discount_limit_bp": 0, "invoice_prefix": "INV",
                       "credit_note_prefix": "CRN", "default_bill_template": "THERMAL_80",
                       "share_link_days": 30, "day_start": "00:00:00", "version": 1}
    assert billing.privileges("outlet_billing_settings") == READ_WRITE_NO_DELETE
    assert billing.privileges("outlet_legal_profile") == READ_WRITE_NO_DELETE


def test_dinebridge_mode_needs_a_legal_profile_and_a_default_tax_category(alpha):
    set_ctx(alpha.tenant_id, alpha.owner_id)
    switch = "UPDATE outlet_billing_settings SET billing_mode = 'DINEBRIDGE', default_tax_category_id = %s WHERE outlet_id = %s"
    refused(switch, [billing.category(alpha), alpha.outlet_id])           # no profile
    billing.profile_row(alpha)
    refused(switch, [None, alpha.outlet_id])                              # no default category
    assert execute(switch, [billing.category(alpha), alpha.outlet_id]) == 1
    for assignment in ("invoice_prefix = 'inv'", "invoice_prefix = 'TOOLONG'", "credit_note_prefix = 'INV'",
                       "service_charge_enabled = true", "service_charge_bp = 2001", "share_link_days = 0",
                       "cashier_discount_limit_bp = 10001", "default_bill_template = 'A5'"):
        refused(f"UPDATE outlet_billing_settings SET {assignment} WHERE outlet_id = %s", [alpha.outlet_id])


def test_the_legal_profile_refuses_numbers_that_cannot_be_right(alpha):
    for overrides in (
        {"gstin": "29ABCDE1234F1ZX"},                                  # wrong check character
        {"state_code": "27"},                                          # GSTIN of another state
        {"pan": "ABCDE1234G"},                                         # PAN is not inside the GSTIN
        {"gstin": None},                                               # REGULAR without a GSTIN
        {"fssai_number": "1234567890123"},                             # 13 digits
        {"pincode": "056001"},
        {"state_code": "99"},
        {"legal_name": "  "},
        {"certificates": Jsonb([{"label": "x", "number": "1"}] * 7)},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            billing.profile_row(alpha, **overrides)
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.profile_row(alpha, "UNREGISTERED", gstin=billing.GSTIN)  # unregistered sellers have none
    billing.profile_row(alpha, "COMPOSITION")
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.profile_row(alpha)                                       # one profile per outlet


def test_the_business_date_follows_the_outlets_clock_and_its_day_start(alpha):
    set_ctx(alpha.tenant_id, alpha.owner_id)
    late = "2026-03-31 20:00+00"   # 01:30 on 1 April in Asia/Kolkata

    def day():
        return str(one("SELECT outlet_business_date(%s, %s::timestamptz) AS day", [alpha.outlet_id, late])["day"])

    assert day() == "2026-04-01"
    execute("UPDATE outlet_billing_settings SET day_start = '04:00' WHERE outlet_id = %s", [alpha.outlet_id])
    assert day() == "2026-03-31"   # still last night's service
```

In `tests/test_isolation.py`:

1. Add the import `from tests import billing` below `from api.errors import DomainError`.
2. Replace `TENANT_TABLES` with (three names added):

```python
TENANT_TABLES = (
    "audit_event", "brand", "browser_access", "closure_record", "delivery_task", "dining_table", "dining_visit",
    "domain_event", "domain_mapping", "floor_duty", "item_variant", "line_modifier", "line_progress_event",
    "media_asset", "menu_category", "menu_item", "menu_item_image", "modifier_group", "modifier_option",
    "order_line", "orders", "outlet", "outlet_billing_settings", "outlet_brand_override", "outlet_event_mutex",
    "outlet_legal_profile", "outlet_modifier", "outlet_offering", "service_request", "staff_membership",
    "tax_category",
)
```

3. In `_seed_every_tenant_table`, add below the `INSERT INTO floor_duty` statement:

```python
    # tax_category and outlet_billing_settings get their rows from triggers; the profile is written here.
    billing.profile_row(r)
```

- [ ] **Step 3: Run to confirm failure**

Run: `uv run pytest tests/test_billing_schema.py tests/test_isolation.py -q`
Expected: the seven tests of `tests/test_billing_schema.py` fail with `relation "tax_category" does not exist` (or `outlet_billing_settings`, `outlet_legal_profile`); `test_rows_of_another_tenant_are_invisible` fails in the seed for the same reason.

- [ ] **Step 4: The migration**

`db/migrations/022_billing_config.sql`:

```sql
BEGIN;
-- DDL on menu_item, tenant and outlet: give up rather than queue behind a long transaction.
SET LOCAL lock_timeout = '5s';

-- A GST rate with its HSN/SAC code. Tenant-level, so brand-level menu items can point at one.
-- code, rate_bp and hsn_sac never change: a rate change in law is a new category, which keeps
-- every bill_line.tax_category_id meaningful for good.
CREATE TABLE tax_category (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenant(id) ON DELETE RESTRICT,
  code text NOT NULL CHECK (code ~ '^[A-Z0-9_]{2,20}$'),
  name text NOT NULL CHECK (length(btrim(name)) > 0 AND length(name) <= 120),
  -- The total GST rate in basis points (500 = 5%). Even, so each half is a whole number.
  rate_bp integer NOT NULL CHECK (rate_bp BETWEEN 0 AND 4000 AND rate_bp % 2 = 0),
  hsn_sac text NOT NULL CHECK (hsn_sac ~ '^[0-9]{4,8}$'),
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, code)
);

CREATE FUNCTION tax_category_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'tax_category rows are never deleted';
  END IF;
  IF (NEW.id, NEW.tenant_id, NEW.code, NEW.rate_bp, NEW.hsn_sac, NEW.created_at)
     IS DISTINCT FROM (OLD.id, OLD.tenant_id, OLD.code, OLD.rate_bp, OLD.hsn_sac, OLD.created_at) THEN
    RAISE EXCEPTION 'tax_category: code, rate and HSN/SAC never change; create a new category';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER tax_category_immutable BEFORE UPDATE OR DELETE ON tax_category
FOR EACH ROW EXECUTE FUNCTION tax_category_guard();

ALTER TABLE tax_category ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tax_category
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
-- Migration 008 gives the API role full DML on every new table.
REVOKE UPDATE, DELETE ON tax_category FROM dinebridge_app;
GRANT UPDATE (name, active, updated_at) ON tax_category TO dinebridge_app;

-- Every tenant starts with the two restaurant-service rates. SECURITY DEFINER: the rows must be
-- written whoever creates the tenant and whatever context is set at that moment.
CREATE FUNCTION seed_tax_categories() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  INSERT INTO tax_category(tenant_id, code, name, rate_bp, hsn_sac) VALUES
    (NEW.id, 'GST5', 'Restaurant service 5%', 500, '996331'),
    (NEW.id, 'GST18', 'Restaurant service 18% (specified premises)', 1800, '996331');
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION seed_tax_categories() FROM PUBLIC;
CREATE TRIGGER tenant_seed_tax_categories AFTER INSERT ON tenant
FOR EACH ROW EXECUTE FUNCTION seed_tax_categories();

INSERT INTO tax_category(tenant_id, code, name, rate_bp, hsn_sac)
SELECT t.id, seed.code, seed.name, seed.rate_bp, '996331'
FROM tenant t CROSS JOIN (VALUES
  ('GST5', 'Restaurant service 5%', 500),
  ('GST18', 'Restaurant service 18% (specified premises)', 1800)) AS seed(code, name, rate_bp);

-- NULL: the outlet's default category, which is right for almost every dish.
ALTER TABLE menu_item
  ADD COLUMN tax_category_id uuid,
  ADD CONSTRAINT menu_item_tax_category_fkey FOREIGN KEY (tenant_id, tax_category_id)
    REFERENCES tax_category(tenant_id, id) ON DELETE RESTRICT;

-- Who the seller is, per outlet. Nothing is inherited at read time: a change to one outlet can
-- never alter the bills of another legal entity. Issued bills carry their own frozen copy.
CREATE TABLE outlet_legal_profile (
  outlet_id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL,
  registration_type text NOT NULL CHECK (registration_type IN ('REGULAR','COMPOSITION','UNREGISTERED')),
  legal_name text NOT NULL CHECK (length(btrim(legal_name)) > 0 AND length(legal_name) <= 200),
  trade_name text NOT NULL CHECK (length(btrim(trade_name)) > 0 AND length(trade_name) <= 200),
  gstin text,
  pan text CHECK (pan ~ '^[A-Z]{5}[0-9]{4}[A-Z]$'),
  fssai_number text NOT NULL CHECK (fssai_number ~ '^[0-9]{14}$'),
  address_line1 text NOT NULL CHECK (length(btrim(address_line1)) > 0 AND length(address_line1) <= 200),
  address_line2 text NOT NULL DEFAULT '' CHECK (length(address_line2) <= 200),
  city text NOT NULL CHECK (length(btrim(city)) > 0 AND length(city) <= 100),
  state_code char(2) NOT NULL REFERENCES gst_state(code) ON DELETE RESTRICT,
  pincode text NOT NULL CHECK (pincode ~ '^[1-9][0-9]{5}$'),
  phone text NOT NULL DEFAULT '' CHECK (length(phone) <= 40),
  email text NOT NULL DEFAULT '' CHECK (length(email) <= 254),
  certificates jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(certificates) = 'array' AND jsonb_array_length(certificates) <= 6),
  bill_header text NOT NULL DEFAULT '' CHECK (length(bill_header) <= 300),
  bill_footer text NOT NULL DEFAULT '' CHECK (length(bill_footer) <= 300),
  bill_logo_asset_id uuid,
  serves_alcohol boolean NOT NULL DEFAULT false,
  version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  updated_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  UNIQUE (tenant_id, outlet_id),
  CONSTRAINT outlet_legal_profile_gstin_registration_check
    CHECK ((gstin IS NULL) = (registration_type = 'UNREGISTERED')),
  CONSTRAINT outlet_legal_profile_gstin_valid_check CHECK (gstin IS NULL OR gstin_valid(gstin)),
  CONSTRAINT outlet_legal_profile_gstin_state_check CHECK (gstin IS NULL OR left(gstin, 2) = state_code::text),
  CONSTRAINT outlet_legal_profile_gstin_pan_check
    CHECK (gstin IS NULL OR pan IS NULL OR substr(gstin, 3, 10) = pan),
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, bill_logo_asset_id) REFERENCES media_asset(tenant_id, id) ON DELETE RESTRICT
);
ALTER TABLE outlet_legal_profile ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON outlet_legal_profile
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
REVOKE DELETE ON outlet_legal_profile FROM dinebridge_app;

-- How an outlet bills. One row per outlet, always: created with the outlet (below).
CREATE TABLE outlet_billing_settings (
  outlet_id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL,
  -- EXTERNAL: the restaurant's own POS issues the bill and staff attest to it (closure_record).
  -- DINEBRIDGE: this system issues the bill.
  billing_mode text NOT NULL DEFAULT 'EXTERNAL' CHECK (billing_mode IN ('EXTERNAL','DINEBRIDGE')),
  prices_include_tax boolean NOT NULL DEFAULT false,
  default_tax_category_id uuid,
  round_to_rupee boolean NOT NULL DEFAULT true,
  service_charge_enabled boolean NOT NULL DEFAULT false,
  service_charge_bp integer NOT NULL DEFAULT 0 CHECK (service_charge_bp BETWEEN 0 AND 2000),
  tip_enabled boolean NOT NULL DEFAULT true,
  cashier_discount_limit_bp integer NOT NULL DEFAULT 0 CHECK (cashier_discount_limit_bp BETWEEN 0 AND 10000),
  invoice_prefix text NOT NULL DEFAULT 'INV' CHECK (invoice_prefix ~ '^[A-Z0-9]{1,4}$'),
  credit_note_prefix text NOT NULL DEFAULT 'CRN' CHECK (credit_note_prefix ~ '^[A-Z0-9]{1,4}$'),
  einvoice_applicable boolean NOT NULL DEFAULT false,
  default_bill_template text NOT NULL DEFAULT 'THERMAL_80' CHECK (default_bill_template IN ('A4','THERMAL_80')),
  share_link_days integer NOT NULL DEFAULT 30 CHECK (share_link_days BETWEEN 1 AND 90),
  -- When the business day starts: a bill at 01:30 belongs to the day before if this is 04:00.
  day_start time NOT NULL DEFAULT '00:00',
  version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
  updated_at timestamptz NOT NULL DEFAULT now(),
  updated_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  UNIQUE (tenant_id, outlet_id),
  CONSTRAINT outlet_billing_settings_default_category_check
    CHECK (billing_mode = 'EXTERNAL' OR default_tax_category_id IS NOT NULL),
  CONSTRAINT outlet_billing_settings_service_charge_check
    CHECK (NOT service_charge_enabled OR service_charge_bp > 0),
  CONSTRAINT outlet_billing_settings_prefix_check CHECK (credit_note_prefix <> invoice_prefix),
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, default_tax_category_id) REFERENCES tax_category(tenant_id, id) ON DELETE RESTRICT
);

-- DineBridge may issue bills only for an outlet that has said who the seller is.
CREATE FUNCTION outlet_billing_settings_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.billing_mode = 'DINEBRIDGE'
     AND NOT EXISTS (SELECT 1 FROM outlet_legal_profile p WHERE p.outlet_id = NEW.outlet_id) THEN
    RAISE EXCEPTION 'outlet % has no legal profile: billing_mode cannot be DINEBRIDGE', NEW.outlet_id
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER outlet_billing_settings_mode BEFORE INSERT OR UPDATE ON outlet_billing_settings
FOR EACH ROW EXECUTE FUNCTION outlet_billing_settings_guard();

ALTER TABLE outlet_billing_settings ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON outlet_billing_settings
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
REVOKE DELETE ON outlet_billing_settings FROM dinebridge_app;

-- Like outlet_event_mutex: every outlet has its row from the moment it exists.
CREATE FUNCTION create_outlet_billing_settings() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  INSERT INTO outlet_billing_settings(outlet_id, tenant_id) VALUES (NEW.id, NEW.tenant_id);
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION create_outlet_billing_settings() FROM PUBLIC;
CREATE TRIGGER outlet_billing_settings_insert AFTER INSERT ON outlet
FOR EACH ROW EXECUTE FUNCTION create_outlet_billing_settings();

-- Existing outlets keep working exactly as today: EXTERNAL.
INSERT INTO outlet_billing_settings(outlet_id, tenant_id) SELECT id, tenant_id FROM outlet;

-- The outlet's business date for a moment in time: the local date, moved back by day_start.
-- Stored on every bill, payment, tip and credit note so that day reports are range scans.
CREATE FUNCTION outlet_business_date(p_outlet uuid, p_at timestamptz) RETURNS date
LANGUAGE sql STABLE AS $$
  SELECT ((p_at AT TIME ZONE o.timezone) - s.day_start)::date
  FROM outlet o JOIN outlet_billing_settings s ON s.outlet_id = o.id
  WHERE o.id = p_outlet $$;

COMMENT ON COLUMN menu_item.tax_category_id IS 'NULL: the outlet default (outlet_billing_settings.default_tax_category_id). An explicit category applies at every outlet of the brand';
COMMENT ON COLUMN outlet_billing_settings.billing_mode IS 'EXTERNAL: the restaurant''s POS bills, staff attest (closure_record). DINEBRIDGE: this system issues the bill';

INSERT INTO schema_migration(version) VALUES ('022_billing_config');
COMMIT;
```

- [ ] **Step 5: Run**

Run: `uv run pytest tests/test_billing_schema.py tests/test_isolation.py -q`
Expected: every test passes (`tests/test_billing_schema.py`: 7 passed).

Run: `uv run pytest -q`
Expected: every test passes. The phase 1 to 3 suites create tenants and outlets in hundreds of tests; each now also gets two `tax_category` rows and one `outlet_billing_settings` row from the triggers, and none of them counts those tables.

Checked while writing this plan: the migration parses, including its four PL/pgSQL bodies and the SQL body of `outlet_business_date`; the date arithmetic of that function was run on the development database (`2026-03-31 20:00+00` with a `04:00` day start gives `2026-03-31`). **Unverified:** the migration has not been applied to any database. If `apply_migrations` fails, the message names the statement; if a phase 1 to 3 test fails, look for a place that inserts a `tenant` or `outlet` in a context where the trigger's insert is refused (there should be none: both trigger functions are `SECURITY DEFINER`).

- [ ] **Step 6: Commit**

```bash
git add db/migrations/022_billing_config.sql tests/billing.py tests/test_billing_schema.py tests/test_isolation.py
git commit -m "feat(billing): tax categories, the outlet's legal profile and billing settings"
```

---

### Task 4: Bill, payment and tip tables

The tables money lives in, with every rule that can be a constraint or a trigger written as one. No Python writes them yet: the tests build bills by SQL (`tests/billing.py::raw_bill`), which is also how later tasks prove that a wrong row cannot be written by any route, bug or hand.

**Privileges of the API role.** Migration 008 grants full DML on every new table; this migration revokes `UPDATE` and `DELETE` on all eleven and grants back single columns.

| Table | May | Enforced by |
|---|---|---|
| `bill_line`, `bill_tax_group`, `bill_adjustment`, `credit_note`, `payment`, `tip`, `tip_share` | `SELECT`, `INSERT` | `REVOKE UPDATE, DELETE`; the existing `reject_ledger_mutation()` as a `BEFORE UPDATE OR DELETE` trigger, which fires for the owner too |
| `bill` | `SELECT`, `INSERT`, `UPDATE (status, paid_at, voided_at, voided_by_id, void_reason)` | column grant; `bill_state` trigger: nothing else changes, and only `ISSUED → PAID` or `ISSUED → VOID` |
| `invoice_series` | `SELECT`, `INSERT`, `UPDATE (next_serial)` | column grant; `invoice_series_step` trigger: exactly `+ 1`, starts at 1 |
| `visit_adjustment` | `SELECT`, `INSERT`, `UPDATE (removed_at, removed_by_id)` | column grant; `visit_adjustment_change` trigger: removed once, and nothing changes while the visit has a bill in force |
| `bill_share_link` | `SELECT`, `INSERT`, `UPDATE (revoked_at)` | column grant; `bill_share_link_change` trigger: revoked once |

**Row-level security.** Reading a bill needs only the tenant (the guest at the table reads theirs through the API); writing any of these tables needs a signed-in member of the tenant, so a guest's request cannot write money even through a bug. `invoice_series`, `tip`, `tip_share` and `bill_share_link` are staff-only for reading too. (The spec asked for the standard `tenant_isolation` policy; this is stricter and the spec is updated.)

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| The privilege matrix above, from the catalog | `test_the_api_role_may_insert_into_the_billing_ledgers_and_nothing_more` |
| Every guard trigger exists and is enabled | `test_every_billing_table_has_its_guard_triggers_enabled` |
| A guest context reads a bill, cannot write one, and sees no tip, series or link | `test_a_bill_can_be_read_with_the_tenant_alone_but_written_only_by_staff` |
| Numbers: `INV/2627/000001`, at most 16 characters | `test_numbers_are_formatted_and_fit_sixteen_characters` |
| A series moves by one; a document takes only the number just allocated; a refused insert gives its number back; a reissue replaces the void bill before it | `test_a_series_moves_by_one_and_a_document_takes_only_the_number_just_allocated` |
| Two outlets with one GSTIN cannot share a prefix in a year; a new year starts at 1 | `test_two_outlets_with_one_gstin_cannot_share_a_prefix_in_a_year` |
| No statement of the API role alters an issued bill or any ledger row; `VOID` and `PAID` are final | `test_an_issued_bill_cannot_be_altered_by_any_statement_of_the_api_role`, `test_a_paid_bill_never_becomes_void_or_issued_again` |
| The row constraints of the spec, section 4 (thirteen wrong rows) | `test_bill_rows_must_be_internally_consistent` |
| Adjustment shapes; one active per target; removal only, once; frozen under a bill | `test_visit_adjustments_have_one_shape_per_kind_and_one_active_row_per_target`, `test_adjustments_are_frozen_while_the_visit_has_a_bill_in_force` |
| A payment is a receipt, a reversal (same bill and method, exact amount, once, with a reason) or a refund under its bill's credit note; no credit note on an unpaid bill | `test_a_payment_row_is_a_receipt_a_reversal_or_a_refund_and_says_which` |
| Tips are outside the bill; a share link is revoked once | `test_tips_live_outside_the_bill_and_a_share_link_is_revoked_once` |
| The columns and indexes phase 6's reports read (`business_date` on four tables; the covering indexes of the spec, section 11) | `test_the_columns_and_indexes_that_phase_6_reports_will_read_are_there` |
| All eleven tables: row-level security, a policy, invisible to another tenant | `test_every_table_is_protected`, `test_rows_of_another_tenant_are_invisible` |

Settled while writing this plan (the spec is updated): `bill` has `CHECK` constraints that a seller who is not `REGULAR` has `prices_include_tax = false` and that `replaces_bill_id` is set exactly on a reissue; a bill can only be inserted for a visit in `CHECKOUT`; `tip_share` carries `tenant_id` and `outlet_id` like every other table; a tip's `idempotency_key` may be 220 characters (Task 9 derives keys for tips that move with a corrected payment).

**Files:**
- Create: `db/migrations/023_billing_documents.sql`
- Modify: `tests/billing.py`, `tests/test_billing_schema.py`, `tests/test_isolation.py`

- [ ] **Step 1: Helpers that write bills by SQL**

Append to `tests/billing.py`:

```python
# --- rows written by SQL alone, for the tests of the tables themselves --------------------------
# 2 x 299.00 at 5%, prices before tax: 598.00 + 14.95 + 14.95 = 627.90, rounded to 628.00.
BASE = {"gross_paise": 59800, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 59800,
        "service_charge_paise": 0, "taxable_paise": 59800, "cgst_paise": 1495, "sgst_paise": 1495,
        "utgst_paise": 0, "round_off_paise": 10, "total_paise": 62800}
# The same with a fixed discount of 18.00: 580.00 + 14.50 + 14.50 = 609.00.
DISCOUNTED = {"gross_paise": 59800, "line_discount_paise": 0, "bill_discount_paise": 1800, "net_paise": 58000,
              "service_charge_paise": 0, "taxable_paise": 58000, "cgst_paise": 1450, "sgst_paise": 1450,
              "utgst_paise": 0, "round_off_paise": 0, "total_paise": 60900}


def next_number(r, doc_kind="BILL", prefix="INV", fy=2026, issuer_key=GSTIN):
    """Take the next serial of a series by SQL. Returns (series_id, serial, formatted number)."""
    key = [r.outlet_id, doc_kind, fy, issuer_key, prefix]
    execute("""INSERT INTO invoice_series(tenant_id, outlet_id, doc_kind, fy_start_year, issuer_key, prefix)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT ON CONSTRAINT invoice_series_outlet_key DO NOTHING""",
            [r.tenant_id, *key])
    series = one("""UPDATE invoice_series SET next_serial = next_serial + 1
                    WHERE outlet_id = %s AND doc_kind = %s AND fy_start_year = %s AND issuer_key = %s AND prefix = %s
                    RETURNING id, next_serial - 1 AS serial""", key)
    return series["id"], series["serial"], f"{prefix}/{fy % 100:02d}{(fy + 1) % 100:02d}/{series['serial']:06d}"


def raw_bill(r, visit_id, discount=False, **overrides):
    """A consistent ISSUED bill for the visit of served_visit(), written by SQL alone: one line,
    one tax group, and with discount=True one bill discount. Returns the bill ID.
    Never use it in a test that commits: its content_hash is not a real one."""
    from psycopg.types.json import Jsonb
    set_ctx(r.tenant_id, r.owner_id)
    scope = {"tenant_id": r.tenant_id, "outlet_id": r.outlet_id}
    line = one("""SELECT ol.id FROM order_line ol JOIN orders o ON o.id = ol.order_id
                  WHERE o.visit_id = %s AND ol.quantity > ol.cancelled_qty""", [visit_id])
    figures = DISCOUNTED if discount else BASE
    adjustment = None
    if discount:
        adjustment = insert("visit_adjustment", {
            **scope, "visit_id": visit_id, "kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 1800,
            "reason": "Regular guest", "created_by_id": r.owner_id}, returning="id, created_at")
    earlier = one("""SELECT count(*) AS n, (SELECT id FROM bill WHERE visit_id = %s
                                           ORDER BY sequence_in_visit DESC LIMIT 1) AS last
                     FROM bill WHERE visit_id = %s""", [visit_id, visit_id])
    series_id, serial, number = next_number(r)
    moment = one("SELECT now() AS at, outlet_business_date(%s, now()) AS day", [r.outlet_id])
    bill_id = insert("bill", {
        **scope, "visit_id": visit_id, "sequence_in_visit": earlier["n"] + 1, "replaces_bill_id": earlier["last"],
        "table_label": "T1", "document_type": "TAX_INVOICE", "series_id": series_id, "serial_no": serial,
        "invoice_number": number, "fy_start_year": 2026, "issuer_key": GSTIN, "issued_at": moment["at"],
        "issued_by_id": r.owner_id, "business_date": moment["day"], "seller_registration_type": "REGULAR",
        "seller_legal_name": "Smoke Foods Private Limited", "seller_trade_name": "Smoke Kitchen",
        "seller_gstin": GSTIN, "seller_fssai_number": FSSAI, "seller_state_code": "29", "uses_utgst": False,
        "seller_snapshot": Jsonb({}), "prices_include_tax": False, "round_to_rupee": True, "calc_version": 1,
        "template_version": 1, **figures, "content_hash": b"\x00" * 32, **overrides})["id"]
    insert("bill_line", {
        **scope, "bill_id": bill_id, "line_no": 1, "order_line_id": line["id"], "item_name": "Biryani",
        "variant_name": "Regular", "tax_category_id": category(r), "hsn_sac": "996331", "tax_rate_bp": 500,
        "unit_price_paise": 29900, "quantity": 2, "gross_paise": 59800, "line_discount_paise": 0,
        "bill_discount_share_paise": figures["bill_discount_paise"], "net_paise": figures["net_paise"]})
    insert("bill_tax_group", {
        **scope, "bill_id": bill_id, "rate_bp": 500, "hsn_sac": "996331", "base_paise": figures["taxable_paise"],
        "service_charge_share_paise": 0, "taxable_paise": figures["taxable_paise"],
        "cgst_paise": figures["cgst_paise"], "sgst_paise": figures["sgst_paise"], "utgst_paise": 0},
        returning="bill_id")
    if discount:
        insert("bill_adjustment", {
            **scope, "bill_id": bill_id, "kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 1800,
            "amount_paise": 1800, "reason": "Regular guest", "granted_by_id": r.owner_id,
            "granted_at": adjustment["created_at"], "visit_adjustment_id": adjustment["id"]})
    return bill_id


def raw_payment(r, bill_id, amount_paise, key="raw-payment-1", tender_no=1, **columns):
    set_ctx(r.tenant_id, r.owner_id)
    return insert("payment", {
        "tenant_id": r.tenant_id, "outlet_id": r.outlet_id, "bill_id": bill_id, "method": "CASH",
        "amount_paise": amount_paise, "received_by_id": r.owner_id,
        "business_date": one("SELECT outlet_business_date(%s, now()) AS day", [r.outlet_id])["day"],
        "idempotency_key": key, "tender_no": tender_no, **columns})["id"]


def raw_settled_bill(r, visit_id):
    """Every billing table gets a row, by SQL alone: a discounted bill, paid in cash with a tip,
    the visit closed, then a full credit note with its refund, and a share link. Returns the bill ID."""
    bill_id = raw_bill(r, visit_id, discount=True)
    scope = {"tenant_id": r.tenant_id, "outlet_id": r.outlet_id}
    day = one("SELECT outlet_business_date(%s, now()) AS day", [r.outlet_id])["day"]
    payment_id = raw_payment(r, bill_id, DISCOUNTED["total_paise"])
    tip_id = insert("tip", {**scope, "bill_id": bill_id, "amount_paise": 5000, "method": "CASH",
                            "payment_id": payment_id, "recorded_by_id": r.owner_id, "business_date": day,
                            "idempotency_key": "raw-tip-1"})["id"]
    insert("tip_share", {**scope, "tip_id": tip_id, "staff_user_id": r.owner_id, "amount_paise": 5000,
                         "basis": "SERVED_UNITS"}, returning="tip_id")
    execute("UPDATE bill SET status = 'PAID', paid_at = now() WHERE id = %s", [bill_id])
    execute("UPDATE dining_visit SET status = 'CLOSED', closed_at = now(), revision = revision + 1 WHERE id = %s",
            [visit_id])
    series_id, serial, number = next_number(r, doc_kind="CREDIT_NOTE", prefix="CRN")
    note_id = insert("credit_note", {
        **scope, "bill_id": bill_id, "series_id": series_id, "serial_no": serial, "credit_note_number": number,
        "fy_start_year": 2026, "issuer_key": GSTIN, "business_date": day, "issued_by_id": r.owner_id,
        "reason": "Guest was charged twice",
        **{name: DISCOUNTED[name] for name in ("taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise",
                                               "round_off_paise", "total_paise")}})["id"]
    raw_payment(r, bill_id, -DISCOUNTED["total_paise"], key="raw-refund-1", credit_note_id=note_id,
                reason="Guest was charged twice")
    execute("""INSERT INTO bill_share_link(tenant_id, outlet_id, bill_id, token_hash, created_by_id, expires_at)
               VALUES (%s, %s, %s, sha256(%s::bytea), %s, now() + interval '30 days')""",
            [r.tenant_id, r.outlet_id, bill_id, f"raw-share-{bill_id}".encode(), r.owner_id])
    return bill_id


def flush_constraints():
    """Run the deferred constraint triggers now, as a commit would. Raises if one fails."""
    execute("SET CONSTRAINTS ALL IMMEDIATE")
    execute("SET CONSTRAINTS ALL DEFERRED")


def violations(bill_id):
    """The names of the consistency checks a bill fails."""
    return {row["check_name"] for row in all_rows("SELECT check_name FROM billing_violations(%s)", [bill_id])}
```

`flush_constraints` and `violations` are used from Task 5 on.

- [ ] **Step 2: Write the failing tests**

Append to `tests/test_billing_schema.py`:

```python
# --- bills, payments, tips (migration 023) -----------------------------------------------------

LEDGERS = ("bill_line", "bill_tax_group", "bill_adjustment", "credit_note", "payment", "tip", "tip_share")
COLUMN_GRANTS = {"visit_adjustment": {"removed_at", "removed_by_id"},
                 "invoice_series": {"next_serial"},
                 "bill": {"status", "paid_at", "voided_at", "voided_by_id", "void_reason"},
                 "bill_share_link": {"revoked_at"}}
STAFF_ONLY = ("invoice_series", "tip", "tip_share", "bill_share_link")
VOID = "UPDATE bill SET status = 'VOID', voided_at = now(), voided_by_id = %s, void_reason = 'Wrong table' WHERE id = %s"


def billed(r, **kwargs):
    """A served visit in checkout and its raw bill. Returns (visit_id, bill_id)."""
    order = billing.served_visit(r)
    return order["visit_id"], billing.raw_bill(r, order["visit_id"], **kwargs)


def test_the_api_role_may_insert_into_the_billing_ledgers_and_nothing_more():
    for table in LEDGERS:
        assert billing.privileges(table) == INSERT_ONLY, table
        assert billing.updatable_columns(table) == set(), table
    for table, columns in COLUMN_GRANTS.items():
        assert billing.privileges(table) == INSERT_ONLY, table   # no table-wide UPDATE
        assert billing.updatable_columns(table) == columns, table


def test_every_billing_table_has_its_guard_triggers_enabled():
    """The triggers fire for every role, the owner included. Each must exist and be enabled."""
    found = {(row["relname"], row["tgname"]) for row in all_rows(
        """SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
           WHERE NOT t.tgisinternal AND t.tgenabled = 'O'""")}
    expected = {(table, f"{table}_append_only") for table in LEDGERS} | {
        ("bill", "bill_insert"), ("bill", "bill_number"), ("bill", "bill_state"),
        ("bill_line", "bill_line_insert"), ("bill_tax_group", "bill_tax_group_insert"),
        ("bill_adjustment", "bill_adjustment_insert"), ("credit_note", "credit_note_insert"),
        ("credit_note", "credit_note_number"), ("payment", "payment_insert"), ("tip", "tip_insert"),
        ("invoice_series", "invoice_series_step"), ("visit_adjustment", "visit_adjustment_change"),
        ("bill_share_link", "bill_share_link_change")}
    assert expected - found == set()


def test_a_bill_can_be_read_with_the_tenant_alone_but_written_only_by_staff(alpha):
    visit_id, bill_id = billed(alpha)
    billing.raw_payment(alpha, bill_id, 10000)
    set_ctx(alpha.tenant_id)   # a guest's request: the tenant, no staff member
    for table in ("bill", "bill_line", "bill_tax_group", "payment"):
        assert one(f"SELECT count(*) AS n FROM {table}")["n"] == 1, table
    for table in STAFF_ONLY:
        assert one(f"SELECT count(*) AS n FROM {table}")["n"] == 0, table
    assert execute(VOID, [alpha.owner_id, bill_id]) == 0                  # the update policy hides the row
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.insert("payment", {"tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "bill_id": bill_id,
                                   "method": "CASH", "amount_paise": 100, "received_by_id": alpha.owner_id,
                                   "business_date": "2026-12-02", "idempotency_key": "guest-payment",
                                   "tender_no": 1})
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM invoice_series")["n"] == 1


def test_numbers_are_formatted_and_fit_sixteen_characters():
    def number(*args):
        return one("SELECT format_document_number(%s, %s, %s) AS n", list(args))["n"]

    assert number("INV", 2026, 1) == "INV/2627/000001"
    assert number("ABCD", 2099, 999999) == "ABCD/9900/999999" and len(number("ABCD", 2099, 999999)) == 16
    assert number("A", 2009, 42) == "A/0910/000042"


def test_a_series_moves_by_one_and_a_document_takes_only_the_number_just_allocated(alpha):
    visit_id, bill_id = billed(alpha)
    series = one("SELECT id, next_serial FROM invoice_series")
    assert series["next_serial"] == 2
    assert one("SELECT invoice_number, serial_no FROM bill WHERE id = %s", [bill_id]) == {
        "invoice_number": "INV/2627/000001", "serial_no": 1}
    for assignment in ("next_serial = next_serial + 2", "next_serial = next_serial - 1", "next_serial = 1",
                       "prefix = 'XYZ'", "fy_start_year = 2027"):
        refused(f"UPDATE invoice_series SET {assignment} WHERE id = %s", [series["id"]])
    refused("DELETE FROM invoice_series WHERE id = %s", [series["id"]])
    refused("""INSERT INTO invoice_series(tenant_id, outlet_id, doc_kind, fy_start_year, issuer_key, prefix, next_serial)
               VALUES (%s, %s, 'BILL', 2027, %s, 'INV', 5)""", [alpha.tenant_id, alpha.outlet_id, billing.GSTIN])
    # A second bill for the visit is refused by the one-bill-in-force index; void the first one.
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.raw_bill(alpha, visit_id)
    execute(VOID, [alpha.owner_id, bill_id])
    for wrong in ({"serial_no": 5}, {"invoice_number": "INV/2627/000009"}, {"fy_start_year": 2027},
                  {"issuer_key": "27AAPFU0939F1ZV", "seller_gstin": "27AAPFU0939F1ZV"},
                  {"status": "PAID", "paid_at": "2026-12-02T10:00:00+00:00"}, {"sequence_in_visit": 3},
                  {"replaces_bill_id": None}):
        with pytest.raises(DatabaseError), transaction.atomic():
            billing.raw_bill(alpha, visit_id, **wrong)
    # A refused insert gives its number back: the allocation rolled back with it.
    assert one("SELECT next_serial FROM invoice_series")["next_serial"] == 2
    reissued = billing.raw_bill(alpha, visit_id)
    assert one("SELECT invoice_number, sequence_in_visit, replaces_bill_id FROM bill WHERE id = %s", [reissued]) == {
        "invoice_number": "INV/2627/000002", "sequence_in_visit": 2, "replaces_bill_id": bill_id}


def test_two_outlets_with_one_gstin_cannot_share_a_prefix_in_a_year(alpha):
    second = sibling_outlet(alpha)
    billing.next_number(alpha)
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.next_number(second)                       # same GSTIN, same prefix, same year
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.next_number(alpha, doc_kind="CREDIT_NOTE")  # a credit note cannot reuse the bill prefix
    assert billing.next_number(second, prefix="IN2")[2] == "IN2/2627/000001"
    assert billing.next_number(alpha, fy=2027)[2] == "INV/2728/000001"   # a new year starts at 1


def test_an_issued_bill_cannot_be_altered_by_any_statement_of_the_api_role(alpha):
    visit_id, bill_id = billed(alpha)
    for assignment in ("total_paise = 1", "taxable_paise = taxable_paise - 100", "invoice_number = 'INV/2627/000009'",
                       "seller_gstin = NULL", "buyer_name = 'Someone else'", "content_hash = sha256('x'::bytea)",
                       "issued_at = now()", "visit_id = gen_random_uuid()", "created_txid = '1'"):
        refused(f"UPDATE bill SET {assignment} WHERE id = %s", [bill_id])
    refused("DELETE FROM bill WHERE id = %s", [bill_id])
    for table in LEDGERS:
        refused(f"UPDATE {table} SET tenant_id = tenant_id")
        refused(f"DELETE FROM {table}")
    # State: ISSUED to PAID or VOID with the right companions, and nothing ever leaves PAID or VOID.
    refused("UPDATE bill SET status = 'PAID' WHERE id = %s", [bill_id])                    # paid_at missing
    refused("UPDATE bill SET status = 'VOID', voided_at = now() WHERE id = %s", [bill_id])  # who and why missing
    refused("UPDATE bill SET paid_at = now() WHERE id = %s", [bill_id])                    # still ISSUED
    assert execute(VOID, [alpha.owner_id, bill_id]) == 1
    refused("""UPDATE bill SET status = 'ISSUED', voided_at = NULL, voided_by_id = NULL, void_reason = NULL
               WHERE id = %s""", [bill_id])
    refused("""UPDATE bill SET status = 'PAID', paid_at = now(), voided_at = NULL, voided_by_id = NULL,
                      void_reason = NULL WHERE id = %s""", [bill_id])
    refused("UPDATE bill SET void_reason = 'Another story' WHERE id = %s", [bill_id])


def test_a_paid_bill_never_becomes_void_or_issued_again(alpha):
    visit_id, bill_id = billed(alpha)
    billing.raw_payment(alpha, bill_id, billing.BASE["total_paise"])
    assert execute("UPDATE bill SET status = 'PAID', paid_at = now() WHERE id = %s", [bill_id]) == 1
    refused(VOID.replace("status = 'VOID'", "status = 'VOID', paid_at = NULL"), [alpha.owner_id, bill_id])
    refused("UPDATE bill SET status = 'ISSUED', paid_at = NULL WHERE id = %s", [bill_id])


def test_bill_rows_must_be_internally_consistent(alpha):
    visit_id = billing.served_visit(alpha)["visit_id"]
    for wrong in (
        {"net_paise": 59700},                                                   # net = gross - discounts
        {"taxable_paise": 59700},                                               # exclusive: taxable = net
        {"total_paise": 62900, "round_off_paise": 10},                          # the total is the sum
        {"round_off_paise": 110, "total_paise": 62900},                         # round-off out of range
        {"round_to_rupee": False},                                              # then no round-off at all
        {"sgst_paise": 1494},                                                   # the halves are equal
        {"uses_utgst": True},                                                   # then SGST must be zero
        {"seller_registration_type": "COMPOSITION", "document_type": "BILL_OF_SUPPLY"},   # tax on a bill of supply
        {"document_type": "BILL"},                                              # wrong title for a REGULAR seller
        {"seller_gstin": None, "issuer_key": str(alpha.outlet_id)},             # REGULAR without GSTIN
        {"issuer_key": "29AAACB7890K1Z4"},                                      # not the seller's GSTIN
        {"buyer_gstin": "29ABCDE1234F1ZX"},                                     # buyer check character
        {"content_hash": b"short"},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            billing.raw_bill(alpha, visit_id, **wrong)
    assert one("SELECT count(*) AS n FROM bill")["n"] == 0
    # Not in checkout: no bill.
    staff.cancel_checkout(visit_id, alpha.owner_id)
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.raw_bill(alpha, visit_id)


def adjustment(r, visit_id, **columns):
    row = {"tenant_id": r.tenant_id, "outlet_id": r.outlet_id, "visit_id": visit_id, "created_by_id": r.owner_id,
           "reason": "Regular guest", **columns}
    return billing.insert("visit_adjustment", row)["id"]


def test_visit_adjustments_have_one_shape_per_kind_and_one_active_row_per_target(alpha, beta):
    order = billing.served_visit(alpha)
    visit_id, line_id = order["visit_id"], order["lines"][0]["id"]
    other_line = billing.served_visit(beta)["lines"][0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for wrong in (
        {"kind": "BILL_DISCOUNT", "method": "PERCENT", "value_paise": 500},          # the value does not match the method
        {"kind": "BILL_DISCOUNT", "method": "PERCENT", "value_bp": 10001},
        {"kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 500, "reason": "x"},   # reason too short
        {"kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 500, "order_line_id": line_id},
        {"kind": "LINE_DISCOUNT", "method": "FIXED", "value_paise": 500},            # no line
        {"kind": "LINE_DISCOUNT", "method": "FIXED", "value_paise": 500, "order_line_id": other_line},
        {"kind": "COMPLIMENTARY", "order_line_id": line_id, "units": 0},
        {"kind": "COMPLIMENTARY", "order_line_id": line_id, "units": 1, "method": "PERCENT", "value_bp": 10000},
        {"kind": "SERVICE_CHARGE", "method": "PERCENT", "value_bp": 2001, "reason": ""},
        {"kind": "SERVICE_CHARGE", "method": "FIXED", "value_paise": 5000, "reason": ""},
        {"kind": "TIP", "method": "FIXED", "value_paise": 5000},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            adjustment(alpha, visit_id, **wrong)
    first = adjustment(alpha, visit_id, kind="BILL_DISCOUNT", method="PERCENT", value_bp=1000)
    adjustment(alpha, visit_id, kind="SERVICE_CHARGE", method="PERCENT", value_bp=1000, reason="")
    adjustment(alpha, visit_id, kind="COMPLIMENTARY", order_line_id=line_id, units=1)
    adjustment(alpha, visit_id, kind="LINE_DISCOUNT", order_line_id=line_id, method="FIXED", value_paise=500)
    with pytest.raises(DatabaseError), transaction.atomic():
        adjustment(alpha, visit_id, kind="BILL_DISCOUNT", method="FIXED", value_paise=500)   # one per target
    with pytest.raises(DatabaseError), transaction.atomic():
        adjustment(alpha, visit_id, kind="COMPLIMENTARY", order_line_id=line_id, units=2)
    # Removing is the only change, it happens once, and then the slot is free again.
    refused("UPDATE visit_adjustment SET value_bp = 5000 WHERE id = %s", [first])
    refused("UPDATE visit_adjustment SET removed_at = now() WHERE id = %s", [first])        # by whom?
    assert execute("UPDATE visit_adjustment SET removed_at = now(), removed_by_id = %s WHERE id = %s",
                   [alpha.owner_id, first]) == 1
    refused("UPDATE visit_adjustment SET removed_at = NULL, removed_by_id = NULL WHERE id = %s", [first])
    refused("DELETE FROM visit_adjustment WHERE id = %s", [first])
    adjustment(alpha, visit_id, kind="BILL_DISCOUNT", method="FIXED", value_paise=500)


def test_adjustments_are_frozen_while_the_visit_has_a_bill_in_force(alpha):
    visit_id, bill_id = billed(alpha, discount=True)
    applied = one("SELECT id FROM visit_adjustment")["id"]
    with pytest.raises(DatabaseError), transaction.atomic():
        adjustment(alpha, visit_id, kind="SERVICE_CHARGE", method="PERCENT", value_bp=1000, reason="")
    refused("UPDATE visit_adjustment SET removed_at = now(), removed_by_id = %s WHERE id = %s", [alpha.owner_id, applied])
    execute(VOID, [alpha.owner_id, bill_id])   # a void bill frees them for the reissue
    adjustment(alpha, visit_id, kind="SERVICE_CHARGE", method="PERCENT", value_bp=1000, reason="")
    assert execute("UPDATE visit_adjustment SET removed_at = now(), removed_by_id = %s WHERE id = %s",
                   [alpha.owner_id, applied]) == 1


def test_a_payment_row_is_a_receipt_a_reversal_or_a_refund_and_says_which(alpha):
    visit_id, bill_id = billed(alpha)
    paid = billing.raw_payment(alpha, bill_id, 20000)
    for wrong in (
        {"amount_paise": 0},
        {"amount_paise": -20000},                                                   # negative without a cause
        {"amount_paise": 5000, "reverses_payment_id": paid},                        # a reversal is negative
        {"amount_paise": -19999, "reverses_payment_id": paid, "reason": "Typo"},    # and exact
        {"amount_paise": -20000, "reverses_payment_id": paid},                      # and says why
        {"amount_paise": -20000, "reverses_payment_id": paid, "reason": "Typo", "method": "UPI_OFFLINE"},
        {"amount_paise": 5000, "method": "OTHER"},                                  # OTHER names the method
        {"amount_paise": 5000, "method": "CARD_ONLINE"},                            # phase 5
        {"amount_paise": 5000, "idempotency_key": "short"},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            billing.raw_payment(alpha, bill_id, **{"key": "raw-payment-2", **wrong})
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.raw_payment(alpha, bill_id, 5000)                                   # the key and tender number repeat
    billing.raw_payment(alpha, bill_id, -20000, key="raw-reversal-1", reverses_payment_id=paid, reason="Typo")
    with pytest.raises(DatabaseError), transaction.atomic():                        # a payment is reversed once
        billing.raw_payment(alpha, bill_id, -20000, key="raw-reversal-2", reverses_payment_id=paid, reason="Again")
    with pytest.raises(DatabaseError), transaction.atomic():                        # no credit note on an ISSUED bill
        billing.insert("credit_note", {
            "tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "bill_id": bill_id,
            "series_id": billing.next_number(alpha, doc_kind="CREDIT_NOTE", prefix="CRN")[0], "serial_no": 1,
            "credit_note_number": "CRN/2627/000001", "fy_start_year": 2026, "issuer_key": billing.GSTIN,
            "business_date": "2026-12-02", "issued_by_id": alpha.owner_id, "reason": "Too early",
            **{name: billing.BASE[name] for name in ("taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise",
                                                     "round_off_paise", "total_paise")}})


def test_tips_live_outside_the_bill_and_a_share_link_is_revoked_once(alpha):
    bill_id = billing.raw_settled_bill(alpha, billing.served_visit(alpha)["visit_id"])
    tip = one("SELECT id, amount_paise FROM tip")
    assert one("SELECT total_paise FROM bill WHERE id = %s", [bill_id])["total_paise"] == billing.DISCOUNTED["total_paise"]
    scope = {"tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "bill_id": bill_id, "method": "CASH",
             "recorded_by_id": alpha.owner_id, "business_date": "2026-12-02"}
    for wrong in ({"amount_paise": 0, "idempotency_key": "raw-tip-2"},
                  {"amount_paise": -5000, "idempotency_key": "raw-tip-2"},                       # negative without a cause
                  {"amount_paise": -4000, "reverses_tip_id": tip["id"], "idempotency_key": "raw-tip-2"},
                  {"amount_paise": 1000, "idempotency_key": "raw-tip-1"}):                       # the key repeats
        with pytest.raises(DatabaseError), transaction.atomic():
            billing.insert("tip", {**scope, **wrong})
    reversal = billing.insert("tip", {**scope, "amount_paise": -5000, "reverses_tip_id": tip["id"],
                                      "idempotency_key": "raw-tip-2"})["id"]
    billing.insert("tip_share", {"tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "tip_id": reversal,
                                 "staff_user_id": alpha.owner_id, "amount_paise": -5000, "basis": "SERVED_UNITS"},
                   returning="tip_id")
    link = one("SELECT id FROM bill_share_link")["id"]
    refused("UPDATE bill_share_link SET expires_at = now() + interval '10 years' WHERE id = %s", [link])
    assert execute("UPDATE bill_share_link SET revoked_at = now() WHERE id = %s", [link]) == 1
    refused("UPDATE bill_share_link SET revoked_at = NULL WHERE id = %s", [link])
    refused("DELETE FROM bill_share_link WHERE id = %s", [link])


def test_the_columns_and_indexes_that_phase_6_reports_will_read_are_there():
    """Day sales, tax by rate, payment methods, credit notes and tips are range scans on business_date."""
    indexes = {row["indexname"]: row["indexdef"] for row in all_rows(
        "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'")}
    assert "(outlet_id, business_date) INCLUDE (status, total_paise, taxable_paise, cgst_paise, sgst_paise, utgst_paise)" in indexes["bill_outlet_date_idx"]
    assert "(outlet_id, business_date, method) INCLUDE (amount_paise)" in indexes["payment_outlet_date_idx"]
    for name in ("credit_note_outlet_date_idx", "tip_outlet_date_idx", "tip_share_staff_idx", "bill_line_order_line_idx",
                 "bill_adjustment_bill_kind_idx", "bill_tax_group_pkey", "bill_active_visit_uq"):
        assert name in indexes, name
    dated = {row["table_name"] for row in all_rows(
        """SELECT table_name FROM information_schema.columns
           WHERE table_schema = 'public' AND column_name = 'business_date' AND data_type = 'date'""")}
    assert dated == {"bill", "payment", "tip", "credit_note"}
```

In `tests/test_isolation.py`:

1. Replace `from tests.factory import make_staff, post, scan_and_order, set_ctx` with `from tests.factory import make_staff, make_table, post, scan_and_order, set_ctx`.
2. Replace `TENANT_TABLES` with (eleven names added):

```python
TENANT_TABLES = (
    "audit_event", "bill", "bill_adjustment", "bill_line", "bill_share_link", "bill_tax_group", "brand",
    "browser_access", "closure_record", "credit_note", "delivery_task", "dining_table", "dining_visit",
    "domain_event", "domain_mapping", "floor_duty", "invoice_series", "item_variant", "line_modifier",
    "line_progress_event", "media_asset", "menu_category", "menu_item", "menu_item_image", "modifier_group",
    "modifier_option", "order_line", "orders", "outlet", "outlet_billing_settings", "outlet_brand_override",
    "outlet_event_mutex", "outlet_legal_profile", "outlet_modifier", "outlet_offering", "payment",
    "service_request", "staff_membership", "tax_category", "tip", "tip_share", "visit_adjustment",
)
```

3. At the end of `_seed_every_tenant_table`, after the `staff.complete_billing(...)` call:

```python
    # A second visit, on a second table: one row or more in every billing table, by SQL alone.
    _, qr_raw = make_table(r, "S2")
    billing.raw_settled_bill(r, billing.served_visit(r, qr_raw=qr_raw, key="seed-bill-order")["visit_id"])
```

- [ ] **Step 3: Run to confirm failure**

Run: `uv run pytest tests/test_billing_schema.py tests/test_isolation.py -q`
Expected: the fourteen new tests fail with `relation "bill" does not exist` (or another of the new tables); `test_rows_of_another_tenant_are_invisible` fails in the seed.

- [ ] **Step 4: The migration**

`db/migrations/023_billing_documents.sql`:

```sql
BEGIN;

-- ---------------------------------------------------------------------------------------------
-- Number series. One row per outlet, document kind, financial year, issuer and prefix. The row
-- is locked while a document is issued, so numbers are consecutive: the increment and the
-- document commit or roll back together.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE invoice_series (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  doc_kind text NOT NULL CHECK (doc_kind IN ('BILL','CREDIT_NOTE')),
  fy_start_year smallint NOT NULL CHECK (fy_start_year BETWEEN 2000 AND 2199),
  -- The seller's GSTIN, or the outlet ID for an unregistered seller.
  issuer_key text NOT NULL CHECK (length(issuer_key) BETWEEN 15 AND 36),
  prefix text NOT NULL CHECK (prefix ~ '^[A-Z0-9]{1,4}$'),
  -- 1000000: the series is used up (six digits); the owner chooses a new prefix.
  next_serial integer NOT NULL DEFAULT 1 CHECK (next_serial BETWEEN 1 AND 1000000),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, outlet_id, id),
  CONSTRAINT invoice_series_outlet_key UNIQUE (outlet_id, doc_kind, fy_start_year, issuer_key, prefix),
  -- Two outlets that share a GSTIN cannot use one prefix in a year, and a credit-note prefix
  -- cannot equal a bill prefix: a number is unique per issuer and year.
  CONSTRAINT invoice_series_issuer_prefix_key UNIQUE (tenant_id, issuer_key, fy_start_year, prefix),
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id) ON DELETE RESTRICT
);

CREATE FUNCTION invoice_series_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'invoice_series rows are never deleted';
  ELSIF TG_OP = 'INSERT' THEN
    IF NEW.next_serial <> 1 THEN
      RAISE EXCEPTION 'a number series starts at 1';
    END IF;
  ELSIF NEW.next_serial <> OLD.next_serial + 1
        OR (to_jsonb(NEW) - 'next_serial') IS DISTINCT FROM (to_jsonb(OLD) - 'next_serial') THEN
    RAISE EXCEPTION 'invoice_series: next_serial moves by exactly one and nothing else changes';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER invoice_series_step BEFORE INSERT OR UPDATE OR DELETE ON invoice_series
FOR EACH ROW EXECUTE FUNCTION invoice_series_guard();

-- INV/2627/000001: prefix, the two-digit start and end years of the April-March year, six digits.
CREATE FUNCTION format_document_number(p_prefix text, p_fy_start_year integer, p_serial integer) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT p_prefix || '/' || lpad((p_fy_start_year % 100)::text, 2, '0')
         || lpad(((p_fy_start_year + 1) % 100)::text, 2, '0') || '/' || lpad(p_serial::text, 6, '0') $$;

-- On bill and credit_note: a document may only take the number just allocated from its series.
-- TG_ARGV: the series' doc_kind, and the name of the column that holds the formatted number.
CREATE FUNCTION document_number_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  series invoice_series%ROWTYPE;
BEGIN
  SELECT * INTO series FROM invoice_series WHERE id = NEW.series_id;
  IF NOT FOUND OR series.tenant_id <> NEW.tenant_id OR series.outlet_id <> NEW.outlet_id
     OR series.doc_kind <> TG_ARGV[0] OR series.fy_start_year <> NEW.fy_start_year
     OR series.issuer_key <> NEW.issuer_key THEN
    RAISE EXCEPTION '%: the document does not belong to series %', TG_TABLE_NAME, NEW.series_id;
  END IF;
  IF NEW.serial_no <> series.next_serial - 1 THEN
    RAISE EXCEPTION '%: serial % is not the one just allocated (%)', TG_TABLE_NAME, NEW.serial_no, series.next_serial - 1;
  END IF;
  IF (to_jsonb(NEW) ->> TG_ARGV[1])
     IS DISTINCT FROM format_document_number(series.prefix, series.fy_start_year, NEW.serial_no) THEN
    RAISE EXCEPTION '%: the number does not match its series and serial', TG_TABLE_NAME;
  END IF;
  RETURN NEW;
END $$;

-- ---------------------------------------------------------------------------------------------
-- Adjustments of an open visit: discounts, complimentary units, the voluntary service charge.
-- The preview applies them; issuing a bill copies them into bill_adjustment with their amounts.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE visit_adjustment (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  visit_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('BILL_DISCOUNT','LINE_DISCOUNT','COMPLIMENTARY','SERVICE_CHARGE')),
  order_line_id uuid,
  method text CHECK (method IN ('PERCENT','FIXED')),
  value_bp integer CHECK (value_bp BETWEEN 1 AND 10000),
  value_paise bigint CHECK (value_paise >= 1),
  units integer CHECK (units >= 1),
  reason text NOT NULL DEFAULT '' CHECK (length(reason) <= 200),
  created_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  removed_at timestamptz,
  removed_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  UNIQUE (tenant_id, outlet_id, id),
  CONSTRAINT visit_adjustment_target_check
    CHECK ((kind IN ('LINE_DISCOUNT','COMPLIMENTARY')) = (order_line_id IS NOT NULL)),
  CONSTRAINT visit_adjustment_shape_check CHECK (
    (kind IN ('BILL_DISCOUNT','LINE_DISCOUNT') AND units IS NULL AND method IS NOT NULL
       AND (method = 'PERCENT') = (value_bp IS NOT NULL) AND (method = 'FIXED') = (value_paise IS NOT NULL)) OR
    (kind = 'COMPLIMENTARY' AND units IS NOT NULL AND method IS NULL AND value_bp IS NULL AND value_paise IS NULL) OR
    (kind = 'SERVICE_CHARGE' AND units IS NULL AND method = 'PERCENT' AND value_bp BETWEEN 1 AND 2000
       AND value_paise IS NULL)),
  CONSTRAINT visit_adjustment_reason_check
    CHECK (kind = 'SERVICE_CHARGE' OR length(btrim(reason)) >= 3),
  CONSTRAINT visit_adjustment_removed_check CHECK ((removed_at IS NULL) = (removed_by_id IS NULL)),
  FOREIGN KEY (tenant_id, outlet_id, visit_id) REFERENCES dining_visit(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, order_line_id) REFERENCES order_line(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
-- At most one active adjustment of each kind per target.
CREATE UNIQUE INDEX visit_adjustment_bill_kind_uq ON visit_adjustment(visit_id, kind)
  WHERE removed_at IS NULL AND order_line_id IS NULL;
CREATE UNIQUE INDEX visit_adjustment_line_kind_uq ON visit_adjustment(order_line_id, kind)
  WHERE removed_at IS NULL AND order_line_id IS NOT NULL;
CREATE INDEX visit_adjustment_visit_idx ON visit_adjustment(visit_id);

-- ---------------------------------------------------------------------------------------------
-- The bill. Written once, complete, in one transaction; afterwards only its state moves:
-- ISSUED -> PAID, or ISSUED -> VOID. A correction is a new row, never an edit.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE bill (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  visit_id uuid NOT NULL,
  sequence_in_visit integer NOT NULL CHECK (sequence_in_visit >= 1),  -- 1; 2 for a reissue
  replaces_bill_id uuid,                                              -- the void bill this one replaces
  table_label text NOT NULL,
  -- Document
  document_type text NOT NULL CHECK (document_type IN ('TAX_INVOICE','BILL_OF_SUPPLY','BILL')),
  series_id uuid NOT NULL,
  serial_no integer NOT NULL CHECK (serial_no BETWEEN 1 AND 999999),
  invoice_number text NOT NULL CHECK (invoice_number ~ '^[A-Z0-9/-]{1,16}$'),
  fy_start_year smallint NOT NULL,
  issuer_key text NOT NULL,
  issued_at timestamptz NOT NULL,
  issued_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  business_date date NOT NULL,
  -- Seller, frozen at issue
  seller_registration_type text NOT NULL CHECK (seller_registration_type IN ('REGULAR','COMPOSITION','UNREGISTERED')),
  seller_legal_name text NOT NULL,
  seller_trade_name text NOT NULL,
  seller_gstin text,
  seller_fssai_number text NOT NULL,
  seller_state_code char(2) NOT NULL REFERENCES gst_state(code) ON DELETE RESTRICT,
  uses_utgst boolean NOT NULL,
  seller_snapshot jsonb NOT NULL CHECK (jsonb_typeof(seller_snapshot) = 'object'),
  -- Buyer, optional
  buyer_name text CHECK (length(buyer_name) BETWEEN 1 AND 200),
  buyer_gstin text,
  buyer_address text CHECK (length(buyer_address) BETWEEN 1 AND 500),
  -- Settings, frozen at issue
  prices_include_tax boolean NOT NULL,
  round_to_rupee boolean NOT NULL,
  calc_version smallint NOT NULL CHECK (calc_version >= 1),
  template_version smallint NOT NULL CHECK (template_version >= 1),
  -- Money, in paise
  gross_paise bigint NOT NULL CHECK (gross_paise >= 0),
  line_discount_paise bigint NOT NULL CHECK (line_discount_paise >= 0),
  bill_discount_paise bigint NOT NULL CHECK (bill_discount_paise >= 0),
  net_paise bigint NOT NULL CHECK (net_paise >= 0),
  service_charge_paise bigint NOT NULL CHECK (service_charge_paise >= 0),
  taxable_paise bigint NOT NULL CHECK (taxable_paise >= 0),
  cgst_paise bigint NOT NULL CHECK (cgst_paise >= 0),
  sgst_paise bigint NOT NULL CHECK (sgst_paise >= 0),
  utgst_paise bigint NOT NULL CHECK (utgst_paise >= 0),
  round_off_paise bigint NOT NULL,
  total_paise bigint NOT NULL CHECK (total_paise >= 0),
  -- Proof
  content_hash bytea NOT NULL CHECK (octet_length(content_hash) = 32),
  created_txid xid8 NOT NULL DEFAULT pg_current_xact_id(),
  -- State: the only columns that ever change
  status text NOT NULL DEFAULT 'ISSUED' CHECK (status IN ('ISSUED','PAID','VOID')),
  paid_at timestamptz,
  voided_at timestamptz,
  voided_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  void_reason text CHECK (length(void_reason) <= 300),
  CONSTRAINT bill_net_check CHECK (net_paise = gross_paise - line_discount_paise - bill_discount_paise),
  CONSTRAINT bill_taxable_check CHECK (
    CASE WHEN prices_include_tax
         THEN taxable_paise + cgst_paise + sgst_paise + utgst_paise = net_paise + service_charge_paise
         ELSE taxable_paise = net_paise + service_charge_paise END),
  CONSTRAINT bill_total_check
    CHECK (total_paise = taxable_paise + cgst_paise + sgst_paise + utgst_paise + round_off_paise),
  CONSTRAINT bill_round_off_range_check CHECK (round_off_paise BETWEEN -49 AND 50),
  CONSTRAINT bill_round_off_check
    CHECK (CASE WHEN round_to_rupee THEN total_paise % 100 = 0 ELSE round_off_paise = 0 END),
  CONSTRAINT bill_halves_check CHECK (cgst_paise = sgst_paise + utgst_paise),
  CONSTRAINT bill_utgst_check CHECK (CASE WHEN uses_utgst THEN sgst_paise = 0 ELSE utgst_paise = 0 END),
  -- A composition dealer and an unregistered seller must not show or collect tax.
  CONSTRAINT bill_no_tax_check
    CHECK (seller_registration_type = 'REGULAR' OR (cgst_paise = 0 AND NOT prices_include_tax)),
  CONSTRAINT bill_document_type_check CHECK ((seller_registration_type, document_type) IN
    (('REGULAR','TAX_INVOICE'), ('COMPOSITION','BILL_OF_SUPPLY'), ('UNREGISTERED','BILL'))),
  CONSTRAINT bill_seller_gstin_check CHECK ((seller_gstin IS NULL) = (seller_registration_type = 'UNREGISTERED')),
  CONSTRAINT bill_issuer_key_check CHECK (issuer_key = coalesce(seller_gstin, outlet_id::text)),
  CONSTRAINT bill_buyer_gstin_check CHECK (buyer_gstin IS NULL OR
    (buyer_gstin ~ '^[0-9]{2}[0-9A-Z]{13}$' AND right(buyer_gstin, 1) = gstin_check_char(buyer_gstin))),
  CONSTRAINT bill_replaces_check CHECK ((replaces_bill_id IS NULL) = (sequence_in_visit = 1)),
  CONSTRAINT bill_state_check CHECK (
    (status = 'ISSUED' AND paid_at IS NULL AND voided_at IS NULL AND voided_by_id IS NULL AND void_reason IS NULL) OR
    (status = 'PAID' AND paid_at IS NOT NULL AND voided_at IS NULL AND voided_by_id IS NULL AND void_reason IS NULL) OR
    (status = 'VOID' AND paid_at IS NULL AND voided_at IS NOT NULL AND voided_by_id IS NOT NULL
       AND length(btrim(void_reason)) > 0)),
  UNIQUE (tenant_id, outlet_id, id),
  UNIQUE (series_id, serial_no),
  UNIQUE (tenant_id, issuer_key, fy_start_year, invoice_number),
  UNIQUE (visit_id, sequence_in_visit),
  FOREIGN KEY (tenant_id, outlet_id, visit_id) REFERENCES dining_visit(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, series_id) REFERENCES invoice_series(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, replaces_bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
-- One bill per visit that is not void. Split bills later add a part number to this index.
CREATE UNIQUE INDEX bill_active_visit_uq ON bill(visit_id) WHERE status <> 'VOID';
-- Day sales and total tax from the index alone (phase 6).
CREATE INDEX bill_outlet_date_idx ON bill(outlet_id, business_date)
  INCLUDE (status, total_paise, taxable_paise, cgst_paise, sgst_paise, utgst_paise);

CREATE FUNCTION bill_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  replaced bill%ROWTYPE;
BEGIN
  IF NEW.status <> 'ISSUED' THEN
    RAISE EXCEPTION 'a bill is inserted as ISSUED';
  END IF;
  IF NEW.created_txid <> pg_current_xact_id() THEN
    RAISE EXCEPTION 'bill.created_txid must be the inserting transaction';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM dining_visit dv WHERE dv.id = NEW.visit_id AND dv.status = 'CHECKOUT') THEN
    RAISE EXCEPTION 'a bill is issued for a visit in checkout';
  END IF;
  IF NEW.replaces_bill_id IS NOT NULL THEN
    SELECT * INTO replaced FROM bill WHERE id = NEW.replaces_bill_id;
    IF NOT FOUND OR replaced.visit_id <> NEW.visit_id OR replaced.status <> 'VOID'
       OR replaced.sequence_in_visit <> NEW.sequence_in_visit - 1 THEN
      RAISE EXCEPTION 'a reissued bill replaces the void bill issued just before it for the same visit';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER bill_insert BEFORE INSERT ON bill
FOR EACH ROW EXECUTE FUNCTION bill_insert_guard();
CREATE TRIGGER bill_number BEFORE INSERT ON bill
FOR EACH ROW EXECUTE FUNCTION document_number_guard('BILL', 'invoice_number');

-- Fires for every role, the owner included: correcting billing data by hand takes a migration
-- that disables this trigger by name, which is visible in review.
CREATE FUNCTION bill_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  state constant text[] := ARRAY['status','paid_at','voided_at','voided_by_id','void_reason'];
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'bill is append-only';
  END IF;
  IF (to_jsonb(NEW) - state) IS DISTINCT FROM (to_jsonb(OLD) - state) THEN
    RAISE EXCEPTION 'an issued bill cannot be edited: void it and issue a new one';
  END IF;
  IF OLD.status <> 'ISSUED' OR NEW.status NOT IN ('PAID','VOID') THEN
    RAISE EXCEPTION 'bill state moves only from ISSUED to PAID or VOID (was %, asked %)', OLD.status, NEW.status;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER bill_state BEFORE UPDATE OR DELETE ON bill
FOR EACH ROW EXECUTE FUNCTION bill_guard();

-- One row per order line with billable units. Amounts are in listed-price terms; taxable value
-- and tax are authoritative per rate group (bill_tax_group), not per line.
CREATE TABLE bill_line (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL,
  line_no integer NOT NULL CHECK (line_no >= 1),
  order_line_id uuid NOT NULL,
  item_name text NOT NULL,
  variant_name text NOT NULL,
  modifiers_text text NOT NULL DEFAULT '',
  tax_category_id uuid NOT NULL,
  hsn_sac text NOT NULL CHECK (hsn_sac ~ '^[0-9]{4,8}$'),
  tax_rate_bp integer NOT NULL CHECK (tax_rate_bp BETWEEN 0 AND 4000 AND tax_rate_bp % 2 = 0),
  unit_price_paise bigint NOT NULL CHECK (unit_price_paise >= 0),
  quantity integer NOT NULL,
  complimentary_qty integer NOT NULL DEFAULT 0,
  gross_paise bigint NOT NULL,
  line_discount_paise bigint NOT NULL CHECK (line_discount_paise >= 0),
  bill_discount_share_paise bigint NOT NULL CHECK (bill_discount_share_paise >= 0),
  net_paise bigint NOT NULL,
  CONSTRAINT bill_line_gross_check CHECK (gross_paise = unit_price_paise * quantity),
  CONSTRAINT bill_line_net_check
    CHECK (net_paise = gross_paise - line_discount_paise - bill_discount_share_paise AND net_paise >= 0),
  CONSTRAINT bill_line_quantity_check CHECK (quantity >= 1 AND complimentary_qty BETWEEN 0 AND quantity),
  UNIQUE (tenant_id, outlet_id, id),
  UNIQUE (bill_id, line_no),
  UNIQUE (bill_id, order_line_id),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, order_line_id) REFERENCES order_line(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, tax_category_id) REFERENCES tax_category(tenant_id, id) ON DELETE RESTRICT
);
CREATE INDEX bill_line_order_line_idx ON bill_line(order_line_id);

-- One row per distinct (rate, HSN/SAC) on the bill; at least one, with rate 0 for a seller that
-- is not REGULAR.
CREATE TABLE bill_tax_group (
  bill_id uuid NOT NULL,
  rate_bp integer NOT NULL CHECK (rate_bp BETWEEN 0 AND 4000 AND rate_bp % 2 = 0),
  hsn_sac text NOT NULL CHECK (hsn_sac ~ '^[0-9]{4,8}$'),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  base_paise bigint NOT NULL CHECK (base_paise >= 0),
  service_charge_share_paise bigint NOT NULL CHECK (service_charge_share_paise >= 0),
  taxable_paise bigint NOT NULL CHECK (taxable_paise >= 0),
  cgst_paise bigint NOT NULL CHECK (cgst_paise >= 0),
  sgst_paise bigint NOT NULL CHECK (sgst_paise >= 0),
  utgst_paise bigint NOT NULL CHECK (utgst_paise >= 0),
  PRIMARY KEY (bill_id, rate_bp, hsn_sac),
  CONSTRAINT bill_tax_group_halves_check CHECK (cgst_paise = sgst_paise + utgst_paise),
  CONSTRAINT bill_tax_group_one_state_tax_check CHECK (sgst_paise = 0 OR utgst_paise = 0),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT
);

-- What was applied to the bill, with the computed amounts.
CREATE TABLE bill_adjustment (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('BILL_DISCOUNT','LINE_DISCOUNT','COMPLIMENTARY','SERVICE_CHARGE')),
  bill_line_id uuid,
  method text CHECK (method IN ('PERCENT','FIXED')),
  value_bp integer,
  value_paise bigint,
  units integer,
  amount_paise bigint NOT NULL CHECK (amount_paise >= 0),
  reason text NOT NULL DEFAULT '',
  granted_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  granted_at timestamptz NOT NULL,
  visit_adjustment_id uuid NOT NULL,
  CONSTRAINT bill_adjustment_target_check
    CHECK ((kind IN ('LINE_DISCOUNT','COMPLIMENTARY')) = (bill_line_id IS NOT NULL)),
  UNIQUE (bill_id, visit_adjustment_id),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, bill_line_id) REFERENCES bill_line(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, visit_adjustment_id)
    REFERENCES visit_adjustment(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX bill_adjustment_bill_kind_idx ON bill_adjustment(bill_id, kind);

-- Nothing can be appended to a bill after the transaction that issued it.
CREATE FUNCTION bill_child_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM bill b WHERE b.id = NEW.bill_id AND b.created_txid = pg_current_xact_id()) THEN
    RAISE EXCEPTION '%: rows are written only in the transaction that issues the bill', TG_TABLE_NAME;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER bill_line_insert BEFORE INSERT ON bill_line
FOR EACH ROW EXECUTE FUNCTION bill_child_guard();
CREATE TRIGGER bill_tax_group_insert BEFORE INSERT ON bill_tax_group
FOR EACH ROW EXECUTE FUNCTION bill_child_guard();
CREATE TRIGGER bill_adjustment_insert BEFORE INSERT ON bill_adjustment
FOR EACH ROW EXECUTE FUNCTION bill_child_guard();

-- ---------------------------------------------------------------------------------------------
-- Credit note: after a bill is PAID the only correction is a full reversal, in its own series.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE credit_note (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL UNIQUE,
  series_id uuid NOT NULL,
  serial_no integer NOT NULL CHECK (serial_no BETWEEN 1 AND 999999),
  credit_note_number text NOT NULL CHECK (credit_note_number ~ '^[A-Z0-9/-]{1,16}$'),
  fy_start_year smallint NOT NULL,
  issuer_key text NOT NULL,
  issued_at timestamptz NOT NULL DEFAULT now(),
  business_date date NOT NULL,
  issued_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  reason text NOT NULL CHECK (length(btrim(reason)) > 0 AND length(reason) <= 300),
  taxable_paise bigint NOT NULL,
  cgst_paise bigint NOT NULL,
  sgst_paise bigint NOT NULL,
  utgst_paise bigint NOT NULL,
  round_off_paise bigint NOT NULL,
  total_paise bigint NOT NULL,
  UNIQUE (tenant_id, outlet_id, id),
  UNIQUE (series_id, serial_no),
  UNIQUE (tenant_id, issuer_key, fy_start_year, credit_note_number),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, series_id) REFERENCES invoice_series(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX credit_note_outlet_date_idx ON credit_note(outlet_id, business_date);

CREATE FUNCTION credit_note_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  noted bill%ROWTYPE;
BEGIN
  SELECT * INTO noted FROM bill WHERE id = NEW.bill_id;
  IF NOT FOUND OR noted.status <> 'PAID' THEN
    RAISE EXCEPTION 'a credit note needs a PAID bill';
  END IF;
  IF NEW.issuer_key <> noted.issuer_key
     OR (NEW.taxable_paise, NEW.cgst_paise, NEW.sgst_paise, NEW.utgst_paise, NEW.round_off_paise, NEW.total_paise)
        IS DISTINCT FROM
        (noted.taxable_paise, noted.cgst_paise, noted.sgst_paise, noted.utgst_paise, noted.round_off_paise, noted.total_paise) THEN
    RAISE EXCEPTION 'a credit note reverses its bill in full, amount for amount';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER credit_note_insert BEFORE INSERT ON credit_note
FOR EACH ROW EXECUTE FUNCTION credit_note_guard();
CREATE TRIGGER credit_note_number BEFORE INSERT ON credit_note
FOR EACH ROW EXECUTE FUNCTION document_number_guard('CREDIT_NOTE', 'credit_note_number');

-- ---------------------------------------------------------------------------------------------
-- Payments recorded by staff. Insert-only: a mistake is a negative row that points at the one
-- it cancels; a refund is a negative row under a credit note.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE payment (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL,
  method text NOT NULL CONSTRAINT payment_method_check CHECK (method IN ('CASH','CARD_OFFLINE','UPI_OFFLINE','OTHER')),
  amount_paise bigint NOT NULL CHECK (amount_paise <> 0),
  -- Card slip number, UPI reference, or for OTHER the name of the method.
  reference text NOT NULL DEFAULT '' CHECK (length(reference) <= 100),
  reverses_payment_id uuid UNIQUE,
  credit_note_id uuid,
  reason text CHECK (length(reason) <= 300),
  received_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  received_at timestamptz NOT NULL DEFAULT now(),
  business_date date NOT NULL,
  idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 8 AND 200),
  tender_no smallint NOT NULL CHECK (tender_no >= 1),
  CONSTRAINT payment_other_reference_check CHECK (method <> 'OTHER' OR length(btrim(reference)) > 0),
  CONSTRAINT payment_negative_reason_check CHECK (amount_paise > 0 OR length(btrim(reason)) > 0),
  CONSTRAINT payment_sign_check
    CHECK ((amount_paise > 0) = (reverses_payment_id IS NULL AND credit_note_id IS NULL)),
  CONSTRAINT payment_one_cause_check CHECK (reverses_payment_id IS NULL OR credit_note_id IS NULL),
  UNIQUE (tenant_id, outlet_id, id),
  UNIQUE (outlet_id, idempotency_key, tender_no),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, reverses_payment_id) REFERENCES payment(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, credit_note_id) REFERENCES credit_note(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX payment_bill_idx ON payment(bill_id);
-- Payment-method totals per day; reversals and refunds net out because they are negative rows.
CREATE INDEX payment_outlet_date_idx ON payment(outlet_id, business_date, method) INCLUDE (amount_paise);

CREATE FUNCTION payment_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  original payment%ROWTYPE;
BEGIN
  IF NEW.reverses_payment_id IS NOT NULL THEN
    SELECT * INTO original FROM payment WHERE id = NEW.reverses_payment_id;
    IF NOT FOUND OR original.bill_id <> NEW.bill_id OR original.method <> NEW.method
       OR original.amount_paise <> -NEW.amount_paise THEN
      RAISE EXCEPTION 'a reversal has the bill and method of its payment and exactly the negated amount';
    END IF;
  END IF;
  IF NEW.credit_note_id IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM credit_note c WHERE c.id = NEW.credit_note_id AND c.bill_id = NEW.bill_id) THEN
    RAISE EXCEPTION 'a refund belongs to the credit note of its own bill';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER payment_insert BEFORE INSERT ON payment
FOR EACH ROW EXECUTE FUNCTION payment_guard();

-- ---------------------------------------------------------------------------------------------
-- Tips: the guest's gift to the staff. Never part of a bill total, never taxed, never revenue;
-- kept in their own tables so that no revenue query can pick them up by accident.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE tip (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL,
  amount_paise bigint NOT NULL CHECK (amount_paise <> 0),
  method text NOT NULL CONSTRAINT tip_method_check CHECK (method IN ('CASH','CARD_OFFLINE','UPI_OFFLINE','OTHER')),
  payment_id uuid,               -- the tender it arrived with, if any
  reverses_tip_id uuid UNIQUE,   -- a reversal is a negative row
  recorded_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  recorded_at timestamptz NOT NULL DEFAULT now(),
  business_date date NOT NULL,
  -- The request's key; a tip moved by a payment correction carries that request's key and a suffix.
  idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 8 AND 220),
  CONSTRAINT tip_sign_check CHECK ((amount_paise > 0) = (reverses_tip_id IS NULL)),
  UNIQUE (tenant_id, outlet_id, id),
  UNIQUE (outlet_id, idempotency_key),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, payment_id) REFERENCES payment(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, reverses_tip_id) REFERENCES tip(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX tip_bill_idx ON tip(bill_id);
CREATE INDEX tip_outlet_date_idx ON tip(outlet_id, business_date);

CREATE TABLE tip_share (
  tip_id uuid NOT NULL,
  staff_user_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  amount_paise bigint NOT NULL CHECK (amount_paise <> 0),
  basis text NOT NULL CHECK (basis IN ('SERVED_UNITS','MANUAL')),
  PRIMARY KEY (tip_id, staff_user_id),
  FOREIGN KEY (tenant_id, outlet_id, tip_id) REFERENCES tip(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX tip_share_staff_idx ON tip_share(staff_user_id);

CREATE FUNCTION tip_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  original tip%ROWTYPE;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM bill b WHERE b.id = NEW.bill_id AND b.status IN ('ISSUED','PAID')) THEN
    RAISE EXCEPTION 'a tip is recorded against an ISSUED or PAID bill';
  END IF;
  IF NEW.payment_id IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM payment p WHERE p.id = NEW.payment_id AND p.bill_id = NEW.bill_id) THEN
    RAISE EXCEPTION 'a tip arrives with a payment of its own bill';
  END IF;
  IF NEW.reverses_tip_id IS NOT NULL THEN
    SELECT * INTO original FROM tip WHERE id = NEW.reverses_tip_id;
    IF NOT FOUND OR original.bill_id <> NEW.bill_id OR original.amount_paise <> -NEW.amount_paise THEN
      RAISE EXCEPTION 'a tip reversal has the bill of its tip and exactly the negated amount';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER tip_insert BEFORE INSERT ON tip
FOR EACH ROW EXECUTE FUNCTION tip_guard();

-- ---------------------------------------------------------------------------------------------
-- A link that opens one bill's PDF without signing in. Only the hash of the token is stored.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE bill_share_link (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL,
  token_hash bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
  created_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  CHECK (expires_at > created_at),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX bill_share_link_bill_idx ON bill_share_link(bill_id);

-- Only the two removal columns change, once, and only while the visit has no bill in force.
CREATE FUNCTION visit_adjustment_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  removal constant text[] := ARRAY['removed_at','removed_by_id'];
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'visit_adjustment rows are never deleted';
  END IF;
  IF EXISTS (SELECT 1 FROM bill b WHERE b.visit_id = NEW.visit_id AND b.status IN ('ISSUED','PAID')) THEN
    RAISE EXCEPTION 'visit % has a bill: its adjustments are frozen', NEW.visit_id
      USING ERRCODE = 'check_violation';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.removed_at IS NOT NULL THEN
      RAISE EXCEPTION 'an adjustment is inserted active';
    END IF;
    IF NEW.order_line_id IS NOT NULL AND NOT EXISTS (
         SELECT 1 FROM order_line ol JOIN orders o ON o.id = ol.order_id
         WHERE ol.id = NEW.order_line_id AND o.visit_id = NEW.visit_id) THEN
      RAISE EXCEPTION 'the order line does not belong to visit %', NEW.visit_id
        USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.removed_at IS NOT NULL OR NEW.removed_at IS NULL
     OR (to_jsonb(NEW) - removal) IS DISTINCT FROM (to_jsonb(OLD) - removal) THEN
    RAISE EXCEPTION 'an adjustment can only be removed, once';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER visit_adjustment_change BEFORE INSERT OR UPDATE OR DELETE ON visit_adjustment
FOR EACH ROW EXECUTE FUNCTION visit_adjustment_guard();

-- A share link is revoked once and nothing else about it changes.
CREATE FUNCTION bill_share_link_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'bill_share_link rows are never deleted';
  END IF;
  IF OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL
     OR (to_jsonb(NEW) - 'revoked_at') IS DISTINCT FROM (to_jsonb(OLD) - 'revoked_at') THEN
    RAISE EXCEPTION 'a share link can only be revoked, once';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER bill_share_link_change BEFORE UPDATE OR DELETE ON bill_share_link
FOR EACH ROW EXECUTE FUNCTION bill_share_link_guard();

-- The ledgers of this phase: the existing append-only trigger, which fires for the owner too.
CREATE TRIGGER bill_line_append_only BEFORE UPDATE OR DELETE ON bill_line
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER bill_tax_group_append_only BEFORE UPDATE OR DELETE ON bill_tax_group
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER bill_adjustment_append_only BEFORE UPDATE OR DELETE ON bill_adjustment
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER credit_note_append_only BEFORE UPDATE OR DELETE ON credit_note
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER payment_append_only BEFORE UPDATE OR DELETE ON payment
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER tip_append_only BEFORE UPDATE OR DELETE ON tip
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER tip_share_append_only BEFORE UPDATE OR DELETE ON tip_share
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();

-- ---------------------------------------------------------------------------------------------
-- Row-level security. Reading a bill needs only the tenant (the guest at the table reads theirs);
-- writing anything needs a signed-in member of the tenant. Tips, number series and share links
-- are staff-only for reading too.
-- ---------------------------------------------------------------------------------------------
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['visit_adjustment','bill','bill_line','bill_tax_group','bill_adjustment',
                           'credit_note','payment'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY tenant_read ON %I FOR SELECT USING (tenant_id = app_tenant())', t);
    EXECUTE format('CREATE POLICY staff_insert ON %I FOR INSERT WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant())', t);
    EXECUTE format('CREATE POLICY staff_update ON %I FOR UPDATE USING (tenant_id = app_tenant() AND app_staff_in_tenant()) WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant())', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['invoice_series','tip','tip_share','bill_share_link'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY staff_only ON %I USING (tenant_id = app_tenant() AND app_staff_in_tenant()) WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant())', t);
  END LOOP;
END $$;

-- Privileges. Migration 008 gives the API role full DML on every new table: take back everything
-- the API must not be able to do, then grant the few columns that change.
REVOKE UPDATE, DELETE ON visit_adjustment, invoice_series, bill, bill_line, bill_tax_group, bill_adjustment,
  credit_note, payment, tip, tip_share, bill_share_link FROM dinebridge_app;
GRANT UPDATE (removed_at, removed_by_id) ON visit_adjustment TO dinebridge_app;
GRANT UPDATE (next_serial) ON invoice_series TO dinebridge_app;
GRANT UPDATE (status, paid_at, voided_at, voided_by_id, void_reason) ON bill TO dinebridge_app;
GRANT UPDATE (revoked_at) ON bill_share_link TO dinebridge_app;

INSERT INTO schema_migration(version) VALUES ('023_billing_documents');
COMMIT;
```

- [ ] **Step 5: Run**

Run: `uv run pytest tests/test_billing_schema.py tests/test_isolation.py -q`
Expected: every test passes (`tests/test_billing_schema.py`: 21 passed).

Run: `uv run pytest -q`
Expected: every test passes.

Checked while writing this plan: the migration parses, including its eleven PL/pgSQL bodies; the expressions the triggers rely on were run on the development database (`to_jsonb(row) - text[]`, `jsonb IS DISTINCT FROM`, `xid8` comparison, the row-value `IN` list, and the year arithmetic of `format_document_number`: 2026 gives `2627`, 2099 gives `9900`); the figures of `BASE` and `DISCOUNTED` in `tests/billing.py` were recomputed with `tax.compute`. **Unverified:** the migration has not been applied and none of these fourteen tests has run. They are the first proof of the triggers; read each failure for which of the two is wrong. A wrong row that is accepted is a hole in the migration: fix the migration.

- [ ] **Step 6: Commit**

```bash
git add db/migrations/023_billing_documents.sql tests/billing.py tests/test_billing_schema.py tests/test_isolation.py
git commit -m "feat(billing): bill, number series, adjustment, payment, tip and share-link tables with their guards"
```

---

### Task 5: Consistency checks, guards and resolvers

The row constraints of Task 4 keep one row honest. This migration keeps rows honest with each other: lines, adjustments, tax groups, payments and the credit note of a bill must add up, or the transaction that wrote them cannot commit.

**How it works.** One set-returning function, `billing_violations(p_bill)`, runs the spec's checks C1 to C11 as queries and returns a row per violation. `bill_assert_consistent(bill)` raises on the first row; deferred constraint triggers on `bill`, `payment` and `credit_note` call it at commit; `billing_integrity_report()` is the same function over every bill plus the checks that span documents (S1 to S4). There is one implementation of each check, so the commit-time check and the scheduled report cannot drift apart.

Three things differ from the spec's text (the spec is updated):

- `bill_line`, `bill_tax_group` and `bill_adjustment` need no deferred trigger of their own: their rows can only be written in the transaction that inserts their bill (`bill_child_guard`, Task 4), and that insert queues the bill's check.
- Two guards are added. `order_line_billed` refuses any change of an order line's quantities or prices, and any new line, while its visit has a bill in force: this is what makes "phase 3's undo is refused while a bill is issued" true for every code path, present and future. `dining_visit_billing` (deferred) holds a visit with an issued bill in `CHECKOUT` and lets a visit with billable units close only with a paid bill or an external `closure_record`.
- S2 does not need to know when an outlet switched modes: every closed visit with billable units has a paid bill or a `closure_record`, in either mode.

**Deferred triggers and the test suite.** A test runs in one transaction that never commits, so deferred triggers fire only when asked to: `billing.flush_constraints()` (`SET CONSTRAINTS ALL IMMEDIATE`), and once more when the test ends, because Django checks constraints before it rolls a test back. A test that leaves an inconsistent bill behind therefore fails at teardown; the tests below put every wrong row inside a savepoint that is rolled back. The services of Tasks 8 to 10 also call `bill_assert_consistent` themselves before they return, so a failure names its bill inside the request instead of at commit.

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| `resolve_entity` knows `bill`, `payment`, `adjustment`, `tax_category` and still every earlier kind | `test_new_entity_kinds_resolve_to_their_tenant_and_outlet` |
| `resolve_bill_share` answers only for a link that is neither expired nor revoked; definer, `search_path` pinned, executable by the API role only | `test_a_share_token_resolves_only_while_it_is_neither_expired_nor_revoked` |
| C1 to C9: one deliberately wrong row each cannot commit | `test_a_hand_made_inconsistent_bill_cannot_commit` |
| C10: no credit note on an unpaid bill (Task 4's `credit_note_guard`); C11: no order line changes under a bill | `test_a_payment_row_is_a_receipt_a_reversal_or_a_refund_and_says_which` (Task 4), `test_no_unit_moves_and_none_is_added_while_a_bill_is_in_force` |
| A failed check has SQLSTATE `DB001`, names the check and the bill, keeps figures in `DETAIL`; the API logs it as critical without them | `test_the_failed_check_is_reported_without_figures_in_the_message` |
| A visit keeps step with its bill | `test_a_visit_keeps_step_with_its_bill` |
| The report is empty for consistent books and names the check and the bill otherwise | `test_the_integrity_report_is_empty_for_consistent_books_and_names_what_is_wrong` |

**Files:**
- Create: `db/migrations/024_billing_functions.sql`, `db/rollback/024_disable_billing_consistency.sql`
- Modify: `api/security/policy.py`, `api/errors.py`, `tests/test_billing_schema.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_billing_schema.py`:

```python
# --- consistency, guards and resolvers (migration 024) -----------------------------------------

def test_new_entity_kinds_resolve_to_their_tenant_and_outlet(alpha):
    visit_id, bill_id = billed(alpha, discount=True)
    payment_id = billing.raw_payment(alpha, bill_id, 10000)
    adjustment_id = one("SELECT id FROM visit_adjustment")["id"]
    category_id = billing.category(alpha)
    set_ctx()   # resolvers work before any context exists
    at_outlet = {"tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "brand_id": None}
    for kind, entity_id in (("bill", bill_id), ("payment", payment_id), ("adjustment", adjustment_id)):
        assert one("SELECT * FROM resolve_entity(%s, %s)", [kind, entity_id]) == at_outlet, kind
    assert one("SELECT * FROM resolve_entity('tax_category', %s)", [category_id]) == {
        "tenant_id": alpha.tenant_id, "outlet_id": None, "brand_id": None}
    # Every earlier kind is still there: the function is one CASE and was restated in full.
    assert one("SELECT * FROM resolve_entity('visit', %s)", [visit_id]) == at_outlet
    assert one("SELECT outlet_id FROM resolve_entity('table', %s)", [alpha.table_id])["outlet_id"] == alpha.outlet_id
    assert one("SELECT brand_id FROM resolve_entity('item', %s)", [alpha.item_id])["brand_id"] == alpha.brand_id
    assert one("SELECT * FROM resolve_entity('bill', %s)", [visit_id]) is None


def test_a_share_token_resolves_only_while_it_is_neither_expired_nor_revoked(alpha):
    visit_id, bill_id = billed(alpha)

    def link(token, created="now()", expires="now() + interval '30 days'"):
        return one(f"""INSERT INTO bill_share_link(tenant_id, outlet_id, bill_id, token_hash, created_by_id,
                                                   created_at, expires_at)
                       VALUES (%s, %s, %s, sha256(%s::bytea), %s, {created}, {expires}) RETURNING id""",
                   [alpha.tenant_id, alpha.outlet_id, bill_id, token, alpha.owner_id])["id"]

    def resolve(token):
        set_ctx()   # the public route has no context yet
        found = one("SELECT tenant_id, bill_id FROM resolve_bill_share(sha256(%s::bytea))", [token])
        set_ctx(alpha.tenant_id, alpha.owner_id)
        return found

    live = link(b"live-token")
    link(b"old-token", created="now() - interval '31 days'", expires="now() - interval '1 day'")
    assert resolve(b"live-token") == {"tenant_id": alpha.tenant_id, "bill_id": bill_id}
    assert resolve(b"old-token") is None and resolve(b"never-issued") is None
    execute("UPDATE bill_share_link SET revoked_at = now() WHERE id = %s", [live])
    assert resolve(b"live-token") is None
    row = one("""SELECT has_function_privilege('dinebridge_app', p.oid, 'EXECUTE') AS app,
                        has_function_privilege('public', p.oid, 'EXECUTE') AS everyone, p.prosecdef, p.proconfig
                 FROM pg_proc p WHERE p.oid = 'resolve_bill_share(bytea)'::regprocedure""")
    assert row == {"app": True, "everyone": False, "prosecdef": True, "proconfig": ["search_path=public, pg_temp"]}


def tampered(bill_id, expected, change):
    """Apply change() to a consistent bill: the named checks now fail, and so would the commit.
    Everything is rolled back, so the next case starts from the consistent bill again."""
    with pytest.raises(DatabaseError), transaction.atomic():
        change()
        assert expected <= billing.violations(bill_id), (expected, billing.violations(bill_id))
        billing.flush_constraints()
    assert billing.violations(bill_id) == set()


def test_a_hand_made_inconsistent_bill_cannot_commit(alpha):
    """C1 to C9 of the design, section 9: one deliberately wrong row each."""
    guest = Client()
    first = scan_and_order(guest, alpha, key="first-order")
    second = scan_and_order(guest, alpha, key="second-order")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    line_id, cancelled_line = first["lines"][0]["id"], second["lines"][0]["id"]
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(line_id, alpha.owner_id, state, 2, revision, "")
    staff.progress_line(cancelled_line, alpha.owner_id, "CANCELLED", 2, 1, "Ordered twice", "QUEUED")
    visit_id = first["visit_id"]
    staff.start_checkout(visit_id, alpha.owner_id)
    scope = {"tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id}
    # Three adjustments that were removed again before the bill: the wrong rows below point at them.
    spare = {}
    for kind, columns in (("LINE_DISCOUNT", {"order_line_id": line_id, "method": "FIXED", "value_paise": 100}),
                          ("BILL_DISCOUNT", {"method": "FIXED", "value_paise": 100}),
                          ("SERVICE_CHARGE", {"method": "PERCENT", "value_bp": 1000})):
        spare[kind] = adjustment(alpha, visit_id, kind=kind, **columns)
    execute("UPDATE visit_adjustment SET removed_at = now(), removed_by_id = %s", [alpha.owner_id])

    bill_id = billing.raw_bill(alpha, visit_id)
    bill_line = one("SELECT id FROM bill_line WHERE bill_id = %s", [bill_id])["id"]
    assert billing.violations(bill_id) == set()
    billing.flush_constraints()   # the consistent bill passes the commit-time check

    def applied(kind, **columns):
        billing.insert("bill_adjustment", {
            **scope, "bill_id": bill_id, "kind": kind, "amount_paise": 100, "granted_by_id": alpha.owner_id,
            "granted_at": "2026-12-02T10:00:00+00:00", "visit_adjustment_id": spare[kind], **columns})

    def group(rate_bp, **amounts):
        billing.insert("bill_tax_group", {
            **scope, "bill_id": bill_id, "rate_bp": rate_bp, "hsn_sac": "996331", "base_paise": 0,
            "service_charge_share_paise": 0, "taxable_paise": 0, "cgst_paise": 0, "sgst_paise": 0,
            "utgst_paise": 0, **amounts}, returning="bill_id")

    tampered(bill_id, {"C1", "C4", "C11"}, lambda: billing.insert("bill_line", {
        **scope, "bill_id": bill_id, "line_no": 2, "order_line_id": cancelled_line, "item_name": "Biryani",
        "variant_name": "Regular", "tax_category_id": billing.category(alpha), "hsn_sac": "996331",
        "tax_rate_bp": 500, "unit_price_paise": 29900, "quantity": 1, "gross_paise": 29900,
        "line_discount_paise": 0, "bill_discount_share_paise": 0, "net_paise": 29900}))
    tampered(bill_id, {"C2"}, lambda: applied("LINE_DISCOUNT", bill_line_id=bill_line, method="FIXED", value_paise=100))
    tampered(bill_id, {"C3"}, lambda: applied("BILL_DISCOUNT", method="FIXED", value_paise=100))
    tampered(bill_id, {"C5"}, lambda: applied("SERVICE_CHARGE", method="PERCENT", value_bp=1000))
    tampered(bill_id, {"C6"}, lambda: group(1200))
    tampered(bill_id, {"C6", "C7", "C8"}, lambda: group(1800, cgst_paise=5, sgst_paise=5))
    tampered(bill_id, {"C7", "C8"}, lambda: group(1800, taxable_paise=100))
    tampered(bill_id, {"C9"}, lambda: billing.raw_payment(alpha, bill_id, billing.BASE["total_paise"] + 1))
    tampered(bill_id, {"C9"}, lambda: (execute(VOID, [alpha.owner_id, bill_id]),
                                       billing.raw_payment(alpha, bill_id, 100)))
    # Paying in full without marking the bill PAID is as wrong as marking it PAID without the money.
    tampered(bill_id, {"C9"}, lambda: billing.raw_payment(alpha, bill_id, billing.BASE["total_paise"]))
    tampered(bill_id, {"C9"}, lambda: execute("UPDATE bill SET status = 'PAID', paid_at = now() WHERE id = %s", [bill_id]))


def test_the_failed_check_is_reported_without_figures_in_the_message(alpha, caplog):
    visit_id, bill_id = billed(alpha)
    with transaction.atomic():
        billing.raw_payment(alpha, bill_id, billing.BASE["total_paise"] + 1)
        with pytest.raises(DatabaseError) as caught, transaction.atomic():
            execute("SELECT bill_assert_consistent(%s)", [bill_id])
        transaction.set_rollback(True)
    error = caught.value.__cause__
    assert error.sqlstate == "DB001"
    assert error.diag.message_primary == f"billing consistency check C9 failed for bill {bill_id}"
    assert "62801" in error.diag.message_detail and "62801" not in error.diag.message_primary
    # The API answers 500 and logs it as critical: a bug, not a user error. The figures stay out of the log.
    caplog.set_level(logging.CRITICAL, logger="api.errors")
    assert exception_handler(caught.value, {}) is None
    assert f"check C9 failed for bill {bill_id}" in caplog.text and "62801" not in caplog.text


def test_no_unit_moves_and_none_is_added_while_a_bill_is_in_force(alpha):
    visit_id, bill_id = billed(alpha)
    line = one("SELECT ol.id, ol.order_id FROM order_line ol JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = %s",
               [visit_id])
    refused("UPDATE order_line SET served_qty = 1, ready_qty = 1 WHERE id = %s", [line["id"]])
    refused("UPDATE order_line SET cancelled_qty = 2, served_qty = 0 WHERE id = %s", [line["id"]])
    refused("UPDATE order_line SET base_unit_paise = 1 WHERE id = %s", [line["id"]])
    refused("""INSERT INTO order_line(tenant_id, outlet_id, order_id, offering_id, item_name_snapshot,
                                      variant_name_snapshot, dietary_type_snapshot, base_unit_paise, quantity,
                                      queued_qty, estimate_min_minutes_snapshot, estimate_max_minutes_snapshot)
               VALUES (%s, %s, %s, %s, 'Late dish', 'Regular', 'UNSPECIFIED', 100, 1, 1, 0, 10)""",
            [alpha.tenant_id, alpha.outlet_id, line["order_id"], alpha.offering_id])
    assert execute("UPDATE order_line SET notes = 'Extra plates', updated_at = now() WHERE id = %s", [line["id"]]) == 1
    execute(VOID, [alpha.owner_id, bill_id])   # with the bill void the order can change again
    assert execute("UPDATE order_line SET served_qty = 1, ready_qty = 1 WHERE id = %s", [line["id"]]) == 1


def test_a_visit_keeps_step_with_its_bill(alpha):
    visit_id, bill_id = billed(alpha)
    reopen = "UPDATE dining_visit SET status = 'OPEN', checkout_at = NULL, revision = revision + 1 WHERE id = %s"
    close = "UPDATE dining_visit SET status = 'CLOSED', closed_at = now(), revision = revision + 1 WHERE id = %s"
    for statement in (reopen, close):   # an issued bill holds the visit in checkout
        with pytest.raises(DatabaseError), transaction.atomic():
            execute(statement, [visit_id])
            billing.flush_constraints()
    execute(VOID, [alpha.owner_id, bill_id])
    with pytest.raises(DatabaseError), transaction.atomic():   # billable units, no paid bill, no external record
        execute(close, [visit_id])
        billing.flush_constraints()
    with transaction.atomic():   # back to ordering is fine once the bill is void
        execute(reopen, [visit_id])
        billing.flush_constraints()
        transaction.set_rollback(True)
    paid = billing.raw_bill(alpha, visit_id)
    billing.raw_payment(alpha, paid, billing.BASE["total_paise"], key="raw-payment-2")
    execute("UPDATE bill SET status = 'PAID', paid_at = now() WHERE id = %s", [paid])
    execute(close, [visit_id])
    billing.flush_constraints()   # a paid bill closes the visit


def test_the_integrity_report_is_empty_for_consistent_books_and_names_what_is_wrong(alpha):
    bill_id = billing.raw_settled_bill(alpha, billing.served_visit(alpha)["visit_id"])
    set_ctx(alpha.tenant_id, alpha.owner_id)
    report = "SELECT bill_id, check_name FROM billing_integrity_report()"
    assert all_rows(report) == []
    tip_id = one("SELECT id FROM tip")["id"]
    with transaction.atomic():
        execute("""INSERT INTO tip_share(tenant_id, outlet_id, tip_id, staff_user_id, amount_paise, basis)
                   SELECT tenant_id, outlet_id, id, %s, 1, 'MANUAL' FROM tip WHERE id = %s""",
                [make_staff(alpha, "WAITER", "extra@alpha.invalid")[0], tip_id])
        billing.raw_payment(alpha, bill_id, 100, key="raw-payment-3")
        assert sorted((row["bill_id"], row["check_name"]) for row in all_rows(report)) == [
            (bill_id, "C9"), (bill_id, "S4")]
        transaction.set_rollback(True)
    assert all_rows(report) == []
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_billing_schema.py -q`
Expected: the seven new tests fail: `unknown entity kind bill`, `function resolve_bill_share(bytea) does not exist`, `function billing_violations(uuid) does not exist`, and the guard tests because the wrong statements are accepted.

- [ ] **Step 3: The migration**

`db/migrations/024_billing_functions.sql`:

```sql
BEGIN;
-- Triggers on order_line and dining_visit, two busy tables: give up rather than queue behind a
-- long transaction and stall ordering.
SET LOCAL lock_timeout = '5s';

-- ---------------------------------------------------------------------------------------------
-- Cross-row consistency. One set-based query answers both questions: "is this bill consistent?"
-- (p_bill given: the commit-time check) and "is every bill consistent?" (p_bill NULL: the report).
-- One row per violation. C1-C11 are the checks of the design, section 9.
-- SECURITY INVOKER: under the API role it sees, like the transaction that calls it, one tenant.
-- ---------------------------------------------------------------------------------------------
CREATE FUNCTION billing_violations(p_bill uuid DEFAULT NULL)
RETURNS TABLE(bill_id uuid, check_name text, expected text, actual text)
LANGUAGE sql STABLE AS $$
  WITH b AS (
    SELECT * FROM bill WHERE p_bill IS NULL OR id = p_bill
  ), line AS (
    SELECT l.bill_id, count(*) AS n, sum(l.gross_paise) AS gross, sum(l.line_discount_paise) AS line_discount,
           sum(l.bill_discount_share_paise) AS bill_discount, sum(l.net_paise) AS net
    FROM bill_line l WHERE p_bill IS NULL OR l.bill_id = p_bill GROUP BY l.bill_id
  ), adj AS (
    SELECT a.bill_id,
           coalesce(sum(a.amount_paise) FILTER (WHERE a.kind IN ('LINE_DISCOUNT','COMPLIMENTARY')), 0) AS line_discount,
           coalesce(sum(a.amount_paise) FILTER (WHERE a.kind = 'BILL_DISCOUNT'), 0) AS bill_discount,
           coalesce(sum(a.amount_paise) FILTER (WHERE a.kind = 'SERVICE_CHARGE'), 0) AS service_charge
    FROM bill_adjustment a WHERE p_bill IS NULL OR a.bill_id = p_bill GROUP BY a.bill_id
  ), grp AS (
    SELECT g.bill_id, sum(g.service_charge_share_paise) AS service_charge, sum(g.taxable_paise) AS taxable,
           sum(g.cgst_paise) AS cgst, sum(g.sgst_paise) AS sgst, sum(g.utgst_paise) AS utgst
    FROM bill_tax_group g WHERE p_bill IS NULL OR g.bill_id = p_bill GROUP BY g.bill_id
  ), group_lines AS (
    SELECT l.bill_id, l.tax_rate_bp AS rate_bp, l.hsn_sac, sum(l.net_paise) AS net
    FROM bill_line l WHERE p_bill IS NULL OR l.bill_id = p_bill GROUP BY l.bill_id, l.tax_rate_bp, l.hsn_sac
  ), pay AS (
    SELECT p.bill_id, sum(p.amount_paise) AS paid
    FROM payment p WHERE p_bill IS NULL OR p.bill_id = p_bill GROUP BY p.bill_id
  ), f AS (
    SELECT b.*, coalesce(line.n, 0) AS line_count, coalesce(line.gross, 0) AS line_gross,
           coalesce(line.line_discount, 0) AS line_line_discount, coalesce(line.bill_discount, 0) AS line_bill_discount,
           coalesce(line.net, 0) AS line_net,
           coalesce(adj.line_discount, 0) AS adj_line_discount, coalesce(adj.bill_discount, 0) AS adj_bill_discount,
           coalesce(adj.service_charge, 0) AS adj_service_charge,
           coalesce(grp.service_charge, 0) AS grp_service_charge, coalesce(grp.taxable, 0) AS grp_taxable,
           coalesce(grp.cgst, 0) AS grp_cgst, coalesce(grp.sgst, 0) AS grp_sgst, coalesce(grp.utgst, 0) AS grp_utgst,
           coalesce(pay.paid, 0) AS paid, cn.id AS note_id, coalesce(cn.total_paise, 0) AS credited
    FROM b LEFT JOIN line ON line.bill_id = b.id LEFT JOIN adj ON adj.bill_id = b.id
    LEFT JOIN grp ON grp.bill_id = b.id LEFT JOIN pay ON pay.bill_id = b.id
    LEFT JOIN credit_note cn ON cn.bill_id = b.id
  )
  SELECT f.id, 'C1', f.gross_paise::text, f.line_gross::text FROM f WHERE f.line_gross <> f.gross_paise
  UNION ALL
  SELECT f.id, 'C2', f.line_discount_paise::text, f.line_line_discount || ' on lines, ' || f.adj_line_discount || ' in adjustments'
  FROM f WHERE f.line_line_discount <> f.line_discount_paise OR f.adj_line_discount <> f.line_discount_paise
  UNION ALL
  SELECT f.id, 'C3', f.bill_discount_paise::text, f.line_bill_discount || ' on lines, ' || f.adj_bill_discount || ' in adjustments'
  FROM f WHERE f.line_bill_discount <> f.bill_discount_paise OR f.adj_bill_discount <> f.bill_discount_paise
  UNION ALL
  SELECT f.id, 'C4', f.net_paise::text, f.line_net::text FROM f WHERE f.line_net <> f.net_paise
  UNION ALL
  SELECT f.id, 'C5', f.service_charge_paise::text, f.adj_service_charge || ' in adjustments, ' || f.grp_service_charge || ' in groups'
  FROM f WHERE f.adj_service_charge <> f.service_charge_paise OR f.grp_service_charge <> f.service_charge_paise
  UNION ALL
  -- C6: every group is its lines plus its share of the service charge; every line has a group.
  SELECT g.bill_id, 'C6', (coalesce(gl.net, 0) + g.service_charge_share_paise)::text, g.base_paise::text
  FROM bill_tax_group g
  LEFT JOIN group_lines gl ON gl.bill_id = g.bill_id AND gl.rate_bp = g.rate_bp AND gl.hsn_sac = g.hsn_sac
  WHERE (p_bill IS NULL OR g.bill_id = p_bill)
    AND (gl.bill_id IS NULL OR g.base_paise <> gl.net + g.service_charge_share_paise)
  UNION ALL
  SELECT gl.bill_id, 'C6', 'a tax group for rate ' || gl.rate_bp || ' and ' || gl.hsn_sac, 'none'
  FROM group_lines gl
  WHERE NOT EXISTS (SELECT 1 FROM bill_tax_group g
                    WHERE g.bill_id = gl.bill_id AND g.rate_bp = gl.rate_bp AND g.hsn_sac = gl.hsn_sac)
  UNION ALL
  -- C7: the tax of each group, recomputed. Integer division of non-negative numbers is rhu().
  SELECT g.bill_id, 'C7', 'taxable ' || x.taxable || ', each half ' || x.half,
         'taxable ' || g.taxable_paise || ', CGST ' || g.cgst_paise || ', SGST ' || g.sgst_paise || ', UTGST ' || g.utgst_paise
  FROM bill_tax_group g JOIN b ON b.id = g.bill_id
  CROSS JOIN LATERAL (
    SELECT CASE WHEN b.prices_include_tax
                THEN (2 * g.base_paise * (g.rate_bp / 2) + 10000 + g.rate_bp) / (2 * (10000 + g.rate_bp))
                ELSE (2 * g.base_paise * (g.rate_bp / 2) + 10000) / 20000 END AS half
  ) h
  CROSS JOIN LATERAL (
    SELECT h.half, CASE WHEN b.prices_include_tax THEN g.base_paise - 2 * h.half ELSE g.base_paise END AS taxable
  ) x
  WHERE g.taxable_paise <> x.taxable OR g.cgst_paise <> x.half
     OR g.sgst_paise <> CASE WHEN b.uses_utgst THEN 0 ELSE x.half END
     OR g.utgst_paise <> CASE WHEN b.uses_utgst THEN x.half ELSE 0 END
     OR (b.seller_registration_type <> 'REGULAR' AND g.rate_bp <> 0)
  UNION ALL
  SELECT f.id, 'C8', f.taxable_paise || '/' || f.cgst_paise || '/' || f.sgst_paise || '/' || f.utgst_paise,
         f.grp_taxable || '/' || f.grp_cgst || '/' || f.grp_sgst || '/' || f.grp_utgst
  FROM f WHERE (f.grp_taxable, f.grp_cgst, f.grp_sgst, f.grp_utgst)
               IS DISTINCT FROM (f.taxable_paise, f.cgst_paise, f.sgst_paise, f.utgst_paise)
  UNION ALL
  -- C9: what was paid, against the state. A bill of zero is settled in the transaction that issues it.
  SELECT f.id, 'C9', f.status || ' with total ' || f.total_paise || ' and credited ' || f.credited, f.paid::text
  FROM f WHERE NOT CASE f.status WHEN 'ISSUED' THEN f.paid >= 0 AND f.paid < f.total_paise
                                 WHEN 'PAID' THEN f.paid = f.total_paise - f.credited
                                 ELSE f.paid = 0 END
  UNION ALL
  SELECT f.id, 'C10', 'a credit note only on a PAID bill', f.status FROM f WHERE f.note_id IS NOT NULL AND f.status <> 'PAID'
  UNION ALL
  SELECT f.id, 'C11', 'at least one line', '0' FROM f WHERE f.line_count = 0
  UNION ALL
  -- C11: while a bill is in force its lines still say what the order lines say, all of it served.
  SELECT l.bill_id, 'C11', 'order line ' || ol.id || ': ' || (ol.quantity - ol.cancelled_qty) || ' billable, all served, of this visit',
         l.quantity || ' billed, ' || ol.served_qty || ' served'
  FROM bill_line l JOIN b ON b.id = l.bill_id
  JOIN order_line ol ON ol.id = l.order_line_id JOIN orders o ON o.id = ol.order_id
  WHERE b.status <> 'VOID'
    AND (o.visit_id <> b.visit_id OR l.quantity <> ol.quantity - ol.cancelled_qty
         OR ol.served_qty <> ol.quantity - ol.cancelled_qty)
  UNION ALL
  SELECT b.id, 'C11', 'a bill line for order line ' || ol.id, 'none'
  FROM b JOIN orders o ON o.visit_id = b.visit_id JOIN order_line ol ON ol.order_id = o.id
  WHERE b.status <> 'VOID' AND ol.quantity > ol.cancelled_qty
    AND NOT EXISTS (SELECT 1 FROM bill_line l WHERE l.bill_id = b.id AND l.order_line_id = ol.id)
$$;

-- Raises on the first violation. SQLSTATE DB001 is what the API logs as critical: it means a bug,
-- not a user error. The figures go into DETAIL, which the API never logs.
CREATE FUNCTION bill_assert_consistent(p_bill uuid) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  v record;
BEGIN
  SELECT * INTO v FROM billing_violations(p_bill) LIMIT 1;
  IF FOUND THEN
    RAISE EXCEPTION 'billing consistency check % failed for bill %', v.check_name, p_bill
      USING ERRCODE = 'DB001', DETAIL = format('expected %s, found %s', v.expected, v.actual);
  END IF;
END $$;

-- TG_ARGV[0]: the column of the changed row that holds the bill's ID.
CREATE FUNCTION bill_consistency_trigger() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM bill_assert_consistent((to_jsonb(NEW) ->> TG_ARGV[0])::uuid);
  RETURN NULL;
END $$;

-- Deferred: they run once the transaction has written everything, just before it commits.
-- bill_line, bill_tax_group and bill_adjustment need none of their own: their rows can only be
-- written in the transaction that inserts the bill (bill_child_guard), whose trigger this is.
CREATE CONSTRAINT TRIGGER bill_consistent AFTER INSERT OR UPDATE ON bill
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION bill_consistency_trigger('id');
CREATE CONSTRAINT TRIGGER payment_consistent AFTER INSERT ON payment
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION bill_consistency_trigger('bill_id');
CREATE CONSTRAINT TRIGGER credit_note_consistent AFTER INSERT ON credit_note
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION bill_consistency_trigger('bill_id');

-- The shares of a tip add up to the tip. TG_ARGV[0]: the column that holds the tip's ID.
CREATE FUNCTION tip_shares_trigger() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  v_tip uuid := (to_jsonb(NEW) ->> TG_ARGV[0])::uuid;
  v_amount bigint;
  v_shared bigint;
BEGIN
  SELECT amount_paise INTO v_amount FROM tip WHERE id = v_tip;
  IF FOUND THEN
    SELECT coalesce(sum(amount_paise), 0) INTO v_shared FROM tip_share WHERE tip_id = v_tip;
    IF v_shared <> v_amount THEN
      RAISE EXCEPTION 'the shares of tip % do not add up to it', v_tip USING ERRCODE = 'DB001';
    END IF;
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER tip_shared AFTER INSERT ON tip
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION tip_shares_trigger('id');
CREATE CONSTRAINT TRIGGER tip_share_shared AFTER INSERT ON tip_share
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION tip_shares_trigger('tip_id');

-- ---------------------------------------------------------------------------------------------
-- The visit and its order lines while a bill is in force.
-- ---------------------------------------------------------------------------------------------
-- A visit that has billable units closes only with an external attestation (closure_record) or a
-- PAID bill, and a visit with an ISSUED bill stays in CHECKOUT. Deferred: it looks at the visit
-- as the transaction leaves it.
CREATE FUNCTION dining_visit_billing_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  v_status text;
BEGIN
  SELECT status INTO v_status FROM dining_visit WHERE id = NEW.id;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  IF v_status = 'CLOSED'
     AND NOT EXISTS (SELECT 1 FROM closure_record c WHERE c.visit_id = NEW.id)
     AND NOT EXISTS (SELECT 1 FROM bill b WHERE b.visit_id = NEW.id AND b.status = 'PAID')
     AND EXISTS (SELECT 1 FROM order_line ol JOIN orders o ON o.id = ol.order_id
                 WHERE o.visit_id = NEW.id AND ol.quantity > ol.cancelled_qty) THEN
    RAISE EXCEPTION 'visit % has billable units: it closes with a paid bill or an external bill record', NEW.id
      USING ERRCODE = 'DB001';
  END IF;
  IF v_status <> 'CHECKOUT'
     AND EXISTS (SELECT 1 FROM bill b WHERE b.visit_id = NEW.id AND b.status = 'ISSUED') THEN
    RAISE EXCEPTION 'visit % has an issued bill: it stays in checkout until the bill is paid or void', NEW.id
      USING ERRCODE = 'DB001';
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER dining_visit_billing AFTER UPDATE OF status ON dining_visit
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION dining_visit_billing_guard();

-- No unit of a visit moves, and none is added, while the visit has a bill in force. The API
-- refuses first, with a 409 (api/billing/guard.py); this is the backstop for every other path.
CREATE FUNCTION order_line_billed_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE'
     AND (NEW.order_id, NEW.quantity, NEW.queued_qty, NEW.preparing_qty, NEW.ready_qty, NEW.served_qty,
          NEW.cancelled_qty, NEW.base_unit_paise, NEW.modifier_unit_paise)
         IS NOT DISTINCT FROM
         (OLD.order_id, OLD.quantity, OLD.queued_qty, OLD.preparing_qty, OLD.ready_qty, OLD.served_qty,
          OLD.cancelled_qty, OLD.base_unit_paise, OLD.modifier_unit_paise) THEN
    RETURN NEW;
  END IF;
  IF EXISTS (SELECT 1 FROM orders o JOIN bill b ON b.visit_id = o.visit_id
             WHERE o.id = NEW.order_id AND b.status IN ('ISSUED','PAID')) THEN
    RAISE EXCEPTION 'order line % belongs to a visit with a bill: void the bill before changing the order', NEW.id
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER order_line_billed BEFORE INSERT OR UPDATE ON order_line
FOR EACH ROW EXECUTE FUNCTION order_line_billed_guard();

-- ---------------------------------------------------------------------------------------------
-- The scheduled report: C1-C11 over every bill, plus the checks that span documents.
-- Run it as the owner (ops, backup): the API role would see one tenant at most.
-- ---------------------------------------------------------------------------------------------
CREATE FUNCTION billing_integrity_report()
RETURNS TABLE(bill_id uuid, check_name text, expected text, actual text)
LANGUAGE sql STABLE AS $$
  SELECT v.bill_id, v.check_name, v.expected, v.actual FROM billing_violations(NULL) v
  UNION ALL
  -- S1: the documents of a series are numbered 1 .. next_serial - 1 (the unique key rules out duplicates).
  SELECT NULL::uuid, 'S1', 'series ' || s.id || ': ' || (s.next_serial - 1) || ' documents, the highest ' || (s.next_serial - 1),
         coalesce(d.n, 0) || ' documents, the highest ' || coalesce(d.top, 0)
  FROM invoice_series s
  LEFT JOIN (SELECT docs.series_id, count(*) AS n, max(docs.serial_no) AS top
             FROM (SELECT series_id, serial_no FROM bill
                   UNION ALL SELECT series_id, serial_no FROM credit_note) docs
             GROUP BY docs.series_id) d ON d.series_id = s.id
  WHERE coalesce(d.n, 0) <> s.next_serial - 1 OR coalesce(d.top, 0) <> s.next_serial - 1
  UNION ALL
  -- S2: one bill in force per visit; a closed visit with billable units has a paid bill or an external record.
  SELECT min(b.id::text)::uuid, 'S2', 'one bill in force for visit ' || b.visit_id, count(*)::text
  FROM bill b WHERE b.status <> 'VOID' GROUP BY b.visit_id HAVING count(*) > 1
  UNION ALL
  SELECT NULL::uuid, 'S2', 'visit ' || dv.id || ' closed with a paid bill or an external bill record', 'neither'
  FROM dining_visit dv
  WHERE dv.status = 'CLOSED'
    AND NOT EXISTS (SELECT 1 FROM closure_record c WHERE c.visit_id = dv.id)
    AND NOT EXISTS (SELECT 1 FROM bill b WHERE b.visit_id = dv.id AND b.status = 'PAID')
    AND EXISTS (SELECT 1 FROM order_line ol JOIN orders o ON o.id = ol.order_id
                WHERE o.visit_id = dv.id AND ol.quantity > ol.cancelled_qty)
  UNION ALL
  -- S3: an issued bill belongs to a visit in checkout; a paid bill to a closed visit.
  SELECT b.id, 'S3', CASE b.status WHEN 'ISSUED' THEN 'visit in CHECKOUT' ELSE 'visit CLOSED' END, dv.status
  FROM bill b JOIN dining_visit dv ON dv.id = b.visit_id
  WHERE (b.status = 'ISSUED' AND dv.status <> 'CHECKOUT') OR (b.status = 'PAID' AND dv.status <> 'CLOSED')
  UNION ALL
  -- S4: the shares of every tip add up to it.
  SELECT t.bill_id, 'S4', 'tip ' || t.id || ': ' || t.amount_paise, coalesce(sum(ts.amount_paise), 0)::text
  FROM tip t LEFT JOIN tip_share ts ON ts.tip_id = t.id
  GROUP BY t.id, t.bill_id, t.amount_paise HAVING coalesce(sum(ts.amount_paise), 0) <> t.amount_paise
$$;

-- ---------------------------------------------------------------------------------------------
-- Resolvers: they run as the owner so they can look across tenants before a context exists.
-- ---------------------------------------------------------------------------------------------
-- The bill behind a share link that is neither expired nor revoked. Only the hash is ever stored.
CREATE FUNCTION resolve_bill_share(p_hash bytea) RETURNS TABLE(tenant_id uuid, bill_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT l.tenant_id, l.bill_id FROM bill_share_link l
        WHERE l.token_hash = p_hash AND l.revoked_at IS NULL AND l.expires_at > now() $$;
REVOKE ALL ON FUNCTION resolve_bill_share(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION resolve_bill_share(bytea) TO dinebridge_app;

-- Every kind from migrations 008 and 018, plus 'bill', 'payment', 'adjustment' and 'tax_category'.
-- CREATE OR REPLACE keeps the grants from 008 (EXECUTE for dinebridge_app only).
CREATE OR REPLACE FUNCTION resolve_entity(p_kind text, p_id uuid)
RETURNS TABLE(tenant_id uuid, outlet_id uuid, brand_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  CASE p_kind
    WHEN 'outlet' THEN RETURN QUERY SELECT e.tenant_id, e.id, e.brand_id FROM outlet e WHERE e.id = p_id;
    WHEN 'brand' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.id FROM brand e WHERE e.id = p_id;
    WHEN 'category' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.brand_id FROM menu_category e WHERE e.id = p_id;
    WHEN 'item' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.brand_id FROM menu_item e WHERE e.id = p_id;
    WHEN 'variant' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.brand_id FROM item_variant e WHERE e.id = p_id;
    WHEN 'group' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.brand_id FROM modifier_group e WHERE e.id = p_id;
    WHEN 'table' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM dining_table e WHERE e.id = p_id;
    WHEN 'visit' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM dining_visit e WHERE e.id = p_id;
    WHEN 'order' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM orders e WHERE e.id = p_id;
    WHEN 'line' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM order_line e WHERE e.id = p_id;
    WHEN 'request' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM service_request e WHERE e.id = p_id;
    WHEN 'membership' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM staff_membership e WHERE e.id = p_id;
    WHEN 'delivery' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM delivery_task e WHERE e.id = p_id;
    WHEN 'bill' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM bill e WHERE e.id = p_id;
    WHEN 'payment' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM payment e WHERE e.id = p_id;
    WHEN 'adjustment' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM visit_adjustment e WHERE e.id = p_id;
    WHEN 'tax_category' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, NULL::uuid FROM tax_category e WHERE e.id = p_id;
    ELSE RAISE EXCEPTION 'unknown entity kind %', p_kind;
  END CASE;
END $$;

INSERT INTO schema_migration(version) VALUES ('024_billing_functions');
COMMIT;
```

`resolve_entity` is one `CASE`: the new body restates every kind that exists. Before you run this migration, compare its list with the newest earlier definition (`grep -l "FUNCTION resolve_entity" db/migrations/*.sql | tail -2`): while this plan was written the newest was `018_delivery_task.sql`, with thirteen kinds, and migrations 019 and 020 do not touch the function. If a later migration has added a kind, add it here too.

- [ ] **Step 4: The emergency switch**

`db/rollback/024_disable_billing_consistency.sql`:

```sql
-- Emergency switch, for use only if a false positive of the commit-time checks blocks service:
-- bills cannot be issued or paid although the figures are right. It disables the deferred
-- consistency triggers and nothing else: the guards that keep issued bills from being edited stay.
-- While they are off, run `SELECT * FROM billing_integrity_report()` daily and re-enable them
-- with the same statements and ENABLE in place of DISABLE as soon as the cause is fixed.
BEGIN;
ALTER TABLE bill DISABLE TRIGGER bill_consistent;
ALTER TABLE payment DISABLE TRIGGER payment_consistent;
ALTER TABLE credit_note DISABLE TRIGGER credit_note_consistent;
ALTER TABLE tip DISABLE TRIGGER tip_shared;
ALTER TABLE tip_share DISABLE TRIGGER tip_share_shared;
ALTER TABLE dining_visit DISABLE TRIGGER dining_visit_billing;
COMMIT;
```

- [ ] **Step 5: Names and the critical log line**

In `api/security/policy.py`, replace the last line of `LABELS` (`"delivery": "Delivery task",`) with:

```python
    "delivery": "Delivery task", "bill": "Bill", "payment": "Payment", "adjustment": "Adjustment",
    "tax_category": "Tax category",
```

Replace `api/errors.py` with:

```python
import logging

from django.db import DatabaseError
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)
# Raised by the billing consistency checks of migration 024. It means a bug, never a user error.
BILLING_INCONSISTENT = "DB001"


class DomainError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details


def exception_handler(exc, context):
    if isinstance(exc, DomainError):
        body = {"code": exc.code, "message": exc.message}
        if exc.details is not None:
            body["details"] = exc.details
        response = Response(body, status=exc.status)
        if exc.status == 429 and exc.details and "retry_after" in exc.details:
            response["Retry-After"] = str(exc.details["retry_after"])
        return response
    cause = getattr(exc, "__cause__", None)
    if isinstance(exc, DatabaseError) and getattr(cause, "sqlstate", None) == BILLING_INCONSISTENT:
        # The transaction is rolled back and the request answers 500. The message names the check
        # and the bill; the figures are in the error's DETAIL, which is never logged.
        logger.critical("Billing consistency: %s", cause.diag.message_primary)
    return drf_exception_handler(exc, context)
```

- [ ] **Step 6: Run**

Run: `uv run pytest tests/test_billing_schema.py tests/test_isolation.py -q`
Expected: every test passes (`tests/test_billing_schema.py`: 28 passed).

Run: `uv run pytest -q`
Expected: every test passes. Two things could make an older test fail here, and both would be real findings: a phase 1 to 3 test that closes a visit by SQL without a `closure_record` (none was found), and the seed of `tests/test_isolation.py`, whose raw bill is now checked when that test ends.

Checked while writing this plan: the migration parses, including six PL/pgSQL bodies and the three SQL bodies; the integer arithmetic of C7 was run on the development database against the figures of examples A and B (2778 and 1926); the expected set of failing checks of each wrong row in `test_a_hand_made_inconsistent_bill_cannot_commit` was derived by hand from the queries. **Unverified:** nothing here has run against the new tables. Look in particular at: whether `SELECT * INTO v FROM billing_violations(p_bill) LIMIT 1` plans with index scans once the tables hold data (`EXPLAIN SELECT * FROM billing_violations('<a bill id>')` should show no sequential scan of `bill_line` or `payment`; if it does, the `p_bill IS NULL OR …` filters are being planned generically and the function needs `SET plan_cache_mode = force_custom_plan`); and the exact set of checks each wrong row trips (the test asserts a subset, so an extra check is fine, a missing one is not).

- [ ] **Step 7: Commit**

```bash
git add db/migrations/024_billing_functions.sql db/rollback/024_disable_billing_consistency.sql api/security/policy.py api/errors.py tests/test_billing_schema.py
git commit -m "feat(billing): commit-time consistency checks, the integrity report, bill guards on visits and order lines"
```

---

### Task 6: Legal profile, tax and billing settings over the API

The owner's side of billing: who the seller is, which rate applies, how numbers look, and the switch that makes DineBridge the outlet's billing system. Until an owner uses that switch, the outlet stays in `EXTERNAL` mode and nothing else in this plan changes how it works.

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| Legal profile: owner writes; owner, manager, cashier read; waiter, kitchen and another outlet's manager get 403; the save is audited with the full row before and after and appends `outlet.legal_profile_updated` | `test_the_owner_writes_the_legal_profile_and_only_the_till_reads_it` |
| Optimistic concurrency on `version` | `test_a_save_needs_the_version_the_form_was_loaded_with` |
| GSTIN: check character, state, PAN; typed in lower case is accepted; PAN is filled from it; an unregistered seller has none | `test_the_gstin_is_checked_against_its_check_character_the_state_and_the_pan` |
| Settings: every role reads, the owner writes; audited; `outlet.billing_settings_updated` | `test_every_role_reads_the_settings_and_only_the_owner_changes_them` |
| `DINEBRIDGE` is refused without a profile (409) or a default category (422) | `test_billing_from_dinebridge_stays_off_until_the_profile_and_the_default_category_exist` |
| The mode cannot change while a visit is in checkout (to `DINEBRIDGE`) or a bill is issued (to `EXTERNAL`) | `test_the_mode_cannot_change_under_a_table_that_is_being_billed` |
| A service charge is switched on only with the legal notice acknowledged, and never above 20% | `test_a_service_charge_is_switched_on_only_with_the_notice_acknowledged` |
| Outlets that share a GSTIN need different prefixes; bills and credit notes too | `test_two_outlets_with_one_gstin_need_different_prefixes` |
| Tax categories: a tenant-wide owner creates and renames; the rate is never editable; a category that is an outlet's default cannot be retired | `test_a_tenant_wide_owner_adds_and_renames_tax_categories` |
| A dish's category: owner or manager; another tenant's category is refused; `null` returns it to the outlet default; audited | `test_a_dish_takes_the_outlet_default_unless_it_names_a_category` |
| The public config carries what every bill prints, and never says "prices include GST" for a seller who charges none | `test_the_public_config_says_who_the_seller_is_once_a_profile_exists`, `test_a_composition_seller_never_tells_guests_that_prices_include_gst` |
| 30 configuration writes an hour per person | `test_configuration_writes_are_limited_per_person` |
| Another tenant's outlet or tax category: 403 on all six new route and method combinations | the route sweep, with `tax_category_id` (count 64) |

No `ISSUED` bill is touched by any of this: the profile and the settings are copied onto each bill when it is issued (Task 8).

**Files:**
- Create: `api/billing/config.py`, `api/billing/numbering.py`, `api/billing/serializers.py`, `api/billing/views.py`, `tests/test_billing_config.py`
- Modify: `api/security/limits.py`, `api/serializers.py`, `api/admin_views.py`, `api/views.py`, `api/catalog.py`, `dinebridge/urls.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_billing_config.py`:

```python
"""Legal profile, tax categories and billing settings over the API: who may do what, what is
checked, and that an outlet without a legal profile behaves exactly as before."""
from django.test import Client

from api import staff
from api.db import all_rows, execute, one
from tests import billing
from tests.factory import event_types, member, patch, post, put, set_ctx, sibling_outlet, staff_client

PROFILE = {"registration_type": "REGULAR", "legal_name": "Smoke Foods Private Limited",
           "trade_name": "Smoke Kitchen", "gstin": billing.GSTIN, "fssai_number": billing.FSSAI,
           "address_line1": "12 MG Road", "city": "Bengaluru", "state_code": "29", "pincode": "560001",
           "certificates": [{"label": "Halal", "number": "HC-2291"}]}


def profile_url(r):
    return f"/api/v1/staff/outlets/{r.outlet_id}/legal-profile"


def settings_url(r):
    return f"/api/v1/staff/outlets/{r.outlet_id}/billing-settings"


def version(r):
    set_ctx(r.tenant_id, r.owner_id)
    return one("SELECT version FROM outlet_billing_settings WHERE outlet_id = %s", [r.outlet_id])["version"]


def save(client, r, **fields):
    return patch(client, settings_url(r), {"expected_version": version(r), **fields})


# --- legal profile -----------------------------------------------------------------------------

def test_the_owner_writes_the_legal_profile_and_only_the_till_reads_it(alpha):
    owner = staff_client(alpha.owner_email)
    empty = owner.get(profile_url(alpha)).json()
    assert empty["profile"] is None and empty["suggested_legal_name"] == "alpha foods"
    assert len(empty["states"]) == 36 and {"code": "29", "name": "Karnataka", "uses_utgst": False} in empty["states"]
    for role, name in (("MANAGER", "meera"), ("CASHIER", "kiran")):
        _, client = member(alpha, role, name)
        assert client.get(profile_url(alpha)).status_code == 200, role
        refused = put(client, profile_url(alpha), PROFILE)
        assert (refused.status_code, refused.json()["code"]) == (403, "FORBIDDEN"), role
    for role, name in (("WAITER", "ravi"), ("KITCHEN", "kavya")):
        _, client = member(alpha, role, name)
        assert client.get(profile_url(alpha)).status_code == 403, role
    _, elsewhere = member(sibling_outlet(alpha), "MANAGER", "asha")   # a manager of another outlet
    assert elsewhere.get(profile_url(alpha)).status_code == 403

    saved = put(owner, profile_url(alpha), PROFILE)
    assert saved.status_code == 200, saved.content
    profile = saved.json()["profile"]
    assert profile["version"] == 1 and profile["state_name"] == "Karnataka"
    assert profile["pan"] == "ABCDE1234F"   # characters 3 to 12 of the GSTIN
    assert profile["certificates"] == [{"label": "Halal", "number": "HC-2291"}]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    audit = one("SELECT actor_id, before_state, after_state FROM audit_event WHERE action = 'legal_profile.updated'")
    assert audit["actor_id"] == alpha.owner_id and audit["before_state"] is None
    assert audit["after_state"]["gstin"] == billing.GSTIN and audit["after_state"]["version"] == 1
    assert event_types(alpha)[-1] == "outlet.legal_profile_updated"


def test_a_save_needs_the_version_the_form_was_loaded_with(alpha):
    owner = staff_client(alpha.owner_email)
    assert put(owner, profile_url(alpha), PROFILE).status_code == 200
    stale = put(owner, profile_url(alpha), {**PROFILE, "trade_name": "Smoke House"})
    assert (stale.status_code, stale.json()["code"]) == (409, "REVISION_CONFLICT")
    fresh = put(owner, profile_url(alpha), {**PROFILE, "trade_name": "Smoke House", "expected_version": 1})
    assert fresh.status_code == 200 and fresh.json()["profile"]["version"] == 2
    set_ctx(alpha.tenant_id, alpha.owner_id)
    audit = one("""SELECT before_state, after_state FROM audit_event WHERE action = 'legal_profile.updated'
                   ORDER BY occurred_at DESC, (after_state ->> 'version')::int DESC LIMIT 1""")
    assert (audit["before_state"]["trade_name"], audit["after_state"]["trade_name"]) == ("Smoke Kitchen", "Smoke House")


def test_the_gstin_is_checked_against_its_check_character_the_state_and_the_pan(alpha):
    owner = staff_client(alpha.owner_email)
    for change, words in (({"gstin": "29ABCDE1234F1ZX"}, "check character"),
                          ({"state_code": "27"}, "state code"),
                          ({"pan": "ABCDE1234G"}, "PAN"),
                          ({"gstin": ""}, "15 characters"),
                          ({"registration_type": "UNREGISTERED"}, "unregistered")):
        response = put(owner, profile_url(alpha), {**PROFILE, **change})
        assert (response.status_code, response.json()["code"]) == (422, "INVALID_GSTIN"), change
        assert words in response.json()["message"], change
    assert put(owner, profile_url(alpha), {**PROFILE, "fssai_number": "123"}).status_code == 400
    assert put(owner, profile_url(alpha), {**PROFILE, "certificates": [{"label": "x", "number": "1"}] * 7}).status_code == 400
    lower = put(owner, profile_url(alpha), {**PROFILE, "gstin": billing.GSTIN.lower()})   # typed in lower case
    assert lower.status_code == 200 and lower.json()["profile"]["gstin"] == billing.GSTIN
    unregistered = put(owner, profile_url(alpha), {**PROFILE, "registration_type": "UNREGISTERED", "gstin": None,
                                                   "pan": "ABCDE1234F", "expected_version": 1})
    assert unregistered.status_code == 200, unregistered.content
    assert (unregistered.json()["profile"]["gstin"], unregistered.json()["profile"]["pan"]) == (None, "ABCDE1234F")


# --- billing settings --------------------------------------------------------------------------

def test_every_role_reads_the_settings_and_only_the_owner_changes_them(alpha):
    for role, name in (("MANAGER", "meera"), ("CASHIER", "kiran"), ("WAITER", "ravi"), ("KITCHEN", "kavya")):
        _, client = member(alpha, role, name)
        body = client.get(settings_url(alpha)).json()
        assert body["settings"]["billing_mode"] == "EXTERNAL", role
        assert [entry["code"] for entry in body["tax_categories"]] == ["GST5", "GST18"]
        assert body["missing"] == ["LEGAL_PROFILE", "DEFAULT_TAX_CATEGORY"] and body["next_invoice_number"] is None
        assert save(client, alpha, tip_enabled=False).status_code == 403, role
    owner = staff_client(alpha.owner_email)
    saved = save(owner, alpha, tip_enabled=False, cashier_discount_limit_bp=500, day_start="04:00")
    assert saved.status_code == 200, saved.content
    settings = saved.json()["settings"]
    assert (settings["tip_enabled"], settings["cashier_discount_limit_bp"], settings["day_start"], settings["version"]) == (
        False, 500, "04:00:00", 2)
    stale = patch(owner, settings_url(alpha), {"expected_version": 1, "tip_enabled": True})
    assert (stale.status_code, stale.json()["code"]) == (409, "REVISION_CONFLICT")
    assert patch(owner, settings_url(alpha), {"expected_version": 2}).json()["code"] == "EMPTY_UPDATE"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    audit = one("SELECT before_state, after_state FROM audit_event WHERE action = 'billing_settings.updated'")
    assert (audit["before_state"]["tip_enabled"], audit["after_state"]["tip_enabled"]) == (True, False)
    assert event_types(alpha)[-1] == "outlet.billing_settings_updated"


def test_billing_from_dinebridge_stays_off_until_the_profile_and_the_default_category_exist(alpha):
    owner = staff_client(alpha.owner_email)
    refused = save(owner, alpha, billing_mode="DINEBRIDGE")
    assert (refused.status_code, refused.json()["code"]) == (409, "LEGAL_PROFILE_MISSING")
    assert put(owner, profile_url(alpha), PROFILE).status_code == 200
    assert owner.get(settings_url(alpha)).json()["missing"] == ["DEFAULT_TAX_CATEGORY"]
    refused = save(owner, alpha, billing_mode="DINEBRIDGE")
    assert (refused.status_code, refused.json()["code"]) == (422, "INVALID_TAX_CATEGORY")
    switched = save(owner, alpha, billing_mode="DINEBRIDGE", default_tax_category_id=str(billing.category(alpha)))
    assert switched.status_code == 200, switched.content
    body = switched.json()
    assert body["settings"]["billing_mode"] == "DINEBRIDGE" and body["missing"] == []
    assert body["next_invoice_number"].startswith("INV/") and body["next_invoice_number"].endswith("/000001")
    assert body["next_credit_note_number"].startswith("CRN/")


def test_the_mode_cannot_change_under_a_table_that_is_being_billed(alpha):
    owner = staff_client(alpha.owner_email)
    billing.profile_row(alpha)
    order = billing.served_visit(alpha)   # in CHECKOUT under the external flow
    category = str(billing.category(alpha))
    refused = save(owner, alpha, billing_mode="DINEBRIDGE", default_tax_category_id=category)
    assert (refused.status_code, refused.json()["code"]) == (409, "VISITS_IN_CHECKOUT")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.cancel_checkout(order["visit_id"], alpha.owner_id)
    assert save(owner, alpha, billing_mode="DINEBRIDGE", default_tax_category_id=category).status_code == 200
    # And back: not while a bill is issued.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    bill_id = billing.raw_bill(alpha, order["visit_id"])
    refused = save(owner, alpha, billing_mode="EXTERNAL")
    assert (refused.status_code, refused.json()["code"]) == (409, "BILLS_OUTSTANDING")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("""UPDATE bill SET status = 'VOID', voided_at = now(), voided_by_id = %s, void_reason = 'Test'
               WHERE id = %s""", [alpha.owner_id, bill_id])
    assert save(owner, alpha, billing_mode="EXTERNAL").status_code == 200


def test_a_service_charge_is_switched_on_only_with_the_notice_acknowledged(alpha):
    owner = staff_client(alpha.owner_email)
    refused = save(owner, alpha, service_charge_enabled=True, service_charge_bp=1000)
    assert (refused.status_code, refused.json()["code"]) == (422, "SERVICE_CHARGE_NOTICE")
    refused = save(owner, alpha, service_charge_enabled=True, acknowledge_service_charge_notice=True)
    assert (refused.status_code, refused.json()["code"]) == (422, "INVALID_SERVICE_CHARGE")
    assert save(owner, alpha, service_charge_enabled=True, service_charge_bp=2500,
                acknowledge_service_charge_notice=True).status_code == 400   # at most 20%
    saved = save(owner, alpha, service_charge_enabled=True, service_charge_bp=1000, acknowledge_service_charge_notice=True)
    assert saved.status_code == 200 and saved.json()["settings"]["service_charge_bp"] == 1000
    assert save(owner, alpha, service_charge_bp=500).status_code == 200   # already on: no second acknowledgement


def test_two_outlets_with_one_gstin_need_different_prefixes(alpha):
    owner = staff_client(alpha.owner_email)
    second = sibling_outlet(alpha)
    billing.enable_billing(alpha)
    billing.profile_row(second)   # the same legal entity in the same state: the same GSTIN
    refused = save(owner, second, billing_mode="DINEBRIDGE", default_tax_category_id=str(billing.category(alpha)))
    assert (refused.status_code, refused.json()["code"]) == (409, "PREFIX_IN_USE")
    refused = save(owner, second, invoice_prefix="CRN")   # the first outlet's credit-note prefix, and its own
    assert (refused.status_code, refused.json()["code"]) == (409, "PREFIX_IN_USE")
    assert save(owner, second, tip_enabled=False).status_code == 200   # unrelated settings are not held up
    switched = save(owner, second, billing_mode="DINEBRIDGE", default_tax_category_id=str(billing.category(alpha)),
                    invoice_prefix="IN2", credit_note_prefix="CN2")
    assert switched.status_code == 200, switched.content
    assert switched.json()["next_invoice_number"].startswith("IN2/")
    assert save(owner, alpha, invoice_prefix="inv").status_code == 400


# --- tax categories ----------------------------------------------------------------------------

def test_a_tenant_wide_owner_adds_and_renames_tax_categories(alpha):
    owner = staff_client(alpha.owner_email)
    _, manager = member(alpha, "MANAGER", "meera")
    url = f"/api/v1/staff/outlets/{alpha.outlet_id}/tax-categories"
    new = {"code": "GST12", "name": "Packaged snacks 12%", "rate_bp": 1200, "hsn_sac": "2106"}
    assert post(manager, url, new).status_code == 403
    assert post(owner, url, {**new, "rate_bp": 1250 + 1}).status_code == 400   # an odd number of basis points
    created = post(owner, url, new)
    assert created.status_code == 201 and created.json()["active"] is True, created.content
    assert post(owner, url, new).json()["code"] == "CATEGORY_EXISTS"
    category_url = f"/api/v1/staff/tax-categories/{created.json()['id']}"
    assert patch(manager, category_url, {"name": "Snacks"}).status_code == 403
    renamed = patch(owner, category_url, {"name": "Snacks 12%", "rate_bp": 500})   # the rate is not editable
    assert renamed.status_code == 200 and (renamed.json()["name"], renamed.json()["rate_bp"]) == ("Snacks 12%", 1200)
    assert patch(owner, category_url, {"active": False}).json()["active"] is False
    assert patch(owner, category_url, {}).status_code == 400
    billing.enable_billing(alpha)
    in_use = patch(owner, f"/api/v1/staff/tax-categories/{billing.category(alpha)}", {"active": False})
    assert (in_use.status_code, in_use.json()["code"]) == (409, "CATEGORY_IN_USE")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert [row["action"] for row in all_rows(
        "SELECT action FROM audit_event WHERE entity_type = 'tax_category' ORDER BY occurred_at, action")] == [
        "tax_category.created", "tax_category.updated", "tax_category.updated"]


def test_a_dish_takes_the_outlet_default_unless_it_names_a_category(alpha, beta):
    owner = staff_client(alpha.owner_email)
    item_url = f"/api/v1/staff/items/{alpha.item_id}"
    catalogue_url = f"/api/v1/staff/outlets/{alpha.outlet_id}/catalogue"
    catalogue = owner.get(catalogue_url).json()
    assert catalogue["items"][0]["tax_category_id"] is None and catalogue["default_tax_category_id"] is None
    assert [entry["code"] for entry in catalogue["tax_categories"]] == ["GST5", "GST18"]
    gst18 = str(billing.category(alpha, "GST18"))
    assert patch(owner, item_url, {"tax_category_id": gst18}).json()["tax_category_id"] == gst18
    assert owner.get(catalogue_url).json()["items"][0]["tax_category_id"] == gst18
    foreign = patch(owner, item_url, {"tax_category_id": str(billing.category(beta))})
    assert (foreign.status_code, foreign.json()["code"]) == (422, "INVALID_TAX_CATEGORY")
    assert patch(owner, item_url, {"tax_category_id": None}).json()["tax_category_id"] is None
    set_ctx(alpha.tenant_id, alpha.owner_id)
    changes = all_rows("""SELECT before_state, after_state FROM audit_event
                          WHERE action = 'item.tax_category_changed' ORDER BY occurred_at, before_state::text DESC""")
    assert [(row["before_state"]["tax_category_id"], row["after_state"]["tax_category_id"]) for row in changes] == [
        (None, gst18), (gst18, None)]


# --- what guests are told ----------------------------------------------------------------------

def test_the_public_config_says_who_the_seller_is_once_a_profile_exists(alpha):
    url = f"/api/v1/outlets/{alpha.outlet_id}/config"
    assert Client().get(url).json()["billing"] == {"mode": "EXTERNAL", "prices_include_tax": False, "legal": None}
    billing.enable_billing(alpha, prices_include_tax=True)
    assert Client().get(url).json()["billing"] == {
        "mode": "DINEBRIDGE", "prices_include_tax": True,
        "legal": {"legal_name": "Smoke Foods Private Limited", "trade_name": "Smoke Kitchen", "gstin": billing.GSTIN,
                  "fssai_number": billing.FSSAI, "address": "12 MG Road, Bengaluru, Karnataka 560001",
                  "certificates": []}}


def test_a_composition_seller_never_tells_guests_that_prices_include_gst(alpha):
    billing.enable_billing(alpha, "COMPOSITION", prices_include_tax=True)
    assert Client().get(f"/api/v1/outlets/{alpha.outlet_id}/config").json()["billing"]["prices_include_tax"] is False


def test_configuration_writes_are_limited_per_person(alpha, frozen_limit_clock):
    owner = staff_client(alpha.owner_email)
    for _ in range(30):
        assert patch(owner, settings_url(alpha), {"expected_version": 99, "tip_enabled": False}).status_code == 409
    limited = patch(owner, settings_url(alpha), {"expected_version": 99, "tip_enabled": False})
    assert (limited.status_code, limited.json()["code"]) == (429, "RATE_LIMITED")
    assert owner.get(settings_url(alpha)).status_code == 200   # reading is not limited by it
```

In `tests/test_route_isolation.py`: add `from tests import billing` below `from api.db import one`; in the dictionary `_beta_ids` returns, add `"tax_category_id": billing.category(beta),` (it sets tenant B's context again, which is the one already set); change `assert checked == 58` to `assert checked == 64`.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_billing_config.py tests/test_route_isolation.py -q`
Expected: every test of `tests/test_billing_config.py` fails with 404 on the new paths (the dish test fails on the missing `tax_category_id` key, the public config tests on the missing `billing` key); the sweep fails with `assert 58 == 64`.

- [ ] **Step 3: Rate limits**

In `api/security/limits.py`, add below the `AI_DRAFT` line:

```python
BILLING_CONFIG = Limit("billing_config", 30, 3600)  # legal profile, tax and billing settings; keyed on the staff user
BILL_WRITE = Limit("bill_write", 120, 60)           # issue, void, payments, tips, credit notes, share links
BILL_PDF_STAFF = Limit("bill_pdf_staff", 120, 60)   # counted inside the view: a PDF route is a GET
BILL_PDF_GUEST = Limit("bill_pdf_guest", 10, 60)    # keyed on the guest access
BILL_SHARE = Limit("bill_share", 30, 60)            # the public shared-bill route; keyed on the client address
```

All five are defined now; Tasks 8 to 13 use the last four.

- [ ] **Step 4: Numbers**

`api/billing/numbering.py` (the settings screen previews the next number; Task 8 allocates with it):

```python
"""Document numbers: INV/2627/000001. Consecutive per outlet, document kind, financial year,
issuer and prefix; never skipped and never reused (CGST Rule 46(b): at most 16 characters of
letters, digits, hyphen and slash, unique for a financial year)."""
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction

from api.db import execute, one
from api.errors import DomainError

LAST_SERIAL = 999999


def fy_start_year(at, timezone_name):
    """The April-March financial year of an aware datetime, in the outlet's time zone: 2026 for
    1 April 2026 to 31 March 2027."""
    local = at.astimezone(ZoneInfo(timezone_name))
    return local.year if local.month >= 4 else local.year - 1


def format_number(prefix, fy, serial):
    """The same text as the SQL function format_document_number."""
    return f"{prefix}/{fy % 100:02d}{(fy + 1) % 100:02d}/{serial:06d}"


def allocate(tenant_id, outlet_id, doc_kind, fy, issuer_key, prefix):
    """Take the next number of a series. Call inside the issuing transaction, after the table and
    visit rows are locked: the series row stays locked until commit, so the increment and the
    document commit or roll back together. Returns (series_id, serial, number)."""
    key = [outlet_id, doc_kind, fy, issuer_key, prefix]
    try:
        with transaction.atomic():  # a savepoint: a refused insert must not end the caller's transaction
            execute("""INSERT INTO invoice_series(tenant_id, outlet_id, doc_kind, fy_start_year, issuer_key, prefix)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT ON CONSTRAINT invoice_series_outlet_key DO NOTHING""", [tenant_id, *key])
    except IntegrityError as exc:
        # invoice_series_issuer_prefix_key: another outlet of the same GSTIN, or this outlet's
        # other document kind, already numbers with this prefix this year.
        raise DomainError("PREFIX_IN_USE", "This number prefix is already used under the same GSTIN this year. "
                          "Choose another prefix in Settings.", 409) from exc
    series = one("""SELECT id, next_serial FROM invoice_series
                    WHERE outlet_id = %s AND doc_kind = %s AND fy_start_year = %s AND issuer_key = %s AND prefix = %s
                    FOR UPDATE""", key)
    if series["next_serial"] > LAST_SERIAL:
        raise DomainError("SERIES_EXHAUSTED", "This number series is used up. Choose a new prefix in Settings.", 409)
    execute("UPDATE invoice_series SET next_serial = next_serial + 1 WHERE id = %s", [series["id"]])
    return series["id"], series["next_serial"], format_number(prefix, fy, series["next_serial"])


def peek(outlet_id, doc_kind, fy, issuer_key, prefix):
    """The number the next document would take. For display only: nothing is reserved."""
    series = one("""SELECT next_serial FROM invoice_series
                    WHERE outlet_id = %s AND doc_kind = %s AND fy_start_year = %s AND issuer_key = %s AND prefix = %s""",
                 [outlet_id, doc_kind, fy, issuer_key, prefix])
    return format_number(prefix, fy, series["next_serial"] if series else 1)
```

- [ ] **Step 5: The configuration service**

`api/billing/config.py`:

```python
"""What an outlet says about itself for billing: its legal profile, its tax and billing settings,
and the tenant's tax categories. Only owners write here; every write is audited with the full
row before and after, and nothing written here ever touches an issued bill."""
import json

from django.db import IntegrityError, transaction
from django.utils import timezone
from psycopg.types.json import Jsonb

from api.billing import gstin, numbering
from api.db import all_rows, one
from api.errors import DomainError
from api.services import append_event, audit

PROFILE_FIELDS = ("registration_type", "legal_name", "trade_name", "gstin", "pan", "fssai_number",
                  "address_line1", "address_line2", "city", "state_code", "pincode", "phone", "email",
                  "certificates", "bill_header", "bill_footer", "bill_logo_asset_id", "serves_alcohol")
SETTINGS_FIELDS = ("billing_mode", "prices_include_tax", "default_tax_category_id", "round_to_rupee",
                   "service_charge_enabled", "service_charge_bp", "tip_enabled", "cashier_discount_limit_bp",
                   "invoice_prefix", "credit_note_prefix", "einvoice_applicable", "default_bill_template",
                   "share_link_days", "day_start")


def _plain(row):
    """A database row as JSON for the audit trail (IDs and times become text)."""
    return json.loads(json.dumps(row, default=str)) if row is not None else None


def _lock_outlet_config(outlet_id):
    """Every configuration write of an outlet takes this lock first. Issuing a bill holds the same
    row FOR SHARE, so a mode switch and an issue never interleave."""
    return one("SELECT * FROM outlet_billing_settings WHERE outlet_id = %s FOR UPDATE", [outlet_id])


# --- legal profile -----------------------------------------------------------------------------

def legal_profile(outlet_id):
    return one(
        f"""SELECT p.outlet_id, {', '.join('p.' + field for field in PROFILE_FIELDS)}, p.version, p.updated_at,
                   s.name AS state_name, s.uses_utgst
            FROM outlet_legal_profile p JOIN gst_state s ON s.code = p.state_code WHERE p.outlet_id = %s""",
        [outlet_id])


def profile_response(tenant_id, outlet_id):
    return {"outlet_id": outlet_id, "profile": legal_profile(outlet_id),
            "states": all_rows("SELECT code, name, uses_utgst FROM gst_state ORDER BY name"),
            "suggested_legal_name": one("SELECT legal_name FROM tenant WHERE id = %s", [tenant_id])["legal_name"]}


def save_legal_profile(tenant_id, outlet_id, actor_id, data):
    """Create or replace the outlet's legal profile. data: LegalProfileInput.validated_data."""
    data = dict(data)
    expected = data.pop("expected_version", None)
    if data["registration_type"] == "UNREGISTERED":
        if data.get("gstin"):
            raise DomainError("INVALID_GSTIN", "An unregistered seller has no GSTIN. Remove it or change the registration type.", 422)
        data["gstin"] = None
    else:
        problems = gstin.seller_problems(data.get("gstin") or "", data["state_code"], data.get("pan"))
        if problems:
            raise DomainError("INVALID_GSTIN", problems[0], 422, {"problems": problems})
        data["pan"] = data["gstin"][2:12]
    if not one("SELECT code FROM gst_state WHERE code = %s", [data["state_code"]]):
        raise DomainError("INVALID_STATE", "Choose the state from the list.", 422)
    if data.get("bill_logo_asset_id") and not one(
            "SELECT id FROM media_asset WHERE id = %s AND tenant_id = %s AND status = 'READY'",
            [data["bill_logo_asset_id"], tenant_id]):
        raise DomainError("INVALID_ASSET", "The bill logo must be a ready image of this restaurant.", 422)
    certificates = [{key: str(value) for key, value in entry.items() if value not in (None, "")}
                    for entry in data.get("certificates") or []]
    values = {**{field: data.get(field) for field in PROFILE_FIELDS}, "certificates": Jsonb(certificates)}
    with transaction.atomic():
        _lock_outlet_config(outlet_id)
        current = one("SELECT * FROM outlet_legal_profile WHERE outlet_id = %s FOR UPDATE", [outlet_id])
        version = current["version"] if current else None
        if version != expected:
            raise DomainError("REVISION_CONFLICT", "The legal profile was changed by someone else. Reload and try again.",
                              409, {"version": version})
        if current:
            assignments = ", ".join(f"{field} = %s" for field in values)
            saved = one(f"""UPDATE outlet_legal_profile SET {assignments}, version = version + 1, updated_at = now(),
                                   updated_by_id = %s WHERE outlet_id = %s RETURNING *""",
                        [*values.values(), actor_id, outlet_id])
        else:
            columns = ", ".join(values)
            saved = one(f"""INSERT INTO outlet_legal_profile(outlet_id, tenant_id, updated_by_id, {columns})
                            VALUES (%s, %s, %s, {', '.join(['%s'] * len(values))}) RETURNING *""",
                        [outlet_id, tenant_id, actor_id, *values.values()])
        audit(tenant_id, outlet_id, actor_id, "legal_profile.updated", "outlet", outlet_id,
              before=_plain(current), after=_plain(saved))
        append_event(tenant_id, outlet_id, "outlet.legal_profile_updated", {"outlet_id": str(outlet_id)})
    return profile_response(tenant_id, outlet_id)


# --- tax categories ----------------------------------------------------------------------------

CATEGORY_COLUMNS = "id, code, name, rate_bp, hsn_sac, active"


def tax_categories(tenant_id):
    return all_rows(f"SELECT {CATEGORY_COLUMNS} FROM tax_category WHERE tenant_id = %s ORDER BY rate_bp, code",
                    [tenant_id])


def create_tax_category(tenant_id, outlet_id, actor_id, data):
    try:
        with transaction.atomic():
            created = one(f"""INSERT INTO tax_category(tenant_id, code, name, rate_bp, hsn_sac)
                              VALUES (%s, %s, %s, %s, %s) RETURNING {CATEGORY_COLUMNS}""",
                          [tenant_id, data["code"], data["name"], data["rate_bp"], data["hsn_sac"]])
            audit(tenant_id, outlet_id, actor_id, "tax_category.created", "tax_category", created["id"],
                  after=_plain(created))
    except IntegrityError as exc:
        raise DomainError("CATEGORY_EXISTS", "A tax category with this code already exists.", 409) from exc
    return created


def update_tax_category(tenant_id, category_id, actor_id, data):
    """Rename or retire a category. Its rate, code and HSN/SAC never change: create a new one."""
    with transaction.atomic():
        current = one(f"SELECT {CATEGORY_COLUMNS} FROM tax_category WHERE id = %s FOR UPDATE", [category_id])
        if data.get("active") is False and one(
                "SELECT outlet_id FROM outlet_billing_settings WHERE default_tax_category_id = %s LIMIT 1", [category_id]):
            raise DomainError("CATEGORY_IN_USE", "An outlet uses this category as its default. Change that outlet's "
                              "default first.", 409)
        saved = one(f"""UPDATE tax_category SET name = %s, active = %s, updated_at = now() WHERE id = %s
                        RETURNING {CATEGORY_COLUMNS}""",
                    [data.get("name", current["name"]), data.get("active", current["active"]), category_id])
        audit(tenant_id, None, actor_id, "tax_category.updated", "tax_category", category_id,
              before=_plain(current), after=_plain(saved))
    return saved


# --- billing settings --------------------------------------------------------------------------

def settings_row(outlet_id):
    return one(f"SELECT {', '.join(SETTINGS_FIELDS)}, version FROM outlet_billing_settings WHERE outlet_id = %s",
               [outlet_id])


def settings_response(tenant_id, outlet_id):
    settings = settings_row(outlet_id)
    profile = one("""SELECT p.gstin, o.timezone FROM outlet_legal_profile p JOIN outlet o ON o.id = p.outlet_id
                     WHERE p.outlet_id = %s""", [outlet_id])
    missing = ([] if profile else ["LEGAL_PROFILE"]) + (
        [] if settings["default_tax_category_id"] else ["DEFAULT_TAX_CATEGORY"])
    next_invoice = next_credit_note = None
    if profile:
        fy = numbering.fy_start_year(timezone.now(), profile["timezone"])
        issuer_key = profile["gstin"] or str(outlet_id)
        next_invoice = numbering.peek(outlet_id, "BILL", fy, issuer_key, settings["invoice_prefix"])
        next_credit_note = numbering.peek(outlet_id, "CREDIT_NOTE", fy, issuer_key, settings["credit_note_prefix"])
    return {"outlet_id": outlet_id, "settings": settings, "tax_categories": tax_categories(tenant_id),
            "missing": missing, "next_invoice_number": next_invoice, "next_credit_note_number": next_credit_note}


def save_settings(tenant_id, outlet_id, actor_id, data):
    """Change billing settings. data: BillingSettingsInput.validated_data (any fields, expected_version)."""
    data = dict(data)
    expected = data.pop("expected_version")
    acknowledged = data.pop("acknowledge_service_charge_notice", False)
    fields = [field for field in SETTINGS_FIELDS if field in data]
    if not fields:
        raise DomainError("EMPTY_UPDATE", "Provide at least one field to update.", 422)
    with transaction.atomic():
        current = _lock_outlet_config(outlet_id)
        if current["version"] != expected:
            raise DomainError("REVISION_CONFLICT", "The settings were changed by someone else. Reload and try again.",
                              409, {"version": current["version"]})
        merged = {**current, **{field: data[field] for field in fields}}
        category_id = merged["default_tax_category_id"]
        if "default_tax_category_id" in data and category_id is not None and not one(
                "SELECT id FROM tax_category WHERE id = %s AND tenant_id = %s AND active", [category_id, tenant_id]):
            raise DomainError("INVALID_TAX_CATEGORY", "Choose an active tax category of this restaurant.", 422)
        if merged["service_charge_enabled"]:
            if not current["service_charge_enabled"] and not acknowledged:
                raise DomainError("SERVICE_CHARGE_NOTICE", "Confirm that you have read the notice about service "
                                  "charges before switching this on.", 422)
            if merged["service_charge_bp"] < 1:
                raise DomainError("INVALID_SERVICE_CHARGE", "Set the service charge percentage.", 422)
        if merged["invoice_prefix"] == merged["credit_note_prefix"]:
            raise DomainError("PREFIX_IN_USE", "Bills and credit notes need different prefixes.", 409)
        profile = one("SELECT gstin FROM outlet_legal_profile WHERE outlet_id = %s", [outlet_id])
        if merged["billing_mode"] == "DINEBRIDGE":
            if not profile:
                raise DomainError("LEGAL_PROFILE_MISSING", "Complete the legal profile before billing from DineBridge.", 409)
            if category_id is None:
                raise DomainError("INVALID_TAX_CATEGORY", "Choose the default tax category before billing from DineBridge.", 422)
        if merged["billing_mode"] != current["billing_mode"]:
            if merged["billing_mode"] == "DINEBRIDGE":
                # No table may be caught between the two flows.
                if one("SELECT id FROM dining_visit WHERE outlet_id = %s AND status = 'CHECKOUT' LIMIT 1", [outlet_id]):
                    raise DomainError("VISITS_IN_CHECKOUT", "Finish or return the tables that are in checkout first.", 409)
            elif one("SELECT id FROM bill WHERE outlet_id = %s AND status = 'ISSUED' LIMIT 1", [outlet_id]):
                raise DomainError("BILLS_OUTSTANDING", "Settle or void every issued bill before billing outside DineBridge.", 409)
        prefixes = [merged["invoice_prefix"], merged["credit_note_prefix"]]
        numbering_matters = merged["billing_mode"] == "DINEBRIDGE" or "invoice_prefix" in data or "credit_note_prefix" in data
        if numbering_matters and profile and profile["gstin"] and one(
                """SELECT s.outlet_id FROM outlet_billing_settings s
                   JOIN outlet_legal_profile p ON p.outlet_id = s.outlet_id
                   WHERE s.outlet_id <> %s AND p.gstin = %s
                     AND (s.invoice_prefix = ANY(%s) OR s.credit_note_prefix = ANY(%s)) LIMIT 1""",
                [outlet_id, profile["gstin"], prefixes, prefixes]):
            raise DomainError("PREFIX_IN_USE", "Another outlet with the same GSTIN uses this prefix. Each outlet "
                              "needs its own.", 409)
        assignments = ", ".join(f"{field} = %s" for field in fields)
        saved = one(f"""UPDATE outlet_billing_settings SET {assignments}, version = version + 1, updated_at = now(),
                               updated_by_id = %s WHERE outlet_id = %s RETURNING *""",
                    [*(data[field] for field in fields), actor_id, outlet_id])
        audit(tenant_id, outlet_id, actor_id, "billing_settings.updated", "outlet", outlet_id,
              before=_plain(current), after=_plain(saved))
        append_event(tenant_id, outlet_id, "outlet.billing_settings_updated", {"outlet_id": str(outlet_id)})
    return settings_response(tenant_id, outlet_id)


# --- what the public menu says about the seller ------------------------------------------------

def public_billing(outlet_id):
    """For GET /outlets/{id}/config: everything here is printed on every bill anyway."""
    row = one(
        """SELECT s.billing_mode, s.prices_include_tax, p.registration_type, p.legal_name, p.trade_name, p.gstin,
                  p.fssai_number, p.address_line1, p.address_line2, p.city, p.pincode, p.certificates,
                  st.name AS state_name
           FROM outlet_billing_settings s
           LEFT JOIN outlet_legal_profile p ON p.outlet_id = s.outlet_id
           LEFT JOIN gst_state st ON st.code = p.state_code
           WHERE s.outlet_id = %s""", [outlet_id])
    legal = None
    if row["legal_name"]:
        address = ", ".join(part for part in (row["address_line1"], row["address_line2"], row["city"],
                                              f"{row['state_name']} {row['pincode']}") if part)
        legal = {"legal_name": row["legal_name"], "trade_name": row["trade_name"], "gstin": row["gstin"],
                 "fssai_number": row["fssai_number"], "address": address, "certificates": row["certificates"]}
    return {"mode": row["billing_mode"],
            # A seller that is not REGULAR charges no GST, whatever the setting says.
            "prices_include_tax": bool(row["prices_include_tax"] and row["registration_type"] == "REGULAR"),
            "legal": legal}
```

- [ ] **Step 6: Inputs and routes**

`api/billing/serializers.py`:

```python
"""Inputs of the billing routes."""
from rest_framework import serializers

PREFIX = r"^[A-Z0-9]{1,4}$"


class CertificateInput(serializers.Serializer):
    label = serializers.CharField(max_length=40)
    number = serializers.CharField(max_length=60)
    valid_until = serializers.DateField(required=False, allow_null=True)


class LegalProfileInput(serializers.Serializer):
    # null or absent: the outlet has no profile yet. Otherwise the version the form was loaded with.
    expected_version = serializers.IntegerField(min_value=1, allow_null=True, required=False, default=None)
    registration_type = serializers.ChoiceField(choices=["REGULAR", "COMPOSITION", "UNREGISTERED"])
    legal_name = serializers.CharField(max_length=200)
    trade_name = serializers.CharField(max_length=200)
    gstin = serializers.CharField(max_length=15, allow_null=True, allow_blank=True, required=False, default=None)
    pan = serializers.RegexField(r"^[A-Z]{5}[0-9]{4}[A-Z]$", allow_null=True, required=False, default=None)
    fssai_number = serializers.RegexField(r"^[0-9]{14}$")
    address_line1 = serializers.CharField(max_length=200)
    address_line2 = serializers.CharField(max_length=200, allow_blank=True, required=False, default="")
    city = serializers.CharField(max_length=100)
    state_code = serializers.RegexField(r"^[0-9]{2}$")
    pincode = serializers.RegexField(r"^[1-9][0-9]{5}$")
    phone = serializers.CharField(max_length=40, allow_blank=True, required=False, default="")
    email = serializers.EmailField(max_length=254, allow_blank=True, required=False, default="")
    certificates = CertificateInput(many=True, required=False, default=list)
    bill_header = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")
    bill_footer = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")
    bill_logo_asset_id = serializers.UUIDField(allow_null=True, required=False, default=None)
    serves_alcohol = serializers.BooleanField(required=False, default=False)

    def validate_gstin(self, value):
        return (value or "").strip().upper() or None

    def validate_certificates(self, value):
        if len(value) > 6:
            raise serializers.ValidationError("A bill can carry at most 6 certificates.")
        return value


class BillingSettingsInput(serializers.Serializer):
    expected_version = serializers.IntegerField(min_value=1)
    acknowledge_service_charge_notice = serializers.BooleanField(required=False)
    billing_mode = serializers.ChoiceField(choices=["EXTERNAL", "DINEBRIDGE"], required=False)
    prices_include_tax = serializers.BooleanField(required=False)
    default_tax_category_id = serializers.UUIDField(allow_null=True, required=False)
    round_to_rupee = serializers.BooleanField(required=False)
    service_charge_enabled = serializers.BooleanField(required=False)
    service_charge_bp = serializers.IntegerField(min_value=0, max_value=2000, required=False)
    tip_enabled = serializers.BooleanField(required=False)
    cashier_discount_limit_bp = serializers.IntegerField(min_value=0, max_value=10000, required=False)
    invoice_prefix = serializers.RegexField(PREFIX, required=False)
    credit_note_prefix = serializers.RegexField(PREFIX, required=False)
    einvoice_applicable = serializers.BooleanField(required=False)
    default_bill_template = serializers.ChoiceField(choices=["A4", "THERMAL_80"], required=False)
    share_link_days = serializers.IntegerField(min_value=1, max_value=90, required=False)
    day_start = serializers.TimeField(required=False)


class TaxCategoryInput(serializers.Serializer):
    code = serializers.RegexField(r"^[A-Z0-9_]{2,20}$")
    name = serializers.CharField(max_length=120)
    rate_bp = serializers.IntegerField(min_value=0, max_value=4000)
    hsn_sac = serializers.RegexField(r"^[0-9]{4,8}$")

    def validate_rate_bp(self, value):
        if value % 2:
            raise serializers.ValidationError("The rate must be an even number of basis points, so that CGST and "
                                              "SGST are equal halves.")
        return value


class TaxCategoryUpdateInput(serializers.Serializer):
    name = serializers.CharField(max_length=120, required=False)
    active = serializers.BooleanField(required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Provide name or active.")
        return attrs
```

`api/billing/views.py`:

```python
"""Staff, guest and public routes of billing."""
from rest_framework.response import Response

from api.billing import config
from api.billing.serializers import (BillingSettingsInput, LegalProfileInput, TaxCategoryInput,
                                     TaxCategoryUpdateInput)
from api.security import limits
from api.security.policy import AccessPolicy, staff_route

OWNERS = frozenset({"OWNER"})
TILL = frozenset({"OWNER", "MANAGER", "CASHIER"})  # the people who handle money


@staff_route(["GET", "PUT"], entity="outlet", roles=TILL, limit=limits.BILLING_CONFIG)
def legal_profile(request, principal, target, outlet_id):
    """GET: owner, manager, cashier. PUT: the owner alone."""
    if request.method == "PUT":
        AccessPolicy.require_role(target, OWNERS)
        serializer = LegalProfileInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(config.save_legal_profile(target.tenant_id, outlet_id, principal.id, serializer.validated_data))
    return Response(config.profile_response(target.tenant_id, outlet_id))


@staff_route(["GET", "PATCH"], entity="outlet", limit=limits.BILLING_CONFIG)
def billing_settings(request, principal, target, outlet_id):
    """GET: every staff role (the screens need the mode and the service charge). PATCH: the owner."""
    if request.method == "PATCH":
        AccessPolicy.require_role(target, OWNERS)
        serializer = BillingSettingsInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(config.save_settings(target.tenant_id, outlet_id, principal.id, serializer.validated_data))
    return Response(config.settings_response(target.tenant_id, outlet_id))


# Tax categories belong to the tenant: only a tenant-wide owner creates or renames one.
@staff_route(["POST"], entity="outlet", roles=OWNERS, scope="tenant", limit=limits.BILLING_CONFIG)
def tax_category_create(request, principal, target, outlet_id):
    serializer = TaxCategoryInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    created = config.create_tax_category(target.tenant_id, outlet_id, principal.id, serializer.validated_data)
    return Response(created, status=201)


@staff_route(["PATCH"], entity="tax_category", roles=OWNERS, scope="tenant", limit=limits.BILLING_CONFIG)
def tax_category_update(request, principal, target, tax_category_id):
    serializer = TaxCategoryUpdateInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(config.update_tax_category(target.tenant_id, tax_category_id, principal.id,
                                               serializer.validated_data))
```

In `dinebridge/urls.py`, add below `from api import admin_views, ai_views, floor_views, media_views, team_views, views`:

```python
from api.billing import views as billing_views
```

and at the end of `urlpatterns`, after the last `floor_views` line:

```python
    path("api/v1/staff/outlets/<uuid:outlet_id>/legal-profile", billing_views.legal_profile),
    path("api/v1/staff/outlets/<uuid:outlet_id>/billing-settings", billing_views.billing_settings),
    path("api/v1/staff/outlets/<uuid:outlet_id>/tax-categories", billing_views.tax_category_create),
    path("api/v1/staff/tax-categories/<uuid:tax_category_id>", billing_views.tax_category_update),
```

- [ ] **Step 7: A dish's tax category, the catalogue and the public config**

In `api/serializers.py`, add as the last field of `ItemInput`:

```python
    # null: the outlet's default category. Left out: unchanged.
    tax_category_id = serializers.UUIDField(allow_null=True, required=False)
```

In `api/admin_views.py`, replace `item_manage` with:

```python
@staff_route(["PATCH", "DELETE"], entity="item", roles=MANAGERS, scope="tenant")
def item_manage(request, principal, target, item_id):
    item = one("SELECT id, tenant_id, brand_id, tax_category_id FROM menu_item WHERE id = %s AND active", [item_id])
    if not item:
        raise DomainError("ITEM_NOT_FOUND", "Menu item not found.", 404)
    if request.method == "DELETE":
        with transaction.atomic():
            one("SELECT id FROM menu_item WHERE id = %s FOR UPDATE", [item_id])
            execute("UPDATE menu_item SET active = false, updated_at = now() WHERE id = %s", [item_id])
            _brand_event({"id": item["brand_id"], "tenant_id": item["tenant_id"]}, principal.id,
                         "catalogue.item_removed", "menu_item", item_id)
        return Response({"deleted": True, "item_id": item_id})
    serializer = ItemInput(data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    fields = _changes(data, ("category_id", "name", "description", "dietary_type", "allergens", "tax_category_id"))
    if "category_id" in data and not one(
        "SELECT id FROM menu_category WHERE id = %s AND brand_id = %s AND active",
        [data["category_id"], item["brand_id"]],
    ):
        raise DomainError("INVALID_CATEGORY", "Category does not belong to this restaurant.", 422)
    # An explicit tax category applies at every outlet of the brand; null means each outlet's default.
    if data.get("tax_category_id") and not one(
        "SELECT id FROM tax_category WHERE id = %s AND tenant_id = %s AND active",
        [data["tax_category_id"], item["tenant_id"]],
    ):
        raise DomainError("INVALID_TAX_CATEGORY", "Choose an active tax category of this restaurant.", 422)
    with transaction.atomic():
        one("SELECT id FROM menu_item WHERE id = %s FOR UPDATE", [item_id])
        assignments = ", ".join(f"{field} = %s" for field in fields)
        values = [Jsonb(data[field]) if field == "allergens" else data[field] for field in fields]
        updated = one(f"UPDATE menu_item SET {assignments}, updated_at = now() WHERE id = %s "
                      "RETURNING id, category_id, name, description, dietary_type, tax_category_id", [*values, item_id])
        if "tax_category_id" in data and data["tax_category_id"] != item["tax_category_id"]:
            audit(item["tenant_id"], None, principal.id, "item.tax_category_changed", "menu_item", item_id,
                  before={"tax_category_id": str(item["tax_category_id"]) if item["tax_category_id"] else None},
                  after={"tax_category_id": str(data["tax_category_id"]) if data["tax_category_id"] else None})
        _brand_event({"id": item["brand_id"], "tenant_id": item["tenant_id"]}, principal.id,
                     "catalogue.item_updated", "menu_item", item_id)
    return Response(updated)
```

(Only four things differ from the function as it stands: `tax_category_id` in the first `SELECT`, in the tuple given to `_changes` and in `RETURNING`; the check of the category; the audit row.)

In `api/views.py`:

1. Add the import `from api.billing import config as billing_config` below `from api import health as readiness_checks`.
2. In `staff_catalogue`, replace the line `mi.id AS item_id, mi.name AS item_name, mi.description, mi.dietary_type,` of the query with `mi.id AS item_id, mi.name AS item_name, mi.description, mi.dietary_type, mi.tax_category_id,` and replace the function's last line (`return Response({"outlet_id": outlet_id, "items": rows})`) with:

```python
    return Response({"outlet_id": outlet_id, "items": rows,
                     "tax_categories": billing_config.tax_categories(target.tenant_id),
                     "default_tax_category_id": billing_config.settings_row(outlet_id)["default_tax_category_id"]})
```

In `api/catalog.py`, add the import `from api.billing import config as billing_config` below `from api.errors import DomainError`, and in `outlet_config` add one line before `return row`:

```python
    row["billing"] = billing_config.public_billing(outlet_id)
```

(`api/billing/config.py` imports `api.services`, which does not import `api.catalog`: no cycle.)

- [ ] **Step 8: Run**

Run: `uv run pytest tests/test_billing_config.py tests/test_route_isolation.py -q`
Expected: every test passes (`tests/test_billing_config.py`: 13 passed; the sweep checks 64).

Run: `uv run pytest -q`
Expected: every test passes. `tests/test_smoke_flow.py` and the menu tests read `/config` and the catalogue: each response has one more key and no test compares those bodies whole.

Checked while writing this plan: every Python block compiles and passes `pyflakes`; every SQL string parses. **Unverified:** nothing here has run. On a first failure look at: DRF's rendering of `day_start` (expected `"04:00:00"`), and the audit ordering in `test_a_save_needs_the_version_the_form_was_loaded_with` (both audit rows of one test have the same `occurred_at`; the query orders by the version inside `after_state`).

- [ ] **Step 9: Commit**

```bash
git add api/billing/config.py api/billing/numbering.py api/billing/serializers.py api/billing/views.py \
        api/security/limits.py api/serializers.py api/admin_views.py api/views.py api/catalog.py \
        dinebridge/urls.py tests/test_billing_config.py tests/test_route_isolation.py
git commit -m "feat(billing): legal profile, tax categories and billing settings for owners; the seller on the public config"
```

---

### Task 7: The bill preview and visit adjustments

While a visit is open there is no bill row. What staff see is an estimate, computed on every request by `tax.compute` from the order lines, the visit's adjustments, the outlet's settings and its legal profile; the same function will issue the bill in Task 8, so the estimate and the bill cannot disagree. This task also adds the read side of stored bills (`load_bill`, `bill_json`), tested against bills written by SQL, because the snapshot route returns either.

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| Every staff role of the outlet reads the estimate; another outlet's manager gets 403; the response says what stops an issue | `test_an_open_visit_has_an_estimate_and_says_what_stops_the_bill` |
| An outlet in `EXTERNAL` mode without a profile has no estimate; with a profile and a default category the owner can preview before switching | `test_an_outlet_that_bills_elsewhere_has_no_estimate` |
| The rate is the dish's own category, else the outlet default, resolved at the time of the bill; inclusive prices never change what the guest pays | `test_the_rate_is_the_items_own_category_or_the_outlets_default_at_the_time_of_the_bill` |
| A composition seller shows no tax; a union-territory seller shows UTGST | `test_a_composition_seller_and_a_union_territory_seller_are_billed_by_their_own_rules` |
| Who may add what: service charge, the till; a bill discount, managers, and a cashier as a percentage within the outlet's limit; line discounts and complimentary units, managers; waiters and kitchen, nothing. A reason is required except for the service charge. One active adjustment per kind and target | `test_who_may_add_which_adjustment` |
| The figures after a 10% discount and a 10% service charge, to the paisa | `test_adjustments_change_the_estimate_exactly_as_the_arithmetic_says` |
| Removal: a manager, or the person who added it; twice changes nothing; audited | `test_an_adjustment_is_removed_by_a_manager_or_by_whoever_added_it` |
| A line of another visit is refused; the service charge needs the outlet's setting | `test_adjustments_belong_to_one_visit_and_to_a_service_charge_the_outlet_has_switched_on` |
| With a bill in force the snapshot returns the bill, no estimate, and adjustments are frozen (409 `BILL_ISSUED`) | `test_a_stored_bill_replaces_the_estimate_and_freezes_the_adjustments` |
| Another tenant's visit or adjustment: 403 | the route sweep, with `adjustment_id` (count 67) |

The service charge is never part of a bill by default: it exists only as an adjustment a named member of staff added ("guest agreed"), at the outlet's rate copied at that moment, and its label is fixed in the screens and the PDF as "Service charge (voluntary)".

Not done, on purpose: the spec says the checkout response "adds the bill preview". The screens read `GET …/visits/{id}/bill` instead, which they need anyway, so `POST …/checkout` keeps its response unchanged (the spec is updated).

**Files:**
- Create: `api/billing/guard.py`, `api/billing/integrity.py`, `api/billing/service.py`, `tests/test_bill_preview.py`
- Modify: `api/billing/serializers.py`, `api/billing/views.py`, `dinebridge/urls.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_bill_preview.py`:

```python
"""The estimate of an open visit and the adjustments that shape it."""
from django.test import Client

from api.db import all_rows, execute, one
from tests import billing
from tests.factory import event_types, make_table, member, post, scan_and_order, set_ctx, sibling_outlet, staff_client

MONEY = ("gross_paise", "line_discount_paise", "bill_discount_paise", "net_paise", "service_charge_paise",
         "taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise", "round_off_paise", "total_paise")


def bill_url(visit_id):
    return f"/api/v1/staff/visits/{visit_id}/bill"


def adjust(client, visit_id, **body):
    return post(client, f"/api/v1/staff/visits/{visit_id}/adjustments", body)


def money(figures):
    return {name: figures[name] for name in MONEY}


def test_an_open_visit_has_an_estimate_and_says_what_stops_the_bill(alpha):
    billing.enable_billing(alpha)
    order = scan_and_order(Client(), alpha)   # 2 x Biryani at 299.00, still queued
    owner = staff_client(alpha.owner_email)
    body = owner.get(bill_url(order["visit_id"])).json()
    assert (body["mode"], body["visit_status"], body["table_label"], body["bill"]) == ("DINEBRIDGE", "OPEN", "T1", None)
    assert body["blockers"] == ["VISIT_NOT_IN_CHECKOUT", "OUTSTANDING_UNITS"]
    preview = body["preview"]
    assert money(preview) == billing.BASE   # 598.00 + 14.95 + 14.95, rounded to 628.00
    assert (preview["document_type"], preview["prices_include_tax"], preview["uses_utgst"]) == ("TAX_INVOICE", False, False)
    assert preview["lines"] == [{
        "line_no": 1, "order_line_id": order["lines"][0]["id"], "item_name": "Biryani", "variant_name": "Regular",
        "modifiers_text": "", "hsn_sac": "996331", "tax_rate_bp": 500, "unit_price_paise": 29900, "quantity": 2,
        "complimentary_qty": 0, "gross_paise": 59800, "line_discount_paise": 0, "bill_discount_share_paise": 0,
        "net_paise": 59800}]
    assert preview["tax_groups"] == [{"rate_bp": 500, "hsn_sac": "996331", "base_paise": 59800,
                                      "service_charge_share_paise": 0, "taxable_paise": 59800, "cgst_paise": 1495,
                                      "sgst_paise": 1495, "utgst_paise": 0}]
    assert body["settings"] == {"service_charge_enabled": False, "service_charge_bp": 0, "tip_enabled": True,
                                "cashier_discount_limit_bp": 0, "default_bill_template": "THERMAL_80"}
    assert body["adjustments"] == body["payments"] == body["tips"] == body["previous_bills"] == body["served_by"] == []
    assert [entry["full_name"] for entry in body["staff"]] == ["alpha owner"]
    for role, name in (("CASHIER", "kiran"), ("WAITER", "ravi"), ("KITCHEN", "kavya")):   # everyone may look
        assert member(alpha, role, name)[1].get(bill_url(order["visit_id"])).status_code == 200, role
    _, elsewhere = member(sibling_outlet(alpha), "MANAGER", "asha")
    assert elsewhere.get(bill_url(order["visit_id"])).status_code == 403


def test_an_outlet_that_bills_elsewhere_has_no_estimate(alpha):
    order = billing.served_visit(alpha)   # no legal profile, EXTERNAL mode: exactly as before this phase
    body = staff_client(alpha.owner_email).get(bill_url(order["visit_id"])).json()
    assert (body["mode"], body["preview"]) == ("EXTERNAL", None)
    assert body["blockers"] == ["BILLING_MODE_EXTERNAL", "LEGAL_PROFILE_MISSING", "TAX_SETTINGS_MISSING"]
    billing.profile_row(alpha)   # the owner can preview a bill before switching the outlet on
    execute("UPDATE outlet_billing_settings SET default_tax_category_id = %s WHERE outlet_id = %s",
            [billing.category(alpha), alpha.outlet_id])
    body = staff_client(alpha.owner_email).get(bill_url(order["visit_id"])).json()
    assert body["blockers"] == ["BILLING_MODE_EXTERNAL"] and money(body["preview"]) == billing.BASE


def test_the_rate_is_the_items_own_category_or_the_outlets_default_at_the_time_of_the_bill(alpha):
    billing.enable_billing(alpha)
    order = billing.served_visit(alpha)
    owner = staff_client(alpha.owner_email)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE menu_item SET tax_category_id = %s WHERE id = %s", [billing.category(alpha, "GST18"), alpha.item_id])
    preview = owner.get(bill_url(order["visit_id"])).json()["preview"]
    # 598.00 at 18%: 53.82 each half; 705.64 rounds to 706.00.
    assert (preview["lines"][0]["tax_rate_bp"], preview["cgst_paise"], preview["round_off_paise"],
            preview["total_paise"]) == (1800, 5382, 36, 70600)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE menu_item SET tax_category_id = NULL WHERE id = %s", [alpha.item_id])
    execute("UPDATE outlet_billing_settings SET prices_include_tax = true WHERE outlet_id = %s", [alpha.outlet_id])
    preview = owner.get(bill_url(order["visit_id"])).json()["preview"]
    # 598.00 including 5%: each half is 14.24, the taxable value 569.52, and the guest still pays 598.00.
    assert (preview["prices_include_tax"], preview["taxable_paise"], preview["cgst_paise"], preview["total_paise"]) == (
        True, 56952, 1424, 59800)


def test_a_composition_seller_and_a_union_territory_seller_are_billed_by_their_own_rules(alpha, beta):
    billing.enable_billing(alpha, "COMPOSITION", prices_include_tax=True)
    preview = staff_client(alpha.owner_email).get(bill_url(billing.served_visit(alpha)["visit_id"])).json()["preview"]
    assert (preview["document_type"], preview["prices_include_tax"], preview["cgst_paise"], preview["total_paise"]) == (
        "BILL_OF_SUPPLY", False, 0, 59800)
    assert [(group["rate_bp"], group["taxable_paise"]) for group in preview["tax_groups"]] == [(0, 59800)]
    billing.enable_billing(beta, profile={"gstin": "04AABCU9603R1ZV", "pan": "AABCU9603R", "state_code": "04",
                                         "city": "Chandigarh", "pincode": "160017"})
    preview = staff_client(beta.owner_email).get(bill_url(billing.served_visit(beta)["visit_id"])).json()["preview"]
    assert (preview["uses_utgst"], preview["cgst_paise"], preview["sgst_paise"], preview["utgst_paise"]) == (True, 1495, 0, 1495)


def test_who_may_add_which_adjustment(alpha):
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000, cashier_discount_limit_bp=500)
    order = billing.served_visit(alpha)
    visit_id, line_id = order["visit_id"], order["lines"][0]["id"]
    _, manager = member(alpha, "MANAGER", "meera")
    cashier_id, cashier = member(alpha, "CASHIER", "kiran")
    _, waiter = member(alpha, "WAITER", "ravi")
    reason = {"reason": "Regular guest"}
    assert adjust(waiter, visit_id, kind="SERVICE_CHARGE").status_code == 403           # not at the till
    # A cashier: the service charge, and a percentage discount up to the outlet's limit.
    for body in ({"kind": "BILL_DISCOUNT", "method": "PERCENT", "value_bp": 501, **reason},
                 {"kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 100, **reason},
                 {"kind": "LINE_DISCOUNT", "order_line_id": line_id, "method": "PERCENT", "value_bp": 100, **reason},
                 {"kind": "COMPLIMENTARY", "order_line_id": line_id, "units": 1, **reason}):
        refused = adjust(cashier, visit_id, **body)
        assert (refused.status_code, refused.json()["code"]) == (403, "FORBIDDEN"), body
    assert adjust(cashier, visit_id, kind="BILL_DISCOUNT", method="PERCENT", value_bp=500).json()["code"] == "REASON_REQUIRED"
    assert adjust(cashier, visit_id, kind="BILL_DISCOUNT", method="PERCENT", value_bp=500, **reason).status_code == 201
    charged = adjust(cashier, visit_id, kind="SERVICE_CHARGE")
    assert charged.status_code == 201, charged.content
    assert {(entry["kind"], entry["value_bp"], entry["created_by_id"], entry["created_by_name"])
            for entry in charged.json()["adjustments"]} == {
        ("BILL_DISCOUNT", 500, str(cashier_id), "Kiran Tester"), ("SERVICE_CHARGE", 1000, str(cashier_id), "Kiran Tester")}
    again = adjust(manager, visit_id, kind="SERVICE_CHARGE")
    assert (again.status_code, again.json()["code"]) == (409, "ADJUSTMENT_EXISTS")
    # A manager: everything, each once per target.
    assert adjust(manager, visit_id, kind="COMPLIMENTARY", order_line_id=line_id, units=3, **reason).json()["code"] == "INVALID_UNITS"
    assert adjust(manager, visit_id, kind="COMPLIMENTARY", order_line_id=line_id, units=1, **reason).status_code == 201
    assert adjust(manager, visit_id, kind="LINE_DISCOUNT", order_line_id=line_id, method="FIXED", value_paise=900,
                  **reason).status_code == 201
    assert adjust(manager, visit_id, kind="LINE_DISCOUNT", method="FIXED", value_paise=900, **reason).status_code == 400
    assert adjust(manager, visit_id, kind="BILL_DISCOUNT", method="PERCENT", **reason).status_code == 400
    set_ctx(alpha.tenant_id, alpha.owner_id)
    audits = all_rows("SELECT actor_id, reason, after_state FROM audit_event WHERE action = 'visit.adjustment_added'")
    assert len(audits) == 4 and {row["after_state"]["kind"] for row in audits} == {
        "BILL_DISCOUNT", "SERVICE_CHARGE", "COMPLIMENTARY", "LINE_DISCOUNT"}
    assert event_types(alpha).count("visit.adjustments_changed") == 4


def test_adjustments_change_the_estimate_exactly_as_the_arithmetic_says(alpha):
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000)
    visit_id = billing.served_visit(alpha)["visit_id"]
    owner = staff_client(alpha.owner_email)
    discounted = adjust(owner, visit_id, kind="BILL_DISCOUNT", method="PERCENT", value_bp=1000, reason="Regular guest")
    # 10% off 598.00 is 59.80; 538.20 at 2.5% is 13.455, which rounds up to 13.46 for each half.
    assert money(discounted.json()["preview"]) == {
        "gross_paise": 59800, "line_discount_paise": 0, "bill_discount_paise": 5980, "net_paise": 53820,
        "service_charge_paise": 0, "taxable_paise": 53820, "cgst_paise": 1346, "sgst_paise": 1346, "utgst_paise": 0,
        "round_off_paise": -12, "total_paise": 56500}
    charged = adjust(owner, visit_id, kind="SERVICE_CHARGE").json()["preview"]
    # The voluntary service charge is 10% of the net and is taxed with the food: 592.02 at 2.5% is 14.80.
    assert (charged["service_charge_paise"], charged["taxable_paise"], charged["cgst_paise"], charged["round_off_paise"],
            charged["total_paise"]) == (5382, 59202, 1480, 38, 62200)
    assert [(entry["kind"], entry["amount_paise"]) for entry in charged["adjustments"]] == [
        ("BILL_DISCOUNT", 5980), ("SERVICE_CHARGE", 5382)]


def test_an_adjustment_is_removed_by_a_manager_or_by_whoever_added_it(alpha):
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000)
    visit_id = billing.served_visit(alpha)["visit_id"]
    _, kiran = member(alpha, "CASHIER", "kiran")
    _, kamal = member(alpha, "CASHIER", "kamal")
    _, manager = member(alpha, "MANAGER", "meera")
    added = adjust(kiran, visit_id, kind="SERVICE_CHARGE").json()["adjustments"][0]["id"]
    url = f"/api/v1/staff/adjustments/{added}"
    assert kamal.delete(url).status_code == 403                       # another cashier
    removed = kiran.delete(url)
    assert removed.status_code == 200 and removed.json()["adjustments"] == []
    assert money(removed.json()["preview"]) == billing.BASE
    assert kiran.delete(url).status_code == 200                       # removing twice changes nothing
    again = adjust(kiran, visit_id, kind="SERVICE_CHARGE").json()["adjustments"][0]["id"]
    assert manager.delete(f"/api/v1/staff/adjustments/{again}").status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'visit.adjustment_removed'")["n"] == 2
    assert one("SELECT count(*) AS n FROM visit_adjustment WHERE removed_at IS NULL")["n"] == 0


def test_adjustments_belong_to_one_visit_and_to_a_service_charge_the_outlet_has_switched_on(alpha):
    billing.enable_billing(alpha)
    visit_id = billing.served_visit(alpha)["visit_id"]
    other_table, other_qr = make_table(alpha, "T2")
    other_line = scan_and_order(Client(), alpha, key="other-table", qr_raw=other_qr)["lines"][0]["id"]
    owner = staff_client(alpha.owner_email)
    off = adjust(owner, visit_id, kind="SERVICE_CHARGE")
    assert (off.status_code, off.json()["code"]) == (409, "SERVICE_CHARGE_DISABLED")
    foreign = adjust(owner, visit_id, kind="COMPLIMENTARY", order_line_id=other_line, units=1, reason="Wrong table")
    assert (foreign.status_code, foreign.json()["code"]) == (422, "INVALID_LINE")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM visit_adjustment")["n"] == 0


def test_a_stored_bill_replaces_the_estimate_and_freezes_the_adjustments(alpha):
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000)
    visit_id = billing.served_visit(alpha)["visit_id"]
    bill_id = billing.raw_bill(alpha, visit_id, discount=True)
    billing.raw_payment(alpha, bill_id, 10000)
    owner = staff_client(alpha.owner_email)
    body = owner.get(bill_url(visit_id)).json()
    assert body["preview"] is None and body["blockers"] == [] and body["buyer_details_required"] is False
    bill = body["bill"]
    assert (bill["id"], bill["status"], bill["invoice_number"]) == (str(bill_id), "ISSUED", "INV/2627/000001")
    assert money(bill) == billing.DISCOUNTED and (bill["paid_paise"], bill["due_paise"]) == (10000, 50900)
    assert bill["adjustments"] == [{"kind": "BILL_DISCOUNT", "method": "FIXED", "value_bp": None, "value_paise": 1800,
                                    "units": None, "order_line_id": None, "amount_paise": 1800}]
    assert [(entry["method"], entry["amount_paise"], entry["reversed"]) for entry in body["payments"]] == [
        ("CASH", 10000, False)]
    assert (bill["seller"]["gstin"], bill["seller"]["legal_name"]) == (billing.GSTIN, "Smoke Foods Private Limited")
    frozen = adjust(owner, visit_id, kind="SERVICE_CHARGE")
    assert (frozen.status_code, frozen.json()["code"]) == (409, "BILL_ISSUED")
    applied = body["adjustments"][0]["id"]
    assert owner.delete(f"/api/v1/staff/adjustments/{applied}").json()["code"] == "BILL_ISSUED"
```

In `tests/test_route_isolation.py`, in `_beta_ids`, add after the `membership = one(...)` line:

```python
    adjustment = billing.insert("visit_adjustment", {
        "tenant_id": beta.tenant_id, "outlet_id": beta.outlet_id, "visit_id": order["visit_id"],
        "kind": "SERVICE_CHARGE", "method": "PERCENT", "value_bp": 1000, "created_by_id": beta.owner_id})
```

add `"adjustment_id": adjustment["id"],` to the returned dictionary, and change the count to `assert checked == 67`.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_bill_preview.py tests/test_route_isolation.py -q`
Expected: the nine tests fail with 404 on `/staff/visits/…/bill` and `/adjustments`; the sweep fails with `assert 64 == 67`.

- [ ] **Step 3: What a bill in force forbids**

`api/billing/guard.py`:

```python
"""What a bill in force forbids. A bill is in force while it is ISSUED or PAID (not VOID).

This module imports nothing but the database helpers, so api/lines.py and api/staff.py can use it
without an import cycle. The database repeats every rule here (migration 024); these checks exist
so that the API answers 409 with a sentence instead of failing on a trigger."""
from api.db import one
from api.errors import DomainError


def bill_in_force(visit_id):
    """The visit's bill that is not void, if any."""
    return one("SELECT id, status, invoice_number FROM bill WHERE visit_id = %s AND status <> 'VOID'", [visit_id])


def _refuse(bill):
    raise DomainError("BILL_ISSUED", f"Bill {bill['invoice_number']} has been issued for this table. "
                      "A manager must void it before the order can change.", 409, {"bill_id": str(bill["id"])})


def require_no_bill(visit_id):
    bill = bill_in_force(visit_id)
    if bill:
        _refuse(bill)


def require_order_unbilled(order_id):
    """For code that holds an order line: the line's visit must have no bill in force."""
    bill = one("""SELECT b.id, b.invoice_number FROM bill b JOIN orders o ON o.visit_id = b.visit_id
                  WHERE o.id = %s AND b.status <> 'VOID'""", [order_id])
    if bill:
        _refuse(bill)
```

- [ ] **Step 4: The hash and the recomputation**

`api/billing/integrity.py` (this task uses its `MONEY` tuple; Task 8 stores the hash; Task 14 checks it):

```python
"""Proof that a stored bill is what was issued: a hash over its immutable content, and its figures
recomputed from its own rows. Used when a bill is issued and by `manage.py check_billing_integrity`."""
import hashlib
import json
from datetime import date, datetime, timezone
from uuid import UUID

from api.billing import tax

# Everything on a bill row except its state, the hash itself and the transaction marker.
STATE_COLUMNS = ("status", "paid_at", "voided_at", "voided_by_id", "void_reason")
UNHASHED = frozenset(STATE_COLUMNS) | {"content_hash", "created_txid"}
MONEY = ("gross_paise", "line_discount_paise", "bill_discount_paise", "net_paise", "service_charge_paise",
         "taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise", "round_off_paise", "total_paise")


def _canonical(value):
    """One spelling per value, whether it comes from Python or back from the database."""
    if isinstance(value, dict):
        return {str(key): _canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, (date, UUID)):
        return str(value)
    if hasattr(value, "obj"):  # psycopg's Jsonb wrapper around a value about to be written
        return _canonical(value.obj)
    return value


def content_hash(bill, lines, groups, adjustments):
    """SHA-256 of the canonical JSON of a bill's immutable columns and all its lines, tax groups and
    adjustments. Arguments are rows as {column: value}; the order of the lists does not matter."""
    content = {
        "bill": {column: value for column, value in bill.items() if column not in UNHASHED},
        "lines": sorted(lines, key=lambda row: row["line_no"]),
        "groups": sorted(groups, key=lambda row: (row["rate_bp"], row["hsn_sac"])),
        "adjustments": sorted(adjustments, key=lambda row: str(row["id"])),
    }
    text = json.dumps(_canonical(content), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).digest()


def recomputed(bill, lines, adjustments):
    """The bill's figures computed again from its own rows, with the arithmetic of its calc_version."""
    if bill["calc_version"] != tax.CALC_VERSION:
        raise ValueError(f"no arithmetic for calc_version {bill['calc_version']}")
    key_of = {row["id"]: row["order_line_id"] for row in lines}
    return tax.compute(
        [tax.Line(row["line_no"], row["order_line_id"], row["unit_price_paise"], row["quantity"],
                  row["tax_rate_bp"], row["hsn_sac"]) for row in lines],
        [tax.Adjustment(row["kind"], key_of.get(row["bill_line_id"]), row["method"], row["value_bp"],
                        row["value_paise"], row["units"], row["id"]) for row in adjustments],
        tax.Settings(bill["prices_include_tax"], bill["round_to_rupee"]),
        tax.Seller(bill["seller_registration_type"], bill["uses_utgst"]))


def problems(loaded):
    """What is wrong with a stored bill, as a list of short strings; [] when it is sound.
    loaded: the dict service.load_bill returns."""
    bill, found = loaded["bill"], []
    if bytes(bill["content_hash"]) != content_hash(bill, loaded["lines"], loaded["groups"], loaded["adjustments"]):
        found.append("content hash does not match the stored rows")
    figures = recomputed(bill, loaded["lines"], loaded["adjustments"])
    for name in MONEY:
        if getattr(figures, name) != bill[name]:
            found.append(f"{name} differs from the recomputed figure")
    stored = {row["order_line_id"]: row for row in loaded["lines"]}
    for line in figures.lines:
        row = stored[line.key]
        if (line.gross_paise, line.line_discount_paise, line.bill_discount_share_paise, line.net_paise,
                line.complimentary_qty) != (row["gross_paise"], row["line_discount_paise"],
                                            row["bill_discount_share_paise"], row["net_paise"], row["complimentary_qty"]):
            found.append(f"line {row['line_no']} differs from the recomputed figures")
    groups = {(row["rate_bp"], row["hsn_sac"]): row for row in loaded["groups"]}
    for group in figures.groups:
        row = groups.get((group.rate_bp, group.hsn_sac))
        if not row or (group.base_paise, group.service_charge_share_paise, group.taxable_paise, group.cgst_paise,
                       group.sgst_paise, group.utgst_paise) != (
                row["base_paise"], row["service_charge_share_paise"], row["taxable_paise"], row["cgst_paise"],
                row["sgst_paise"], row["utgst_paise"]):
            found.append(f"tax group {group.rate_bp}/{group.hsn_sac} differs from the recomputed figures")
    return found
```

- [ ] **Step 5: The service**

`api/billing/service.py`:

```python
"""The bill of a visit.

While a visit is open there is no bill row: the preview is computed on every request from the
order lines, the visit's adjustments, the outlet's settings and its legal profile. Issuing writes
the bill once, complete, in one transaction; after that only its state moves (ISSUED -> PAID or
VOID), and everything a screen or a PDF shows of it is read back from its own rows.

Lock order of every billing transaction: the dining_table row, the dining_visit row
(staff.locked_visit), order_line and service_request rows, the bill row, the invoice_series row,
and the outlet's event mutex last (services.emit).
"""
from dataclasses import asdict, dataclass

from django.db import transaction

from api.billing import guard, integrity, tax
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.policy import MANAGERS
from api.services import audit, emit
from api.staff import locked_visit

DOCUMENT_TYPE = {"REGULAR": "TAX_INVOICE", "COMPOSITION": "BILL_OF_SUPPLY", "UNREGISTERED": "BILL"}
# Rule 46: the buyer's name and address are needed where the value of the supply is Rs 50,000 or more.
BUYER_DETAILS_FROM_PAISE = 5_000_000
LINE_KINDS = ("LINE_DISCOUNT", "COMPLIMENTARY")
LINE_KEYS = ("line_no", "order_line_id", "item_name", "variant_name", "modifiers_text", "hsn_sac", "tax_rate_bp",
             "unit_price_paise", "quantity", "complimentary_qty", "gross_paise", "line_discount_paise",
             "bill_discount_share_paise", "net_paise")
GROUP_KEYS = ("rate_bp", "hsn_sac", "base_paise", "service_charge_share_paise", "taxable_paise", "cgst_paise",
              "sgst_paise", "utgst_paise")
ADJUSTMENT_KEYS = ("kind", "method", "value_bp", "value_paise", "units")
SNAPSHOT_KEYS = ("state_name", "address_line1", "address_line2", "city", "pincode", "phone", "email", "pan",
                 "certificates", "bill_header", "bill_footer")
SCREEN_SETTINGS = ("service_charge_enabled", "service_charge_bp", "tip_enabled", "cashier_discount_limit_bp",
                   "default_bill_template")


# --- what a bill is computed from --------------------------------------------------------------

def seller_of(outlet_id):
    """The outlet's legal profile as the seller of a bill, with the state's name, whether it charges
    UTGST, and the storage key of the logo a bill prints. None while the outlet has no profile."""
    return one(
        """SELECT p.*, s.name AS state_name, s.uses_utgst, coalesce(own.storage_key, logo.storage_key) AS logo_key
           FROM outlet_legal_profile p
           JOIN gst_state s ON s.code = p.state_code
           JOIN outlet o ON o.id = p.outlet_id
           JOIN brand b ON b.id = o.brand_id
           LEFT JOIN outlet_brand_override obo ON obo.outlet_id = o.id
           LEFT JOIN media_asset own ON own.id = p.bill_logo_asset_id AND own.status = 'READY'
           LEFT JOIN media_asset logo ON logo.id = coalesce(obo.logo_asset_id, b.logo_asset_id) AND logo.status = 'READY'
           WHERE p.outlet_id = %s""", [outlet_id])


def order_lines(visit_id, default_category_id):
    """Every order line of the visit in the order a bill lists them. The tax category is resolved
    now, not when the order was placed: the item's own, else the outlet default (which may be None)."""
    return all_rows(
        """SELECT ol.id, ol.item_name_snapshot AS item_name, ol.variant_name_snapshot AS variant_name,
                  ol.base_unit_paise + ol.modifier_unit_paise AS unit_price_paise,
                  ol.quantity - ol.cancelled_qty AS quantity,
                  ol.queued_qty + ol.preparing_qty + ol.ready_qty AS outstanding,
                  coalesce(mi.tax_category_id, %s) AS tax_category_id,
                  coalesce((SELECT string_agg(lm.option_name_snapshot, ', ' ORDER BY lm.id)
                            FROM line_modifier lm WHERE lm.line_id = ol.id), '') AS modifiers_text
           FROM order_line ol JOIN orders o ON o.id = ol.order_id
           JOIN outlet_offering oo ON oo.id = ol.offering_id
           JOIN item_variant iv ON iv.id = oo.variant_id
           JOIN menu_item mi ON mi.id = iv.item_id
           WHERE o.visit_id = %s
           ORDER BY o.placed_at, o.id, ol.created_at, ol.id""", [default_category_id, visit_id])


def active_adjustments(visit_id):
    return all_rows(
        """SELECT a.id, a.kind, a.order_line_id, a.method, a.value_bp, a.value_paise, a.units, a.reason,
                  a.created_by_id, u.full_name AS created_by_name, a.created_at
           FROM visit_adjustment a LEFT JOIN staff_user u ON u.id = a.created_by_id
           WHERE a.visit_id = %s AND a.removed_at IS NULL ORDER BY a.created_at, a.id""", [visit_id])


@dataclass
class Draft:
    """A visit's bill as it would be issued now."""
    settings: dict
    seller: dict | None
    lines: list          # the order lines with billable units, numbered, each with its rate and HSN/SAC
    adjustments: list    # the visit's active adjustments
    outstanding: int     # units still queued, being prepared or ready
    blockers: list       # what stops an issue
    figures: tax.BillFigures | None


def draft_of(visit, settings=None):
    """visit: a dining_visit row. settings: the outlet_billing_settings row if the caller holds it."""
    settings = settings or one("SELECT * FROM outlet_billing_settings WHERE outlet_id = %s", [visit["outlet_id"]])
    seller = seller_of(visit["outlet_id"])
    rows = order_lines(visit["id"], settings["default_tax_category_id"])
    lines = [row for row in rows if row["quantity"] > 0]
    outstanding = sum(row["outstanding"] for row in rows)
    adjustments = active_adjustments(visit["id"])
    untaxed = any(row["tax_category_id"] is None for row in lines)
    blockers = [code for code, applies in (
        ("BILLING_MODE_EXTERNAL", settings["billing_mode"] != "DINEBRIDGE"),
        ("LEGAL_PROFILE_MISSING", seller is None),
        ("TAX_SETTINGS_MISSING", untaxed),
        ("VISIT_NOT_IN_CHECKOUT", visit["status"] != "CHECKOUT"),
        ("OUTSTANDING_UNITS", outstanding > 0),
        ("NO_BILLABLE_UNITS", not lines)) if applies]
    figures = None
    if seller and lines and not untaxed:
        categories = {row["id"]: row for row in all_rows(
            "SELECT id, rate_bp, hsn_sac FROM tax_category WHERE tenant_id = %s", [visit["tenant_id"]])}
        for number, row in enumerate(lines, start=1):
            category = categories[row["tax_category_id"]]
            row.update(line_no=number, rate_bp=category["rate_bp"], hsn_sac=category["hsn_sac"])
        figures = tax.compute(
            [tax.Line(row["line_no"], row["id"], row["unit_price_paise"], row["quantity"], row["rate_bp"],
                      row["hsn_sac"]) for row in lines],
            [tax.Adjustment(row["kind"], row["order_line_id"], row["method"], row["value_bp"], row["value_paise"],
                            row["units"], row["id"]) for row in adjustments],
            tax.Settings(settings["prices_include_tax"], settings["round_to_rupee"]),
            tax.Seller(seller["registration_type"], seller["uses_utgst"]))
    return Draft(settings, seller, lines, adjustments, outstanding, blockers, figures)


def figures_json(draft):
    """A preview in the shape of a bill's figures (the `Figures` type of docs/api.md)."""
    figures, rows = draft.figures, {row["id"]: row for row in draft.lines}
    return {
        "document_type": DOCUMENT_TYPE[draft.seller["registration_type"]],
        "prices_include_tax": figures.prices_include_tax, "round_to_rupee": figures.round_to_rupee,
        "uses_utgst": draft.seller["uses_utgst"],
        "lines": [{"line_no": line.line_no, "order_line_id": line.key, "item_name": rows[line.key]["item_name"],
                   "variant_name": rows[line.key]["variant_name"], "modifiers_text": rows[line.key]["modifiers_text"],
                   "hsn_sac": line.hsn_sac, "tax_rate_bp": line.tax_rate_bp, "unit_price_paise": line.unit_price_paise,
                   "quantity": line.quantity, "complimentary_qty": line.complimentary_qty,
                   "gross_paise": line.gross_paise, "line_discount_paise": line.line_discount_paise,
                   "bill_discount_share_paise": line.bill_discount_share_paise, "net_paise": line.net_paise}
                  for line in figures.lines],
        "tax_groups": [asdict(group) for group in figures.groups],
        "adjustments": [{"kind": entry.adjustment.kind, "order_line_id": entry.adjustment.line_key,
                         "method": entry.adjustment.method, "value_bp": entry.adjustment.value_bp,
                         "value_paise": entry.adjustment.value_paise, "units": entry.adjustment.units,
                         "amount_paise": entry.amount_paise} for entry in figures.adjustments],
        **{name: getattr(figures, name) for name in integrity.MONEY}}


# --- reading a stored bill ---------------------------------------------------------------------

def load_bill(bill_id):
    """A bill with everything a screen, the PDF or the integrity check needs, as plain rows.
    Nothing here reads a current setting: every value comes from the bill's own rows. None if
    the bill does not exist (or is another tenant's)."""
    bill = one("SELECT * FROM bill WHERE id = %s", [bill_id])
    if not bill:
        return None
    replaced = one("SELECT invoice_number FROM bill WHERE id = %s", [bill["replaces_bill_id"]]) if bill["replaces_bill_id"] else None
    return {
        "bill": bill,
        "lines": all_rows("SELECT * FROM bill_line WHERE bill_id = %s ORDER BY line_no", [bill_id]),
        "groups": all_rows("SELECT * FROM bill_tax_group WHERE bill_id = %s ORDER BY rate_bp, hsn_sac", [bill_id]),
        "adjustments": all_rows("SELECT * FROM bill_adjustment WHERE bill_id = %s ORDER BY granted_at, id", [bill_id]),
        "payments": all_rows("SELECT * FROM payment WHERE bill_id = %s ORDER BY received_at, tender_no, id", [bill_id]),
        "credit_note": one("SELECT * FROM credit_note WHERE bill_id = %s", [bill_id]),
        "replaces_invoice_number": replaced["invoice_number"] if replaced else None,
        # Both frozen at issue: the printed time of an old bill never moves, and a guest's copy can
        # name the cashier without reading staff accounts.
        "timezone": bill["seller_snapshot"].get("timezone") or "Asia/Kolkata",
        "issued_by_name": bill["seller_snapshot"].get("cashier_name"),
    }


def paid_paise(bill_id):
    """What has been received for a bill, net of reversals and refunds."""
    return one("SELECT coalesce(sum(amount_paise), 0)::bigint AS paid FROM payment WHERE bill_id = %s", [bill_id])["paid"]


def bill_json(loaded, staff=False):
    """A stored bill as the `Bill` type of docs/api.md. staff=False leaves out what a guest must not
    read: why a bill was voided or credited."""
    bill, snapshot, note = loaded["bill"], loaded["bill"]["seller_snapshot"], loaded["credit_note"]
    order_line_of = {row["id"]: row["order_line_id"] for row in loaded["lines"]}
    reversed_ids = {row["reverses_payment_id"] for row in loaded["payments"]}
    paid = sum(row["amount_paise"] for row in loaded["payments"])
    body = {
        "id": bill["id"], "visit_id": bill["visit_id"], "status": bill["status"],
        "invoice_number": bill["invoice_number"], "sequence_in_visit": bill["sequence_in_visit"],
        "replaces_invoice_number": loaded["replaces_invoice_number"], "table_label": bill["table_label"],
        "issued_at": bill["issued_at"], "business_date": bill["business_date"],
        "document_type": bill["document_type"], "prices_include_tax": bill["prices_include_tax"],
        "round_to_rupee": bill["round_to_rupee"], "uses_utgst": bill["uses_utgst"],
        "lines": [{key: row[key] for key in LINE_KEYS} for row in loaded["lines"]],
        "tax_groups": [{key: row[key] for key in GROUP_KEYS} for row in loaded["groups"]],
        "adjustments": [{**{key: row[key] for key in ADJUSTMENT_KEYS}, "order_line_id": order_line_of.get(row["bill_line_id"]),
                         "amount_paise": row["amount_paise"]} for row in loaded["adjustments"]],
        **{name: bill[name] for name in integrity.MONEY},
        "seller": {"registration_type": bill["seller_registration_type"], "legal_name": bill["seller_legal_name"],
                   "trade_name": bill["seller_trade_name"], "gstin": bill["seller_gstin"],
                   "fssai_number": bill["seller_fssai_number"], "state_code": bill["seller_state_code"],
                   **{key: snapshot.get(key) for key in SNAPSHOT_KEYS}},
        "buyer": {"name": bill["buyer_name"], "gstin": bill["buyer_gstin"], "address": bill["buyer_address"]},
        "paid_paise": paid, "due_paise": bill["total_paise"] - paid if bill["status"] == "ISSUED" else 0,
        "paid_at": bill["paid_at"], "voided_at": bill["voided_at"],
        "payments": [{"id": row["id"], "method": row["method"], "amount_paise": row["amount_paise"],
                      "reference": row["reference"], "received_at": row["received_at"],
                      "reverses_payment_id": row["reverses_payment_id"], "credit_note_id": row["credit_note_id"],
                      "reversed": row["id"] in reversed_ids} for row in loaded["payments"]],
        "credit_note": note and {"id": note["id"], "credit_note_number": note["credit_note_number"],
                                 "issued_at": note["issued_at"], "total_paise": note["total_paise"]},
    }
    if staff:
        body["void_reason"] = bill["void_reason"]
        if note:
            body["credit_note"]["reason"] = note["reason"]
    return body


def tips_json(bill_id):
    """The tips recorded against a bill, each with who shares it. Staff only: guests never see tips."""
    tips = all_rows("""SELECT t.id, t.amount_paise, t.method, t.recorded_at, t.reverses_tip_id,
                              EXISTS (SELECT 1 FROM tip r WHERE r.reverses_tip_id = t.id) AS reversed
                       FROM tip t WHERE t.bill_id = %s ORDER BY t.recorded_at, t.id""", [bill_id])
    shares = all_rows("""SELECT s.tip_id, s.staff_user_id, u.full_name, s.amount_paise, s.basis
                         FROM tip_share s JOIN tip t ON t.id = s.tip_id
                         LEFT JOIN staff_user u ON u.id = s.staff_user_id
                         WHERE t.bill_id = %s ORDER BY s.amount_paise DESC, s.staff_user_id""", [bill_id])
    for tip in tips:
        tip["shares"] = [{key: share[key] for key in ("staff_user_id", "full_name", "amount_paise", "basis")}
                         for share in shares if share["tip_id"] == tip["id"]]
    return tips


def bill_detail(bill_id):
    """What every staff route that acts on a bill answers with (the `BillDetail` type)."""
    loaded = load_bill(bill_id)
    if not loaded:
        raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
    visit = one("SELECT status FROM dining_visit WHERE id = %s", [loaded["bill"]["visit_id"]])
    return {"bill": bill_json(loaded, staff=True), "tips": tips_json(bill_id), "visit_closed": visit["status"] == "CLOSED"}


def served_by(visit_id):
    """Who served this visit's food and how many units each, in the order of their first "Served".
    Moves that were undone do not count. This is what a tip is shared by."""
    return all_rows(
        """SELECT e.actor_id AS user_id, u.full_name, sum(e.quantity)::integer AS units
           FROM line_progress_event e
           JOIN order_line ol ON ol.id = e.line_id JOIN orders o ON o.id = ol.order_id
           LEFT JOIN staff_user u ON u.id = e.actor_id
           WHERE o.visit_id = %s AND e.to_state = 'SERVED' AND e.reverses_id IS NULL
             AND NOT EXISTS (SELECT 1 FROM line_progress_event undo WHERE undo.reverses_id = e.id)
           GROUP BY e.actor_id, u.full_name ORDER BY min(e.id)""", [visit_id])


def outlet_staff(tenant_id, outlet_id):
    """The active members of an outlet: the people a tip can be given to by name."""
    return all_rows(
        """SELECT DISTINCT u.id AS user_id, u.full_name FROM staff_membership m JOIN staff_user u ON u.id = m.user_id
           WHERE m.tenant_id = %s AND m.active AND u.is_active AND (m.outlet_id IS NULL OR m.outlet_id = %s)
           ORDER BY u.full_name, u.id""", [tenant_id, outlet_id])


def visit_bill(visit_id):
    """Everything the staff visit panel shows about a visit's bill (the `VisitBill` type)."""
    visit = one("""SELECT dv.id, dv.tenant_id, dv.outlet_id, dv.status, dt.label AS table_label
                   FROM dining_visit dv JOIN dining_table dt ON dt.id = dv.table_id WHERE dv.id = %s""", [visit_id])
    if not visit:
        raise DomainError("VISIT_NOT_FOUND", "Visit not found.", 404)
    draft = draft_of(visit)
    current = guard.bill_in_force(visit_id)
    estimating = current is None and visit["status"] in ("OPEN", "CHECKOUT")
    bill = bill_json(load_bill(current["id"]), staff=True) if current else None
    return {
        "visit_id": visit_id, "visit_status": visit["status"], "table_label": visit["table_label"],
        "mode": draft.settings["billing_mode"],
        "preview": figures_json(draft) if estimating and draft.figures else None,
        "bill": bill,
        "adjustments": draft.adjustments,
        "payments": bill["payments"] if bill else [],
        "tips": tips_json(current["id"]) if current else [],
        "previous_bills": all_rows(
            """SELECT id, invoice_number, total_paise, issued_at, voided_at, void_reason FROM bill
               WHERE visit_id = %s AND status = 'VOID' ORDER BY sequence_in_visit""", [visit_id]),
        "blockers": draft.blockers if estimating else [],
        "buyer_details_required": bool(estimating and draft.figures
                                       and draft.figures.taxable_paise >= BUYER_DETAILS_FROM_PAISE),
        "settings": {key: draft.settings[key] for key in SCREEN_SETTINGS},
        "served_by": served_by(visit_id),
        "staff": outlet_staff(visit["tenant_id"], visit["outlet_id"]),
    }


# --- adjustments of an open visit --------------------------------------------------------------

def _changed(target, visit_id):
    emit(target["tenant_id"], target["outlet_id"], [("visit.adjustments_changed", {"visit_id": str(visit_id)})], visit_id)


def add_adjustment(visit_id, actor_id, roles, data):
    """Add a discount, complimentary units or the voluntary service charge to a visit.
    data: AdjustmentInput.validated_data. roles: the caller's roles at the outlet.

    Who may: a service charge, anyone at the till. A bill discount, managers; a cashier only as a
    percentage up to the outlet's cashier_discount_limit_bp. Line discounts and complimentary
    units, managers only."""
    kind, reason = data["kind"], (data.get("reason") or "").strip()
    manager = bool(roles & MANAGERS)
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        if visit["status"] not in ("OPEN", "CHECKOUT"):
            raise DomainError("INVALID_VISIT_STATE", "Only a table that is being served or billed can be adjusted.", 409)
        guard.require_no_bill(visit_id)
        settings = one("""SELECT service_charge_enabled, service_charge_bp, cashier_discount_limit_bp
                          FROM outlet_billing_settings WHERE outlet_id = %s""", [target["outlet_id"]])
        row = {"tenant_id": target["tenant_id"], "outlet_id": target["outlet_id"], "visit_id": visit_id, "kind": kind,
               "order_line_id": data.get("order_line_id") if kind in LINE_KINDS else None,
               "method": None, "value_bp": None, "value_paise": None, "units": None, "reason": reason,
               "created_by_id": actor_id}
        if kind == "SERVICE_CHARGE":
            if not settings["service_charge_enabled"]:
                raise DomainError("SERVICE_CHARGE_DISABLED", "This outlet does not use a service charge.", 409)
            # The outlet's rate, copied now: a later change of the setting does not reach this visit.
            row.update(method="PERCENT", value_bp=settings["service_charge_bp"])
        else:
            within_limit = (kind == "BILL_DISCOUNT" and data.get("method") == "PERCENT"
                            and data["value_bp"] <= settings["cashier_discount_limit_bp"])
            if not manager and not within_limit:
                raise DomainError("FORBIDDEN", "A manager must give this discount.", 403)
            if len(reason) < 3:
                raise DomainError("REASON_REQUIRED", "Say why, in a few words.", 422)
            if kind == "COMPLIMENTARY":
                row["units"] = data["units"]
            else:
                row["method"] = data["method"]
                row["value_bp" if data["method"] == "PERCENT" else "value_paise"] = (
                    data["value_bp"] if data["method"] == "PERCENT" else data["value_paise"])
        if kind in LINE_KINDS:
            line = one("""SELECT ol.quantity - ol.cancelled_qty AS billable FROM order_line ol
                          JOIN orders o ON o.id = ol.order_id WHERE ol.id = %s AND o.visit_id = %s""",
                       [row["order_line_id"], visit_id])
            if not line or line["billable"] < 1:
                raise DomainError("INVALID_LINE", "That dish is not on this table's bill.", 422)
            if kind == "COMPLIMENTARY" and row["units"] > line["billable"]:
                raise DomainError("INVALID_UNITS", f"Only {line['billable']} of this dish can be complimentary.", 422)
        if one("""SELECT id FROM visit_adjustment WHERE visit_id = %s AND kind = %s AND removed_at IS NULL
                  AND order_line_id IS NOT DISTINCT FROM %s::uuid""", [visit_id, kind, row["order_line_id"]]):
            raise DomainError("ADJUSTMENT_EXISTS", "That is already applied. Remove it first to change it.", 409)
        columns = ", ".join(row)
        saved = one(f"INSERT INTO visit_adjustment({columns}) VALUES ({', '.join(['%s'] * len(row))}) RETURNING id",
                    list(row.values()))
        audit(target["tenant_id"], target["outlet_id"], actor_id, "visit.adjustment_added", "visit_adjustment", saved["id"],
              reason=reason or None,
              after={"kind": kind, "order_line_id": str(row["order_line_id"]) if row["order_line_id"] else None,
                     "method": row["method"], "value_bp": row["value_bp"], "value_paise": row["value_paise"],
                     "units": row["units"]})
        _changed(target, visit_id)
    return saved["id"]


def remove_adjustment(adjustment_id, actor_id, roles):
    """Take an adjustment off a visit: a manager, or the person who added it. Returns the visit ID."""
    found = one("SELECT visit_id FROM visit_adjustment WHERE id = %s", [adjustment_id])
    if not found:
        raise DomainError("ADJUSTMENT_NOT_FOUND", "Adjustment not found.", 404)
    with transaction.atomic():
        target, table, visit = locked_visit(found["visit_id"])
        row = one("SELECT * FROM visit_adjustment WHERE id = %s FOR UPDATE", [adjustment_id])
        if row["removed_at"] is None:
            guard.require_no_bill(row["visit_id"])
            if not roles & MANAGERS and row["created_by_id"] != actor_id:
                raise DomainError("FORBIDDEN", "Only a manager or the person who added this can remove it.", 403)
            execute("UPDATE visit_adjustment SET removed_at = now(), removed_by_id = %s WHERE id = %s",
                    [actor_id, adjustment_id])
            audit(target["tenant_id"], target["outlet_id"], actor_id, "visit.adjustment_removed", "visit_adjustment",
                  adjustment_id, reason=row["reason"] or None,
                  before={"kind": row["kind"], "method": row["method"], "value_bp": row["value_bp"],
                          "value_paise": row["value_paise"], "units": row["units"]})
            _changed(target, row["visit_id"])
    return found["visit_id"]
```

- [ ] **Step 6: Inputs and routes**

Append to `api/billing/serializers.py`:

```python
METHODS = ["CASH", "CARD_OFFLINE", "UPI_OFFLINE", "OTHER"]


class AdjustmentInput(serializers.Serializer):
    kind = serializers.ChoiceField(choices=["BILL_DISCOUNT", "LINE_DISCOUNT", "COMPLIMENTARY", "SERVICE_CHARGE"])
    order_line_id = serializers.UUIDField(required=False, allow_null=True)
    method = serializers.ChoiceField(choices=["PERCENT", "FIXED"], required=False, allow_null=True)
    value_bp = serializers.IntegerField(min_value=1, max_value=10000, required=False, allow_null=True)
    value_paise = serializers.IntegerField(min_value=1, max_value=10**10, required=False, allow_null=True)
    units = serializers.IntegerField(min_value=1, max_value=20, required=False, allow_null=True)
    reason = serializers.CharField(max_length=200, allow_blank=True, required=False, default="")

    def validate(self, attrs):
        kind = attrs["kind"]
        if kind in ("LINE_DISCOUNT", "COMPLIMENTARY") and not attrs.get("order_line_id"):
            raise serializers.ValidationError({"order_line_id": "Choose the dish this applies to."})
        if kind == "COMPLIMENTARY" and not attrs.get("units"):
            raise serializers.ValidationError({"units": "Say how many are complimentary."})
        if kind in ("BILL_DISCOUNT", "LINE_DISCOUNT"):
            value = {"PERCENT": "value_bp", "FIXED": "value_paise"}.get(attrs.get("method"))
            if not value or not attrs.get(value):
                raise serializers.ValidationError({"method": "A discount is PERCENT with value_bp or FIXED with value_paise."})
        return attrs
```

In `api/billing/views.py`, replace the import block (everything above `OWNERS = `) with:

```python
"""Staff, guest and public routes of billing."""
from rest_framework.response import Response

from api.billing import config, service
from api.billing.serializers import (AdjustmentInput, BillingSettingsInput, LegalProfileInput, TaxCategoryInput,
                                     TaxCategoryUpdateInput)
from api.security import limits
from api.security.policy import AccessPolicy, staff_route
```

and append:

```python
@staff_route(["GET"], entity="visit")
def visit_bill(request, principal, target, visit_id):
    """The estimate while the visit is open, the bill once one is issued. Every staff role reads it."""
    return Response(service.visit_bill(visit_id))


@staff_route(["POST"], entity="visit", roles=TILL)
def adjustments(request, principal, target, visit_id):
    serializer = AdjustmentInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    service.add_adjustment(visit_id, principal.id, target.roles, serializer.validated_data)
    return Response(service.visit_bill(visit_id), status=201)


@staff_route(["DELETE"], entity="adjustment", roles=TILL)
def adjustment_remove(request, principal, target, adjustment_id):
    visit_id = service.remove_adjustment(adjustment_id, principal.id, target.roles)
    return Response(service.visit_bill(visit_id))
```

In `dinebridge/urls.py`, append to `urlpatterns`:

```python
    path("api/v1/staff/visits/<uuid:visit_id>/bill", billing_views.visit_bill),
    path("api/v1/staff/visits/<uuid:visit_id>/adjustments", billing_views.adjustments),
    path("api/v1/staff/adjustments/<uuid:adjustment_id>", billing_views.adjustment_remove),
```

- [ ] **Step 7: Run**

Run: `uv run pytest tests/test_bill_preview.py tests/test_route_isolation.py -q`
Expected: every test passes (`tests/test_bill_preview.py`: 9 passed; the sweep checks 67).

Run: `uv run pytest -q`
Expected: every test passes.

Checked while writing this plan: the Python compiles and passes `pyflakes`; every SQL string parses; the queries that touch only existing tables were run through `EXPLAIN` on the development database (`order_lines` without the new column, `served_by`, `outlet_staff`, the visit lookups); every figure asserted in `tests/test_bill_preview.py` was computed with `tax.compute` (18%: 5382 each half, 706.00; inclusive: 569.52 + 2 × 14.24; 10% off: 13.46 each half, 565.00; with the service charge: 53.82, 14.80 each half, 622.00). **Unverified:** nothing here has run against the new tables.

- [ ] **Step 8: Commit**

```bash
git add api/billing/guard.py api/billing/integrity.py api/billing/service.py api/billing/serializers.py \
        api/billing/views.py dinebridge/urls.py tests/test_bill_preview.py tests/test_route_isolation.py
git commit -m "feat(billing): the estimate of an open visit; discounts, complimentary units and the voluntary service charge"
```

---

### Task 8: Issue a bill

`preview → ISSUED`. Issuing computes the bill once more under the table and visit locks, takes the next number of the outlet's series, and writes the bill with its lines, tax groups and adjustments in one transaction. From then on nothing but its state ever changes.

**The transaction, in order** (the lock order is the one in the docstring of `api/billing/service.py`):

1. `staff.locked_visit`: the `dining_table` row, then the `dining_visit` row.
2. A bill already `ISSUED` for the visit: return it, write nothing (200).
3. The visit must be in `CHECKOUT`; the outlet's settings row is read `FOR SHARE` (an owner switching the mode holds it `FOR UPDATE`) and must say `DINEBRIDGE`.
4. Every order line of the visit is locked; the draft is computed. Refusals: no legal profile, units still outstanding, nothing billable, no tax category, a total other than the one the cashier confirmed (409 `BILL_CHANGED` with the new preview), a buyer GSTIN on an outlet that must e-invoice, missing buyer details at ₹50,000 or more.
5. The guest's "bill, please" call is resolved.
6. `numbering.allocate` locks the series row; the bill and its children are inserted with IDs made here, so the content hash can be computed before the insert.
7. The stored rows are read back: their hash and their recomputed figures must match, or the transaction fails.
8. A bill of zero (everything complimentary) is settled at once: `PAID`, visit closed.
9. `bill_assert_consistent`, then the events, last.

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| The stored bill: figures, seller snapshot, number, business date, hash; audit; `bill.issued` with IDs and amounts only | `test_a_cashier_issues_the_bill_and_it_is_stored_complete` |
| Issue is idempotent | `test_issuing_twice_returns_the_same_bill_and_uses_one_number` |
| Refused in `OPEN`, in `EXTERNAL` mode, with outstanding units, with a changed total; a refused issue touches no number | `test_a_bill_is_refused_until_the_visit_is_ready_for_one` |
| Owner, manager, cashier issue; every role of the outlet reads a bill; the day's list is for the till; another outlet's manager gets 403 | `test_only_the_till_issues_and_everyone_at_the_outlet_reads` |
| Numbers run on across tables; a bill issued at 00:01 on 1 April local time starts the new year's series at 1; the business date follows the outlet's clock | `test_numbers_run_on_across_tables_and_start_again_on_the_first_of_april` |
| A zero bill is paid and the table closed at issue | `test_a_bill_of_nothing_is_paid_and_the_table_closed_at_issue` |
| Buyer details: optional; required at a taxable value of ₹50,000; a buyer GSTIN is refused where e-invoicing applies | `test_buyer_details_are_optional_until_the_law_asks_for_them` |
| An unregistered seller: document `BILL`, no tax, its own series keyed on the outlet | `test_an_unregistered_seller_issues_a_plain_bill_in_its_own_series` |
| Nothing that changes later changes an issued bill (profile, category name, dish name, settings, time zone) | `test_nothing_that_changes_later_changes_an_issued_bill` |
| 120 billing writes a minute per person | `test_the_issue_limit_counts_writes_per_person` |
| Another tenant's visit, outlet or bill: 403 | the route sweep, with `bill_id` (count 70) |

Settled while writing this plan (the spec is updated): the seller snapshot also freezes the outlet's time zone and the cashier's first name, so that an old bill prints the same time for ever and a guest's copy can name the cashier without reading staff accounts; `settle` lives in `api/billing/service.py`, because a zero bill is settled by `issue` itself (the spec had `PaymentService.record` as its only caller; from Task 9 it is the only other one).

**Files:**
- Create: `tests/test_bill_issue.py`
- Modify: `api/billing/service.py`, `api/billing/serializers.py`, `api/billing/views.py`, `dinebridge/urls.py`, `tests/billing.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: Helpers and failing tests**

Append to `tests/billing.py`:

```python
# --- through the services (from Task 8 on) -----------------------------------------------------

def issue(r, visit_id, **buyer):
    """Issue the visit's bill at whatever the preview says, as the owner. Returns the bill ID."""
    from api.billing import service
    set_ctx(r.tenant_id, r.owner_id)
    total = service.visit_bill(visit_id)["preview"]["total_paise"]
    return service.issue(visit_id, r.owner_id, total, buyer or None)[0]


def billed_visit(r, qr_raw=None, key="bill-order"):
    """served_visit() and its issued bill. Returns (order, bill_id)."""
    order = served_visit(r, qr_raw=qr_raw, key=key)
    return order, issue(r, order["visit_id"])
```

`tests/test_bill_issue.py`:

```python
"""Issuing a bill: what is refused, what is written, and that it never changes afterwards."""
from datetime import datetime, timezone

from django.test import Client
from django.utils import timezone as django_timezone

from api import staff
from api.billing import integrity, numbering, service
from api.db import all_rows, execute, one
from tests import billing
from tests.factory import event_types, make_table, member, post, scan_and_order, set_ctx, sibling_outlet, staff_client

TOTAL = billing.BASE["total_paise"]


def bill_url(visit_id):
    return f"/api/v1/staff/visits/{visit_id}/bill"


def issue(client, visit_id, total=TOTAL, **buyer):
    return post(client, bill_url(visit_id), {"expected_total_paise": total, **buyer})


def this_year():
    """The two-year label of today's financial year in the test outlet's time zone, e.g. '2627'."""
    fy = numbering.fy_start_year(django_timezone.now(), "Asia/Kolkata")
    return f"{fy % 100:02d}{(fy + 1) % 100:02d}"


def test_a_cashier_issues_the_bill_and_it_is_stored_complete(alpha):
    billing.enable_billing(alpha)
    order = billing.served_visit(alpha)
    visit_id = order["visit_id"]
    cashier_id, cashier = member(alpha, "CASHIER", "kiran")
    issued = issue(cashier, visit_id)
    assert issued.status_code == 201, issued.content
    bill = issued.json()["bill"]
    assert (bill["status"], bill["invoice_number"], bill["sequence_in_visit"], bill["replaces_invoice_number"]) == (
        "ISSUED", f"INV/{this_year()}/000001", 1, None)
    assert {name: bill[name] for name in integrity.MONEY} == billing.BASE
    assert (bill["paid_paise"], bill["due_paise"], bill["table_label"], bill["document_type"]) == (0, TOTAL, "T1", "TAX_INVOICE")
    assert bill["seller"] == {
        "registration_type": "REGULAR", "legal_name": "Smoke Foods Private Limited", "trade_name": "Smoke Kitchen",
        "gstin": billing.GSTIN, "fssai_number": billing.FSSAI, "state_code": "29", "state_name": "Karnataka",
        "address_line1": "12 MG Road", "address_line2": "", "city": "Bengaluru", "pincode": "560001", "phone": "",
        "email": "", "pan": "ABCDE1234F", "certificates": [], "bill_header": "", "bill_footer": ""}
    assert issued.json()["preview"] is None and issued.json()["blockers"] == []

    set_ctx(alpha.tenant_id, alpha.owner_id)
    stored = service.load_bill(bill["id"])
    row = stored["bill"]
    assert (row["issued_by_id"], row["issuer_key"], row["serial_no"], row["calc_version"], row["template_version"]) == (
        cashier_id, billing.GSTIN, 1, 1, 1)
    assert row["business_date"] == one("SELECT outlet_business_date(%s, now()) AS day", [alpha.outlet_id])["day"]
    assert (row["seller_snapshot"]["cashier_name"], row["seller_snapshot"]["timezone"],
            row["seller_snapshot"]["profile_version"]) == ("Kiran", "Asia/Kolkata", 1)
    assert integrity.problems(stored) == []                      # the hash and the recomputed figures agree
    assert billing.violations(bill["id"]) == set()
    billing.flush_constraints()                                  # and so does the commit-time check
    assert [(str(line["order_line_id"]), line["quantity"], line["net_paise"]) for line in stored["lines"]] == [
        (order["lines"][0]["id"], 2, 59800)]
    audit = one("SELECT actor_id, after_state FROM audit_event WHERE action = 'bill.issued'")
    assert audit == {"actor_id": cashier_id, "after_state": {
        "invoice_number": bill["invoice_number"], "total_paise": TOTAL, "sequence_in_visit": 1}}
    assert event_types(alpha)[-1] == "bill.issued"
    payload = one("SELECT payload FROM domain_event WHERE event_type = 'bill.issued'")["payload"]
    assert payload == {"bill_id": bill["id"], "visit_id": visit_id, "invoice_number": bill["invoice_number"],
                       "total_paise": TOTAL, "sequence_in_visit": 1}


def test_issuing_twice_returns_the_same_bill_and_uses_one_number(alpha):
    billing.enable_billing(alpha)
    visit_id = billing.served_visit(alpha)["visit_id"]
    owner = staff_client(alpha.owner_email)
    first = issue(owner, visit_id)
    again = issue(owner, visit_id, total=1)   # even with a stale total: the bill exists, nothing is written
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["bill"]["id"] == first.json()["bill"]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM bill")["n"] == 1
    assert one("SELECT next_serial FROM invoice_series")["next_serial"] == 2
    assert event_types(alpha).count("bill.issued") == 1


def test_a_bill_is_refused_until_the_visit_is_ready_for_one(alpha):
    owner = staff_client(alpha.owner_email)
    order = scan_and_order(Client(), alpha)
    visit_id, line_id = order["visit_id"], order["lines"][0]["id"]

    def refused(code, status=409, **kwargs):
        response = issue(owner, visit_id, **kwargs)
        assert (response.status_code, response.json()["code"]) == (status, code), response.content
        return response.json()

    refused("INVALID_VISIT_STATE")                               # still ordering
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.start_checkout(visit_id, alpha.owner_id)
    refused("BILLING_MODE_EXTERNAL")                             # this outlet bills on its own system
    billing.enable_billing(alpha)
    assert refused("VISIT_NOT_READY")["details"] == {"outstanding_units": 2}
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(line_id, alpha.owner_id, state, 2, revision, "")
    changed = refused("BILL_CHANGED", total=TOTAL - 100)         # not the total the cashier confirmed
    assert changed["details"]["preview"]["total_paise"] == TOTAL
    assert issue(owner, visit_id, buyer_gstin="29ABCDE1234F1ZX").status_code == 400   # buyer GSTIN: bad check character
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM bill")["n"] == 0
    assert one("SELECT count(*) AS n FROM invoice_series")["n"] == 0   # no number was touched
    assert issue(owner, visit_id).status_code == 201


def test_only_the_till_issues_and_everyone_at_the_outlet_reads(alpha):
    billing.enable_billing(alpha)
    visit_id = billing.served_visit(alpha)["visit_id"]
    for role, name in (("WAITER", "ravi"), ("KITCHEN", "kavya")):
        _, client = member(alpha, role, name)
        assert issue(client, visit_id).status_code == 403, role
    _, elsewhere = member(sibling_outlet(alpha), "MANAGER", "asha")
    assert issue(elsewhere, visit_id).status_code == 403
    _, manager = member(alpha, "MANAGER", "meera")
    bill_id = issue(manager, visit_id).json()["bill"]["id"]
    _, waiter = member(alpha, "WAITER", "ramesh")
    detail = waiter.get(f"/api/v1/staff/bills/{bill_id}")
    assert detail.status_code == 200 and detail.json()["visit_closed"] is False and detail.json()["tips"] == []
    assert detail.json()["bill"]["void_reason"] is None
    assert elsewhere.get(f"/api/v1/staff/bills/{bill_id}").status_code == 403
    listing = f"/api/v1/staff/outlets/{alpha.outlet_id}/bills"
    assert waiter.get(listing).status_code == 403                # the day's list is for the till
    today = manager.get(listing).json()
    assert [(row["id"], row["status"], row["total_paise"], row["paid_paise"], row["due_paise"], row["table_label"])
            for row in today["bills"]] == [(bill_id, "ISSUED", TOTAL, 0, TOTAL, "T1")]
    assert manager.get(f"{listing}?status=PAID").json()["bills"] == []
    assert manager.get(f"{listing}?date=2020-01-01").json() == {
        "outlet_id": str(alpha.outlet_id), "business_date": "2020-01-01", "bills": []}
    assert manager.get(f"{listing}?status=NOPE").status_code == 400


def test_numbers_run_on_across_tables_and_start_again_on_the_first_of_april(alpha, monkeypatch):
    billing.enable_billing(alpha)
    owner = staff_client(alpha.owner_email)
    numbers = []
    moments = (datetime(2027, 3, 31, 18, 29, tzinfo=timezone.utc),     # 23:59 on 31 March in Kolkata
               datetime(2027, 3, 31, 18, 29, 30, tzinfo=timezone.utc),
               datetime(2027, 3, 31, 18, 31, tzinfo=timezone.utc),     # 00:01 on 1 April
               datetime(2027, 3, 31, 18, 32, tzinfo=timezone.utc))
    for index, moment in enumerate(moments):
        _, qr_raw = make_table(alpha, f"N{index}")
        visit_id = billing.served_visit(alpha, qr_raw=qr_raw, key=f"numbered-{index}")["visit_id"]
        monkeypatch.setattr(service, "clock", lambda moment=moment: moment)
        numbers.append(issue(owner, visit_id).json()["bill"]["invoice_number"])
    assert numbers == ["INV/2627/000001", "INV/2627/000002", "INV/2728/000001", "INV/2728/000002"]
    assert all(len(number) <= 16 for number in numbers)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert [(row["fy_start_year"], row["next_serial"]) for row in all_rows(
        "SELECT fy_start_year, next_serial FROM invoice_series ORDER BY fy_start_year")] == [(2026, 3), (2027, 3)]
    # The business date follows the outlet's clock too: the last bill before midnight belongs to 31 March.
    assert [str(row["business_date"]) for row in all_rows("SELECT business_date FROM bill ORDER BY issued_at")] == [
        "2027-03-31", "2027-03-31", "2027-04-01", "2027-04-01"]


def test_a_bill_of_nothing_is_paid_and_the_table_closed_at_issue(alpha):
    billing.enable_billing(alpha)
    guest = Client()
    order = scan_and_order(guest, alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    post(guest, "/api/v1/service-requests", {"kind": "BILL"})
    owner = staff_client(alpha.owner_email)
    post(owner, f"/api/v1/staff/visits/{order['visit_id']}/adjustments",
         {"kind": "COMPLIMENTARY", "order_line_id": order["lines"][0]["id"], "units": 2, "reason": "On the house"})
    issued = issue(owner, order["visit_id"], total=0)
    assert issued.status_code == 201, issued.content
    body = issued.json()
    assert (body["visit_status"], body["bill"]["status"], body["bill"]["total_paise"], body["bill"]["due_paise"]) == (
        "CLOSED", "PAID", 0, 0)
    assert body["bill"]["lines"][0]["complimentary_qty"] == 2 and body["bill"]["lines"][0]["net_paise"] == 0
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [alpha.table_id])["next_visit_number"] == 2
    assert one("SELECT count(*) AS n FROM browser_access WHERE revoked_at IS NULL")["n"] == 0
    assert one("SELECT count(*) AS n FROM service_request WHERE status <> 'RESOLVED'")["n"] == 0
    assert event_types(alpha)[-4:] == ["service_request.resolved", "bill.issued", "bill.paid", "visit.closed"]
    billing.flush_constraints()


def test_buyer_details_are_optional_until_the_law_asks_for_them(alpha):
    billing.enable_billing(alpha)
    owner = staff_client(alpha.owner_email)
    visit_id = billing.served_visit(alpha)["visit_id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE order_line SET base_unit_paise = 2500000")   # 2 x 25,000.00: a taxable value of exactly 50,000.00
    total = 5250000                                              # 50,000.00 + 2 x 1,250.00
    body = owner.get(bill_url(visit_id)).json()
    assert body["buyer_details_required"] is True and body["preview"]["total_paise"] == total
    needed = issue(owner, visit_id, total=total, buyer_name="Acme Traders")
    assert (needed.status_code, needed.json()["code"]) == (422, "BUYER_DETAILS_REQUIRED")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet_billing_settings SET einvoice_applicable = true WHERE outlet_id = %s", [alpha.outlet_id])
    buyer = {"buyer_name": "Acme Traders", "buyer_address": "4 Residency Road, Bengaluru", "buyer_gstin": "27aapfu0939f1zv"}
    einvoice = issue(owner, visit_id, total=total, **buyer)
    assert (einvoice.status_code, einvoice.json()["code"]) == (409, "EINVOICE_REQUIRED")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet_billing_settings SET einvoice_applicable = false WHERE outlet_id = %s", [alpha.outlet_id])
    issued = issue(owner, visit_id, total=total, **buyer)
    assert issued.status_code == 201, issued.content
    assert issued.json()["bill"]["buyer"] == {"name": "Acme Traders", "gstin": "27AAPFU0939F1ZV",
                                              "address": "4 Residency Road, Bengaluru"}


def test_an_unregistered_seller_issues_a_plain_bill_in_its_own_series(alpha):
    billing.enable_billing(alpha, "UNREGISTERED", prices_include_tax=True, round_to_rupee=False)
    visit_id = billing.served_visit(alpha)["visit_id"]
    issued = issue(staff_client(alpha.owner_email), visit_id, total=59800)
    assert issued.status_code == 201, issued.content
    bill = issued.json()["bill"]
    assert (bill["document_type"], bill["prices_include_tax"], bill["cgst_paise"], bill["round_off_paise"],
            bill["seller"]["gstin"], bill["seller"]["pan"]) == ("BILL", False, 0, 0, None, "ABCDE1234F")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT issuer_key FROM bill")["issuer_key"] == str(alpha.outlet_id)


def test_nothing_that_changes_later_changes_an_issued_bill(alpha):
    """The snapshot: the legal profile, a category's name, the dish's name and the settings all
    change after issue, and the bill reads exactly as it did."""
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    owner = staff_client(alpha.owner_email)
    before = owner.get(f"/api/v1/staff/bills/{bill_id}").json()
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("""UPDATE outlet_legal_profile SET legal_name = 'New Owner LLP', trade_name = 'New Name',
                      address_line1 = '1 Elsewhere', fssai_number = '99999999999999', bill_footer = 'Changed',
                      version = version + 1 WHERE outlet_id = %s""", [alpha.outlet_id])
    execute("UPDATE tax_category SET name = 'Renamed' WHERE tenant_id = %s", [alpha.tenant_id])
    execute("UPDATE menu_item SET name = 'Pulao', tax_category_id = %s WHERE id = %s",
            [billing.category(alpha, "GST18"), alpha.item_id])
    execute("""UPDATE outlet_billing_settings SET prices_include_tax = true, round_to_rupee = false,
                      invoice_prefix = 'NEW', default_tax_category_id = %s WHERE outlet_id = %s""",
            [billing.category(alpha, "GST18"), alpha.outlet_id])
    execute("UPDATE outlet SET timezone = 'Asia/Dubai' WHERE id = %s", [alpha.outlet_id])
    assert owner.get(f"/api/v1/staff/bills/{bill_id}").json() == before
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert integrity.problems(service.load_bill(bill_id)) == []
    assert service.load_bill(bill_id)["timezone"] == "Asia/Kolkata"


def test_the_issue_limit_counts_writes_per_person(alpha, frozen_limit_clock):
    billing.enable_billing(alpha)
    visit_id = billing.served_visit(alpha)["visit_id"]
    owner = staff_client(alpha.owner_email)
    for _ in range(120):
        assert issue(owner, visit_id, total=1).status_code == 409   # BILL_CHANGED each time
    assert issue(owner, visit_id).status_code == 429
    assert owner.get(bill_url(visit_id)).status_code == 200      # reading is not limited by it
```

In `tests/test_route_isolation.py`:

1. Replace `from tests.factory import login, post, scan_and_order, set_ctx` with `from tests.factory import login, make_table, post, scan_and_order, set_ctx`.
2. In `_beta_ids`, add after the line `delivery = one("SELECT id FROM delivery_task")`:

```python
    # A second table whose visit has an issued bill.
    billing.enable_billing(beta)
    _, qr_raw = make_table(beta, "T2")
    _, bill_id = billing.billed_visit(beta, qr_raw=qr_raw, key="isolation-bill")
```

3. Add `"bill_id": bill_id,` to the returned dictionary and change the count to `assert checked == 70`.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_bill_issue.py tests/test_route_isolation.py -q`
Expected: the tests fail with `AttributeError: module 'api.billing.service' has no attribute 'issue'` or with 405 on `POST …/bill`; the sweep fails in `_beta_ids` for the same reason.

- [ ] **Step 3: The service**

In `api/billing/service.py`, replace the import block (from `from dataclasses import asdict, dataclass` up to the line before `DOCUMENT_TYPE = `) with:

```python
import uuid
from dataclasses import asdict, dataclass

from django.db import transaction
from psycopg.types.json import Jsonb

from api.billing import guard, integrity, numbering, tax
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.policy import MANAGERS
from api.services import audit, emit
from api.staff import locked_visit

TEMPLATE_VERSION = 1   # the version of templates/billing/ a bill issued now is printed with
```

and append:

```python
# --- issuing -----------------------------------------------------------------------------------

def clock():
    """The current transaction's time. Its own function so that a test can issue "on 1 April"."""
    return one("SELECT now() AS at")["at"]


def _insert(table, row):
    """INSERT one row given as {column: value}. Table and column names are fixed in this file."""
    execute(f"INSERT INTO {table}({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})", list(row.values()))


def _resolve_requests(visit_id, actor_id, only_bill):
    """Resolve the visit's unresolved calls (only the "bill, please" ones at issue). Returns events."""
    rows = all_rows(
        f"""UPDATE service_request SET status = 'RESOLVED', resolved_at = now(), resolved_by_id = %s
            WHERE visit_id = %s AND status <> 'RESOLVED' {"AND kind = 'BILL'" if only_bill else ""} RETURNING id""",
        [actor_id, visit_id])
    return [("service_request.resolved", {"request_id": str(row["id"])}) for row in rows]


def close_visit(target, table, visit, actor_id, action="visit.closed", after=None):
    """End a visit the way staff.complete_billing ends it: CLOSED, the table's next generation,
    every phone of this visit signed out. The caller holds the table and visit locks and appends
    the returned events."""
    execute("UPDATE dining_visit SET status = 'CLOSED', closed_at = now(), revision = revision + 1 WHERE id = %s",
            [visit["id"]])
    execute("UPDATE dining_table SET next_visit_number = next_visit_number + 1, updated_at = now() WHERE id = %s",
            [table["id"]])
    execute("""UPDATE browser_access SET revoked_at = now()
               WHERE table_id = %s AND expected_visit_number = %s AND revoked_at IS NULL""",
            [table["id"], visit["visit_number"]])
    audit(target["tenant_id"], target["outlet_id"], actor_id, action, "dining_visit", visit["id"], after=after)
    return [("visit.closed", {"visit_id": str(visit["id"])})]


def settle(target, table, visit, bill, actor_id):
    """ISSUED -> PAID, and the visit closes in the same transaction. Call when the payments reach
    the bill's total (payments.record), or at issue for a bill of zero. bill: at least id,
    invoice_number and total_paise. The caller holds the table, visit and bill locks and appends
    the returned events."""
    execute("UPDATE bill SET status = 'PAID', paid_at = now() WHERE id = %s", [bill["id"]])
    events = _resolve_requests(visit["id"], actor_id, only_bill=False)
    events.append(("bill.paid", {"bill_id": str(bill["id"]), "visit_id": str(visit["id"]),
                                 "total_paise": bill["total_paise"]}))
    return events + close_visit(target, table, visit, actor_id,
                                after={"bill_id": str(bill["id"]), "invoice_number": bill["invoice_number"]})


def issue(visit_id, actor_id, expected_total_paise, buyer=None):
    """Issue the visit's bill: compute it once more under the locks, take the next number, and write
    the bill with its lines, tax groups and adjustments. Returns (bill_id, created); a visit that
    already has an issued bill gets that bill back and nothing is written.

    expected_total_paise: the total of the preview the cashier confirmed. If the bill has changed
    since (an order line, an adjustment, a setting), the answer is 409 BILL_CHANGED with the new preview.
    buyer: optional {"name", "gstin", "address"}."""
    buyer = buyer or {}
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        current = guard.bill_in_force(visit_id)
        if current and current["status"] == "ISSUED":
            return current["id"], False
        if visit["status"] != "CHECKOUT":
            raise DomainError("INVALID_VISIT_STATE", "Start checkout before issuing the bill.", 409)
        # FOR SHARE: the owner's mode switch takes this row FOR UPDATE, so neither overtakes the other.
        settings = one("SELECT * FROM outlet_billing_settings WHERE outlet_id = %s FOR SHARE", [target["outlet_id"]])
        if settings["billing_mode"] != "DINEBRIDGE":
            raise DomainError("BILLING_MODE_EXTERNAL", "This outlet bills on its own system. Complete the external "
                              "bill instead.", 409)
        # No unit moves between the computation and the insert.
        all_rows("""SELECT ol.id FROM order_line ol JOIN orders o ON o.id = ol.order_id
                    WHERE o.visit_id = %s ORDER BY ol.id FOR UPDATE OF ol""", [visit_id])
        draft = draft_of(visit, settings)
        if draft.seller is None:
            raise DomainError("LEGAL_PROFILE_MISSING", "Complete the outlet's legal profile first.", 409)
        if draft.outstanding:
            raise DomainError("VISIT_NOT_READY", "Serve or cancel every unit before issuing the bill.", 409,
                              {"outstanding_units": draft.outstanding})
        if not draft.lines:
            raise DomainError("NO_BILLABLE_UNITS", "Nothing on this table can be billed. A manager can close it "
                              "without a bill.", 409)
        if draft.figures is None:
            raise DomainError("TAX_SETTINGS_MISSING", "Choose the outlet's default tax category in Settings.", 409)
        figures, seller = draft.figures, draft.seller
        if figures.total_paise != expected_total_paise:
            raise DomainError("BILL_CHANGED", "The bill has changed. Check the new total.", 409,
                              {"preview": figures_json(draft)})
        if settings["einvoice_applicable"] and buyer.get("gstin"):
            raise DomainError("EINVOICE_REQUIRED", "An invoice to a GST-registered buyer must come from your "
                              "e-invoicing system. Issue the bill without the buyer's GSTIN.", 409)
        if figures.taxable_paise >= BUYER_DETAILS_FROM_PAISE and not (buyer.get("name") and buyer.get("address")):
            raise DomainError("BUYER_DETAILS_REQUIRED", "A bill of ₹50,000 or more needs the buyer's name and address.", 422)

        events = _resolve_requests(visit_id, actor_id, only_bill=True)
        outlet = one("""SELECT o.timezone, dt.label FROM outlet o JOIN dining_table dt ON dt.outlet_id = o.id
                        WHERE dt.id = %s""", [table["id"]])
        issued_at = clock()
        fy = numbering.fy_start_year(issued_at, outlet["timezone"])
        issuer_key = seller["gstin"] or str(target["outlet_id"])
        series_id, serial, number = numbering.allocate(target["tenant_id"], target["outlet_id"], "BILL", fy,
                                                       issuer_key, settings["invoice_prefix"])
        earlier = one("""SELECT count(*) AS n, (SELECT id FROM bill WHERE visit_id = %s
                                                 ORDER BY sequence_in_visit DESC LIMIT 1) AS last
                         FROM bill WHERE visit_id = %s""", [visit_id, visit_id])
        cashier = one("SELECT full_name FROM staff_user WHERE id = %s", [actor_id])
        scope = {"tenant_id": target["tenant_id"], "outlet_id": target["outlet_id"]}
        bill_id = uuid.uuid4()
        snapshot = {
            **{key: seller[key] for key in SNAPSHOT_KEYS}, "logo_key": seller["logo_key"],
            "profile_version": seller["version"], "timezone": outlet["timezone"],
            # The first word of the cashier's name, for the footer of the document.
            "cashier_name": ((cashier["full_name"] if cashier else "").split() or [""])[0][:40]}
        bill = {
            "id": bill_id, **scope, "visit_id": visit_id, "sequence_in_visit": earlier["n"] + 1,
            "replaces_bill_id": earlier["last"], "table_label": outlet["label"],
            "document_type": DOCUMENT_TYPE[seller["registration_type"]], "series_id": series_id, "serial_no": serial,
            "invoice_number": number, "fy_start_year": fy, "issuer_key": issuer_key, "issued_at": issued_at,
            "issued_by_id": actor_id,
            "business_date": one("SELECT outlet_business_date(%s, %s) AS day", [target["outlet_id"], issued_at])["day"],
            "seller_registration_type": seller["registration_type"], "seller_legal_name": seller["legal_name"],
            "seller_trade_name": seller["trade_name"], "seller_gstin": seller["gstin"],
            "seller_fssai_number": seller["fssai_number"], "seller_state_code": seller["state_code"],
            "uses_utgst": seller["uses_utgst"], "seller_snapshot": Jsonb(snapshot),
            "buyer_name": buyer.get("name") or None, "buyer_gstin": buyer.get("gstin") or None,
            "buyer_address": buyer.get("address") or None,
            "prices_include_tax": figures.prices_include_tax, "round_to_rupee": figures.round_to_rupee,
            "calc_version": figures.calc_version, "template_version": TEMPLATE_VERSION,
            **{name: getattr(figures, name) for name in integrity.MONEY}}
        rows = {row["id"]: row for row in draft.lines}
        line_ids = {line.key: uuid.uuid4() for line in figures.lines}
        lines = [{
            "id": line_ids[line.key], **scope, "bill_id": bill_id, "line_no": line.line_no, "order_line_id": line.key,
            "item_name": rows[line.key]["item_name"], "variant_name": rows[line.key]["variant_name"],
            "modifiers_text": rows[line.key]["modifiers_text"], "tax_category_id": rows[line.key]["tax_category_id"],
            "hsn_sac": line.hsn_sac, "tax_rate_bp": line.tax_rate_bp, "unit_price_paise": line.unit_price_paise,
            "quantity": line.quantity, "complimentary_qty": line.complimentary_qty, "gross_paise": line.gross_paise,
            "line_discount_paise": line.line_discount_paise,
            "bill_discount_share_paise": line.bill_discount_share_paise, "net_paise": line.net_paise}
            for line in figures.lines]
        groups = [{"bill_id": bill_id, **scope, **asdict(group)} for group in figures.groups]
        granted = {row["id"]: row for row in draft.adjustments}
        adjustments = [{
            "id": uuid.uuid4(), **scope, "bill_id": bill_id, "kind": entry.adjustment.kind,
            "bill_line_id": line_ids.get(entry.adjustment.line_key), "method": entry.adjustment.method,
            "value_bp": entry.adjustment.value_bp, "value_paise": entry.adjustment.value_paise,
            "units": entry.adjustment.units, "amount_paise": entry.amount_paise,
            "reason": granted[entry.adjustment.ref]["reason"],
            "granted_by_id": granted[entry.adjustment.ref]["created_by_id"],
            "granted_at": granted[entry.adjustment.ref]["created_at"], "visit_adjustment_id": entry.adjustment.ref}
            for entry in figures.adjustments]
        bill["content_hash"] = integrity.content_hash(bill, lines, groups, adjustments)
        _insert("bill", bill)
        for table_name, written in (("bill_line", lines), ("bill_tax_group", groups), ("bill_adjustment", adjustments)):
            for row in written:
                _insert(table_name, row)
        # Read it back: what was stored must hash and recompute to what was meant, or nothing is issued.
        wrong = integrity.problems(load_bill(bill_id))
        if wrong:
            raise RuntimeError(f"bill {bill_id} failed its own integrity check: {'; '.join(wrong)}")
        audit(target["tenant_id"], target["outlet_id"], actor_id, "bill.issued", "bill", bill_id,
              after={"invoice_number": number, "total_paise": figures.total_paise,
                     "sequence_in_visit": bill["sequence_in_visit"]})
        events.append(("bill.issued", {"bill_id": str(bill_id), "visit_id": str(visit_id), "invoice_number": number,
                                       "total_paise": figures.total_paise,
                                       "sequence_in_visit": bill["sequence_in_visit"]}))
        if figures.total_paise == 0:
            # Nothing to collect (everything complimentary or discounted away): paid, and the table is free.
            events += settle(target, table, visit, bill, actor_id)
        # The same check the deferred triggers run at commit, here so that a failure names its bill.
        execute("SELECT bill_assert_consistent(%s)", [bill_id])
        emit(target["tenant_id"], target["outlet_id"], events, visit_id)
    return bill_id, True


def outlet_bills(outlet_id, business_date=None, status=None):
    """The bills of one business day (today's when no date is given), newest number first."""
    day = business_date or one("SELECT outlet_business_date(%s, now()) AS day", [outlet_id])["day"]
    bills = all_rows(
        """SELECT b.id, b.visit_id, b.invoice_number, b.status, b.table_label, b.total_paise, b.issued_at,
                  coalesce((SELECT sum(p.amount_paise) FROM payment p WHERE p.bill_id = b.id), 0)::bigint AS paid_paise,
                  (SELECT c.credit_note_number FROM credit_note c WHERE c.bill_id = b.id) AS credit_note_number
           FROM bill b
           WHERE b.outlet_id = %s AND b.business_date = %s AND (%s::text IS NULL OR b.status = %s)
           ORDER BY b.issued_at DESC, b.serial_no DESC""", [outlet_id, day, status, status])
    for bill in bills:
        bill["due_paise"] = bill["total_paise"] - bill["paid_paise"] if bill["status"] == "ISSUED" else 0
    return {"outlet_id": outlet_id, "business_date": day, "bills": bills}
```

- [ ] **Step 4: Inputs and routes**

Append to `api/billing/serializers.py`:

```python
class IssueInput(serializers.Serializer):
    expected_total_paise = serializers.IntegerField(min_value=0)
    buyer_name = serializers.CharField(max_length=200, allow_blank=True, required=False, default="")
    buyer_gstin = serializers.CharField(max_length=15, allow_blank=True, required=False, default="")
    buyer_address = serializers.CharField(max_length=500, allow_blank=True, required=False, default="")

    def validate_buyer_gstin(self, value):
        from api.billing import gstin
        value = value.strip().upper()
        if value and not gstin.valid_buyer(value):
            raise serializers.ValidationError("This GSTIN is not well formed. Check it for a typing mistake.")
        return value


class BillListInput(serializers.Serializer):
    date = serializers.DateField(required=False, allow_null=True, default=None)
    status = serializers.ChoiceField(choices=["ISSUED", "PAID", "VOID"], required=False, allow_null=True, default=None)
```

In `api/billing/views.py`, add `BillListInput` and `IssueInput` to the import from `api.billing.serializers`, replace the `visit_bill` view of Task 7 with the first view below, and append the other two:

```python
@staff_route(["GET", "POST"], entity="visit", limit=limits.BILL_WRITE)
def visit_bill(request, principal, target, visit_id):
    """GET: the estimate while the visit is open, the bill once one is issued; every staff role.
    POST: issue the bill; owner, manager, cashier."""
    status = 200
    if request.method == "POST":
        AccessPolicy.require_role(target, TILL)
        serializer = IssueInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        _, created = service.issue(visit_id, principal.id, data["expected_total_paise"], {
            "name": data["buyer_name"].strip(), "gstin": data["buyer_gstin"], "address": data["buyer_address"].strip()})
        status = 201 if created else 200
    return Response(service.visit_bill(visit_id), status=status)


@staff_route(["GET"], entity="outlet", roles=TILL)
def outlet_bills(request, principal, target, outlet_id):
    serializer = BillListInput(data=request.query_params)
    serializer.is_valid(raise_exception=True)
    return Response(service.outlet_bills(outlet_id, serializer.validated_data["date"], serializer.validated_data["status"]))


@staff_route(["GET"], entity="bill")
def bill_detail(request, principal, target, bill_id):
    return Response(service.bill_detail(bill_id))
```

In `dinebridge/urls.py`, append to `urlpatterns`:

```python
    path("api/v1/staff/outlets/<uuid:outlet_id>/bills", billing_views.outlet_bills),
    path("api/v1/staff/bills/<uuid:bill_id>", billing_views.bill_detail),
```

(`…/visits/{visit_id}/bill` is already there: the same path now also answers `POST`, which is the third new route and method combination.)

- [ ] **Step 5: Run**

Run: `uv run pytest tests/test_bill_issue.py tests/test_route_isolation.py -q`
Expected: every test passes (`tests/test_bill_issue.py`: 10 passed; the sweep checks 70).

Run: `uv run pytest -q`
Expected: every test passes.

Checked while writing this plan: the Python compiles and passes `pyflakes`; every SQL string parses; the financial-year function was run for 23:59 on 31 March and 00:01 on 1 April in Asia/Kolkata; the ₹50,000 case was computed (2 × 25,000.00 at 5%: 52,500.00). **Unverified:** nothing here has run. The step most likely to fail first is 7 of the list above: the hash computed from the rows about to be written must equal the hash of the rows read back. If `issue` raises `RuntimeError: bill … failed its own integrity check: content hash does not match the stored rows`, a column is written with a default instead of an explicit value, or a value changes its spelling on the way through the database: compare `integrity._canonical` of the two row sets and make them equal; do not remove the check.

- [ ] **Step 6: Commit**

```bash
git add api/billing/service.py api/billing/serializers.py api/billing/views.py dinebridge/urls.py \
        tests/billing.py tests/test_bill_issue.py tests/test_route_isolation.py
git commit -m "feat(billing): issue a bill with a consecutive number, frozen seller and settings, and a content hash"
```

---

### Task 9: Payments, tips and closing the table

A cashier records what the guest handed over: cash, a card-machine slip, a UPI payment seen on the guest's phone. Nobody types a total any more: the total is the bill's, and the visit closes in the transaction whose payment brings the bill to exactly that total. `payment` is insert-only: a mistake is a negative row that points at the one it cancels.

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| Split tenders in one request; the paying request sets `PAID`, closes the visit, advances the table's generation and signs every phone out, exactly once; a retry with the same `Idempotency-Key` writes nothing | `test_a_split_payment_settles_the_bill_and_closes_the_table_once` |
| Part payment leaves the bill `ISSUED` with `due_paise`; more than what is due is refused whole (409 `OVERPAYMENT`) | `test_a_part_payment_leaves_the_bill_open_and_an_overpayment_is_refused` |
| An `Idempotency-Key` is required; 1 to 10 tenders, each positive; `OTHER` names its method; only the till; a key that paid one bill cannot pay another | `test_what_a_payment_request_must_carry` |
| A tip is never part of the bill; by default it is shared by the people who served, in proportion to units, the odd paisa to whoever served first; or it goes to one named member of the outlet | `test_a_tip_is_shared_by_the_people_who_served_and_never_touches_the_bill` |
| Tips follow `tip_enabled` and are accepted until the end of the bill's business day; a refused tip takes its payment with it | `test_tips_follow_the_outlets_setting_and_the_business_day` |
| A manager reverses a wrong tender on an open bill with a reason; the due amount goes back up; the tip that came with it is reversed too; a payment is reversed once | `test_a_wrong_tender_on_an_open_bill_is_reversed_by_a_manager` |
| On a paid bill a reversal is accepted only together with its replacement for the same amount; the tip moves to the replacement | `test_on_a_paid_bill_a_tender_is_corrected_only_together_with_its_replacement` |
| Another tenant's bill or payment: 403 | the route sweep, with `payment_id` (count 73) |
| C9 after every one of these: what was paid matches the bill's state | each test ends with `billing.flush_constraints()`; the services call `bill_assert_consistent` themselves |

**Cash change is not stored.** The screen takes "cash received" to show the change; only the amount applied to the bill is sent. Money above the total is change or a tip, and a tip is its own row in its own table.

Settled while writing this plan (the spec is updated): a tip that arrived with a tender follows that tender. Reversing the tender on an open bill reverses the tip (a negative `tip` row with negative shares); on a paid bill the tip is recorded again with the replacement tender, for the same people. Voiding a bill (Task 10) reverses any tip still standing on it.

**The seam for phase 5.** `PaymentService.record(bill_id, tenders, tip, actor_id, idempotency_key)` is the only code that inserts a payment that pays a bill, and with `issue` (a bill of zero) the only caller of `service.settle`. A verified gateway webhook will call the same function; what phase 5 adds is in the spec, section 6, and changes no row written here.

**Files:**
- Create: `api/billing/payments.py`, `tests/test_payments.py`
- Modify: `api/billing/serializers.py`, `api/billing/views.py`, `dinebridge/urls.py`, `tests/billing.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: Helpers and failing tests**

Append to `tests/billing.py`:

```python
def pay(r, bill_id, amount=None, method="CASH", key=None):
    """Record one tender as the owner: the whole amount due unless amount is given."""
    import uuid

    from api.billing import service
    from api.billing.payments import PaymentService
    set_ctx(r.tenant_id, r.owner_id)
    due = one("SELECT total_paise FROM bill WHERE id = %s", [bill_id])["total_paise"] - service.paid_paise(bill_id)
    PaymentService.record(bill_id, [{"method": method, "amount_paise": amount or due, "reference": ""}], None,
                          r.owner_id, key or f"pay-{uuid.uuid4().hex}")
```

`tests/test_payments.py`:

```python
"""Payments recorded by staff, tips, and the table closing exactly when the bill is paid."""
from django.test import Client

from api import staff
from api.db import all_rows, execute, one
from tests import billing
from tests.factory import event_types, make_table, member, post, scan, scan_and_order, set_ctx, staff_client

TOTAL = billing.BASE["total_paise"]   # 628.00


def pay(client, bill_id, tenders, key="pay-key-0001", **extra):
    return post(client, f"/api/v1/staff/bills/{bill_id}/payments", {"tenders": tenders, **extra},
                HTTP_IDEMPOTENCY_KEY=key)


def reverse(client, payment_id, key="reverse-key-0001", **body):
    return post(client, f"/api/v1/staff/payments/{payment_id}/reverse", body, HTTP_IDEMPOTENCY_KEY=key)


def tender(method, amount, reference=""):
    return {"method": method, "amount_paise": amount, "reference": reference}


def ready(r, **settings):
    """An outlet that bills from DineBridge with one issued bill of 628.00. Returns (order, bill_id)."""
    billing.enable_billing(r, **settings)
    return billing.billed_visit(r)


def test_a_split_payment_settles_the_bill_and_closes_the_table_once(alpha):
    order, bill_id = ready(alpha)
    watcher = Client()
    scan(watcher, alpha)   # a second phone at the table, signed out with the first when the visit closes
    _, cashier = member(alpha, "CASHIER", "kiran")
    paid = pay(cashier, bill_id, [tender("UPI_OFFLINE", 30000, "UPI 4417"), tender("CASH", 32800)])
    assert paid.status_code == 201, paid.content
    body = paid.json()
    assert (body["bill"]["status"], body["bill"]["paid_paise"], body["bill"]["due_paise"], body["visit_closed"]) == (
        "PAID", TOTAL, 0, True)
    assert [(entry["method"], entry["amount_paise"], entry["reference"]) for entry in body["bill"]["payments"]] == [
        ("UPI_OFFLINE", 30000, "UPI 4417"), ("CASH", 32800, "")]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [order["visit_id"]])["status"] == "CLOSED"
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [alpha.table_id])["next_visit_number"] == 2
    assert one("SELECT count(*) AS n FROM browser_access WHERE revoked_at IS NULL")["n"] == 0
    assert one("SELECT count(*) AS n FROM closure_record")["n"] == 0   # nobody typed a total: the total is the bill's
    assert event_types(alpha)[-3:] == ["payment.recorded", "bill.paid", "visit.closed"]
    payload = one("SELECT payload FROM domain_event WHERE event_type = 'payment.recorded'")["payload"]
    assert (payload["paid_paise"], payload["due_paise"], len(payload["payment_ids"])) == (TOTAL, 0, 2)
    assert {row["action"] for row in all_rows("SELECT action FROM audit_event")} >= {"payment.recorded", "visit.closed"}
    billing.flush_constraints()
    # A retry of the same request writes nothing and closes nothing a second time.
    again = pay(cashier, bill_id, [tender("UPI_OFFLINE", 30000, "UPI 4417"), tender("CASH", 32800)])
    assert again.status_code == 200 and again.json()["bill"]["paid_paise"] == TOTAL
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM payment")["n"] == 2
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [alpha.table_id])["next_visit_number"] == 2
    assert pay(cashier, bill_id, [tender("CASH", 100)], key="pay-key-0002").json()["code"] == "BILL_NOT_ISSUED"
    assert watcher.get("/api/v1/table").status_code == 401


def test_a_part_payment_leaves_the_bill_open_and_an_overpayment_is_refused(alpha):
    order, bill_id = ready(alpha)
    owner = staff_client(alpha.owner_email)
    part = pay(owner, bill_id, [tender("CARD_OFFLINE", 20000, "slip 0042")])
    assert part.status_code == 201
    assert (part.json()["bill"]["status"], part.json()["bill"]["due_paise"], part.json()["visit_closed"]) == (
        "ISSUED", TOTAL - 20000, False)
    over = pay(owner, bill_id, [tender("CASH", 40000), tender("UPI_OFFLINE", 2801)], key="pay-key-0002")
    assert (over.status_code, over.json()["code"], over.json()["details"]) == (409, "OVERPAYMENT", {"due_paise": 42800})
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM payment")["n"] == 1   # none of the refused request's tenders was kept
    rest = pay(owner, bill_id, [tender("CASH", 42800)], key="pay-key-0003")
    assert rest.status_code == 201 and rest.json()["bill"]["status"] == "PAID"


def test_what_a_payment_request_must_carry(alpha):
    order, bill_id = ready(alpha)
    owner = staff_client(alpha.owner_email)
    url = f"/api/v1/staff/bills/{bill_id}/payments"
    assert post(owner, url, {"tenders": [tender("CASH", 100)]}).json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    for tenders in ([], [tender("CASH", 0)], [tender("CASH", -5)], [tender("OTHER", 100)], [tender("CHEQUE", 100)],
                    [tender("CASH", 1)] * 11):
        assert pay(owner, bill_id, tenders).status_code == 400, tenders
    assert pay(owner, bill_id, [tender("OTHER", 100, "Sodexo voucher")]).status_code == 201
    for role, name in (("WAITER", "ravi"), ("KITCHEN", "kavya")):
        assert pay(member(alpha, role, name)[1], bill_id, [tender("CASH", 100)], key=f"{name}-key-1").status_code == 403
    # The same key cannot pay another bill.
    _, qr_raw = make_table(alpha, "T2")
    _, other_bill = billing.billed_visit(alpha, qr_raw=qr_raw, key="second-table")
    clash = pay(owner, other_bill, [tender("CASH", 100)])
    assert (clash.status_code, clash.json()["code"]) == (409, "IDEMPOTENCY_CONFLICT")


def two_servers(r):
    """A visit whose two units were served by two people, in checkout with its bill issued.
    Returns (bill_id, first server's id, second server's id)."""
    billing.enable_billing(r)
    order = scan_and_order(Client(), r)
    line_id = order["lines"][0]["id"]
    waiter_id, _ = member(r, "WAITER", "ravi")
    set_ctx(r.tenant_id, r.owner_id)
    staff.progress_line(line_id, r.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(line_id, r.owner_id, "READY", 2, 2, "")
    staff.progress_line(line_id, waiter_id, "SERVED", 1, 3, "")
    staff.progress_line(line_id, r.owner_id, "SERVED", 1, 4, "")
    staff.start_checkout(order["visit_id"], r.owner_id)
    return billing.issue(r, order["visit_id"]), waiter_id, r.owner_id


def shares(bill_id):
    return [(row["staff_user_id"], row["amount_paise"], row["basis"]) for row in all_rows(
        """SELECT s.staff_user_id, s.amount_paise, s.basis FROM tip_share s JOIN tip t ON t.id = s.tip_id
           WHERE t.bill_id = %s ORDER BY t.recorded_at, t.id, s.amount_paise DESC""", [bill_id])]


def test_a_tip_is_shared_by_the_people_who_served_and_never_touches_the_bill(alpha):
    bill_id, waiter_id, owner_id = two_servers(alpha)
    owner = staff_client(alpha.owner_email)
    paid = pay(owner, bill_id, [tender("CASH", TOTAL)], tip={"amount_paise": 5001})
    assert paid.status_code == 201, paid.content
    body = paid.json()
    assert (body["bill"]["total_paise"], body["bill"]["paid_paise"]) == (TOTAL, TOTAL)   # the tip is not in either
    assert [(tip["amount_paise"], tip["method"], tip["reversed"]) for tip in body["tips"]] == [(5001, "CASH", False)]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    # One unit each: the odd paisa goes to whoever served first.
    assert shares(bill_id) == [(waiter_id, 2501, "SERVED_UNITS"), (owner_id, 2500, "SERVED_UNITS")]
    assert one("SELECT payment_id IS NOT NULL AS with_tender FROM tip")["with_tender"] is True
    assert "tip.recorded" in event_types(alpha)
    billing.flush_constraints()
    # Afterwards, the same day, for one named person.
    later = post(owner, f"/api/v1/staff/bills/{bill_id}/tips",
                 {"amount_paise": 2000, "method": "UPI_OFFLINE", "staff_user_id": str(waiter_id)},
                 HTTP_IDEMPOTENCY_KEY="tip-key-0001")
    assert later.status_code == 201 and len(later.json()["tips"]) == 2
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert len(shares(bill_id)) == 3 and (waiter_id, 2000, "MANUAL") in shares(bill_id)
    stranger = post(owner, f"/api/v1/staff/bills/{bill_id}/tips",
                    {"amount_paise": 2000, "method": "CASH", "staff_user_id": "6f1f4c0e-0000-4000-8000-000000000000"},
                    HTTP_IDEMPOTENCY_KEY="tip-key-0002")
    assert (stranger.status_code, stranger.json()["code"]) == (422, "INVALID_STAFF")
    assert one("SELECT count(*) AS n FROM closure_record")["n"] == 0


def test_tips_follow_the_outlets_setting_and_the_business_day(alpha):
    order, bill_id = ready(alpha)
    owner = staff_client(alpha.owner_email)
    tip_url = f"/api/v1/staff/bills/{bill_id}/tips"
    body = {"amount_paise": 1000, "method": "CASH"}
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet_billing_settings SET tip_enabled = false WHERE outlet_id = %s", [alpha.outlet_id])
    off = post(owner, tip_url, body, HTTP_IDEMPOTENCY_KEY="tip-key-0001")
    assert (off.status_code, off.json()["code"]) == (409, "TIPS_DISABLED")
    with_payment = pay(owner, bill_id, [tender("CASH", 100)], tip={"amount_paise": 1000})
    assert with_payment.json()["code"] == "TIPS_DISABLED"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM payment")["n"] == 0   # the tender of the refused request was not kept
    # The business day has moved on (the day now starts a second before midnight, so "today" is yesterday).
    execute("UPDATE outlet_billing_settings SET tip_enabled = true, day_start = '23:59:59' WHERE outlet_id = %s",
            [alpha.outlet_id])
    closed = post(owner, tip_url, body, HTTP_IDEMPOTENCY_KEY="tip-key-0002")
    assert (closed.status_code, closed.json()["code"]) == (409, "TIP_WINDOW_CLOSED")
    assert post(member(alpha, "WAITER", "ravi")[1], tip_url, body, HTTP_IDEMPOTENCY_KEY="tip-key-0003").status_code == 403


def test_a_wrong_tender_on_an_open_bill_is_reversed_by_a_manager(alpha):
    order, bill_id = ready(alpha)
    _, cashier = member(alpha, "CASHIER", "kiran")
    _, manager = member(alpha, "MANAGER", "meera")
    paid = pay(cashier, bill_id, [tender("CARD_OFFLINE", 20000, "slip 0042")], tip={"amount_paise": 1000})
    payment_id = paid.json()["bill"]["payments"][0]["id"]
    assert reverse(cashier, payment_id, reason="Wrong amount").status_code == 403
    assert reverse(manager, payment_id).json()["code"] == "REASON_REQUIRED"
    done = reverse(manager, payment_id, reason="Wrong amount keyed in")
    assert done.status_code == 201, done.content
    bill = done.json()["bill"]
    assert (bill["status"], bill["paid_paise"], bill["due_paise"]) == ("ISSUED", 0, TOTAL)
    # Inside one test every row has the same timestamp, so compare without relying on the order.
    assert sorted(((entry["amount_paise"], entry["reversed"], entry["reverses_payment_id"]) for entry in bill["payments"]),
                  reverse=True) == [(20000, True, None), (-20000, False, payment_id)]
    assert sorted(((tip["amount_paise"], tip["reversed"]) for tip in done.json()["tips"]), reverse=True) == [
        (1000, True), (-1000, False)]
    reversal_id = next(entry["id"] for entry in bill["payments"] if entry["amount_paise"] < 0)
    assert reverse(manager, payment_id, reason="Again", key="reverse-key-0002").json()["code"] == "ALREADY_REVERSED"
    assert reverse(manager, reversal_id, reason="Undo the undo", key="reverse-key-0003").json()["code"] == "ALREADY_REVERSED"
    assert reverse(manager, payment_id, reason="Wrong amount keyed in").status_code == 200   # the retry
    set_ctx(alpha.tenant_id, alpha.owner_id)
    audit = one("SELECT reason, before_state FROM audit_event WHERE action = 'payment.reversed'")
    assert audit == {"reason": "Wrong amount keyed in", "before_state": {"method": "CARD_OFFLINE", "amount_paise": 20000}}
    assert one("SELECT payload FROM domain_event WHERE event_type = 'payment.reversed'")["payload"]["due_paise"] == TOTAL
    billing.flush_constraints()


def test_on_a_paid_bill_a_tender_is_corrected_only_together_with_its_replacement(alpha):
    order, bill_id = ready(alpha)
    owner = staff_client(alpha.owner_email)
    paid = pay(owner, bill_id, [tender("CASH", TOTAL)], tip={"amount_paise": 3000})
    payment_id = paid.json()["bill"]["payments"][0]["id"]
    alone = reverse(owner, payment_id, reason="It was a card")
    assert (alone.status_code, alone.json()["code"]) == (409, "REPLACEMENT_REQUIRED")
    fixed = reverse(owner, payment_id, reason="It was a card", replacement={"method": "CARD_OFFLINE", "reference": "slip 77"})
    assert fixed.status_code == 201, fixed.content
    bill = fixed.json()["bill"]
    assert (bill["status"], bill["paid_paise"], fixed.json()["visit_closed"]) == ("PAID", TOTAL, True)
    assert sorted((entry["method"], entry["amount_paise"]) for entry in bill["payments"]) == [
        ("CARD_OFFLINE", TOTAL), ("CASH", -TOTAL), ("CASH", TOTAL)]
    # The tip moved with the tender: cancelled on the cash, recorded again on the card, same people.
    assert sorted((tip["method"], tip["amount_paise"]) for tip in fixed.json()["tips"]) == [
        ("CARD_OFFLINE", 3000), ("CASH", -3000), ("CASH", 3000)]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT coalesce(sum(amount_paise), 0)::bigint AS net FROM tip_share")["net"] == 3000
    billing.flush_constraints()
```

In `tests/test_route_isolation.py`, in `_beta_ids`, add after the `billing.billed_visit(...)` line:

```python
    billing.pay(beta, bill_id, 10000)   # a part payment: the bill stays open
    payment = one("SELECT id FROM payment")
```

add `"payment_id": payment["id"],` to the returned dictionary and change the count to `assert checked == 73`.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_payments.py tests/test_route_isolation.py -q`
Expected: the tests fail with 404 on `/payments`, `/reverse` and `/tips`; the sweep fails with `ModuleNotFoundError: No module named 'api.billing.payments'`.

- [ ] **Step 3: The payment service**

`api/billing/payments.py`:

```python
"""Money received for a bill, recorded by staff: cash, a card machine, a UPI app.

PaymentService.record is the only code that inserts a payment that pays a bill, and the only place
a bill becomes PAID after issue; phase 5 calls the same function from a verified gateway webhook.
Nothing here updates or deletes: a mistake is a negative row pointing at the row it cancels, a
refund is a negative row under a credit note. Tips are kept apart from the bill, in their own tables.
"""
from django.db import transaction

from api.billing import numbering, service
from api.billing.tax import allocate
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.services import _check_key, audit, emit
from api.staff import locked_visit


def _locked_bill(bill_id):
    """The lock order of every billing transaction: table, visit, then the bill row.
    Returns (target, table, visit, bill)."""
    found = one("SELECT visit_id FROM bill WHERE id = %s", [bill_id])
    if not found:
        raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
    target, table, visit = locked_visit(found["visit_id"])
    return target, table, visit, one("SELECT * FROM bill WHERE id = %s FOR UPDATE", [bill_id])


def _seen_before(bill, idempotency_key):
    """Whether this key already wrote for this bill: the request is a retry and writes nothing.
    A key that wrote for another bill is refused."""
    row = one("""SELECT bill_id FROM payment WHERE outlet_id = %s AND idempotency_key = %s
                 UNION ALL SELECT bill_id FROM tip WHERE outlet_id = %s AND idempotency_key = %s LIMIT 1""",
              [bill["outlet_id"], idempotency_key, bill["outlet_id"], idempotency_key])
    if row and row["bill_id"] != bill["id"]:
        raise DomainError("IDEMPOTENCY_CONFLICT", "That key belongs to a different request.", 409)
    return row is not None


def _business_date(outlet_id):
    return one("SELECT outlet_business_date(%s, now()) AS day", [outlet_id])["day"]


def _insert_payment(bill, actor_id, key, tender_no, method, amount_paise, reference="", **causes):
    row = {"tenant_id": bill["tenant_id"], "outlet_id": bill["outlet_id"], "bill_id": bill["id"], "method": method,
           "amount_paise": amount_paise, "reference": reference or "", "received_by_id": actor_id,
           "business_date": _business_date(bill["outlet_id"]), "idempotency_key": key, "tender_no": tender_no,
           **causes}
    return one(f"INSERT INTO payment({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))}) RETURNING id",
               list(row.values()))["id"]


def _money_event(event_type, bill, **ids):
    paid = service.paid_paise(bill["id"])
    return (event_type, {"bill_id": str(bill["id"]), "visit_id": str(bill["visit_id"]), **ids, "paid_paise": paid,
                         "due_paise": bill["total_paise"] - paid if bill["status"] == "ISSUED" else 0})


# --- tips --------------------------------------------------------------------------------------

def _tip_shares(bill, staff_user_id, amount_paise):
    """Who gets a tip: [(staff_user_id, paise, basis)]. One named person, or the people who served
    the visit in proportion to the units they served (largest remainder, first server first)."""
    if staff_user_id:
        member = one("""SELECT 1 AS found FROM staff_membership WHERE user_id = %s AND tenant_id = %s AND active
                        AND (outlet_id IS NULL OR outlet_id = %s) LIMIT 1""",
                     [staff_user_id, bill["tenant_id"], bill["outlet_id"]])
        if not member:
            raise DomainError("INVALID_STAFF", "Choose a member of this outlet's team.", 422)
        return [(staff_user_id, amount_paise, "MANUAL")]
    servers = service.served_by(bill["visit_id"])
    if not servers:
        raise DomainError("TIP_NEEDS_PERSON", "Nobody is recorded as having served this table. Name the person "
                          "the tip is for.", 409)
    shares = allocate(amount_paise, [server["units"] for server in servers])
    return [(server["user_id"], share, "SERVED_UNITS") for server, share in zip(servers, shares) if share]


def _insert_tip(bill, actor_id, key, amount_paise, method, shares, payment_id=None, reverses_tip_id=None):
    row = {"tenant_id": bill["tenant_id"], "outlet_id": bill["outlet_id"], "bill_id": bill["id"],
           "amount_paise": amount_paise, "method": method, "payment_id": payment_id,
           "reverses_tip_id": reverses_tip_id, "recorded_by_id": actor_id,
           "business_date": _business_date(bill["outlet_id"]), "idempotency_key": key}
    tip_id = one(f"INSERT INTO tip({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))}) RETURNING id",
                 list(row.values()))["id"]
    for staff_user_id, share, basis in shares:
        execute("""INSERT INTO tip_share(tip_id, staff_user_id, tenant_id, outlet_id, amount_paise, basis)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                [tip_id, staff_user_id, bill["tenant_id"], bill["outlet_id"], share, basis])
    return tip_id


def _record_tip(bill, actor_id, key, amount_paise, method, staff_user_id=None, payment_id=None):
    """Insert a tip with its shares. Returns the events."""
    if not one("SELECT tip_enabled FROM outlet_billing_settings WHERE outlet_id = %s", [bill["outlet_id"]])["tip_enabled"]:
        raise DomainError("TIPS_DISABLED", "This outlet does not record tips.", 409)
    shares = _tip_shares(bill, staff_user_id, amount_paise)
    tip_id = _insert_tip(bill, actor_id, key, amount_paise, method, shares, payment_id=payment_id)
    audit(bill["tenant_id"], bill["outlet_id"], actor_id, "tip.recorded", "tip", tip_id,
          after={"bill_id": str(bill["id"]), "amount_paise": amount_paise, "method": method,
                 "basis": shares[0][2], "people": len(shares)})
    return [("tip.recorded", {"bill_id": str(bill["id"]), "tip_id": str(tip_id), "amount_paise": amount_paise})]


def _reverse_tip(bill, actor_id, key, tip_id):
    """A negative copy of a tip and of each of its shares. Returns (events, the original tip and shares)."""
    tip = one("SELECT * FROM tip WHERE id = %s", [tip_id])
    shares = all_rows("SELECT staff_user_id, amount_paise, basis FROM tip_share WHERE tip_id = %s", [tip_id])
    reversal_id = _insert_tip(bill, actor_id, key, -tip["amount_paise"], tip["method"],
                              [(share["staff_user_id"], -share["amount_paise"], share["basis"]) for share in shares],
                              reverses_tip_id=tip_id)
    audit(bill["tenant_id"], bill["outlet_id"], actor_id, "tip.recorded", "tip", reversal_id,
          after={"bill_id": str(bill["id"]), "amount_paise": -tip["amount_paise"], "reverses_tip_id": str(tip_id)})
    events = [("tip.recorded", {"bill_id": str(bill["id"]), "tip_id": str(reversal_id),
                                "amount_paise": -tip["amount_paise"]})]
    return events, tip, shares


def _live_tips(bill_id, payment_id=None):
    """Tips of a bill that have not been reversed; only those that arrived with one payment if given."""
    return all_rows("""SELECT t.id FROM tip t WHERE t.bill_id = %s AND t.amount_paise > 0
                         AND (%s::uuid IS NULL OR t.payment_id = %s)
                         AND NOT EXISTS (SELECT 1 FROM tip r WHERE r.reverses_tip_id = t.id)
                       ORDER BY t.recorded_at, t.id""", [bill_id, payment_id, payment_id])


def reverse_tips(bill, actor_id, key_prefix):
    """Reverse every tip still standing on a bill that is being voided. Returns the events."""
    events = []
    for number, tip in enumerate(_live_tips(bill["id"]), start=1):
        events += _reverse_tip(bill, actor_id, f"{key_prefix}-{number}", tip["id"])[0]
    return events


# --- the service ---------------------------------------------------------------------------------

class PaymentService:
    """Every function takes the request's Idempotency-Key and returns (bill_id, created): created is
    False when the key was seen before, in which case nothing was written."""

    @staticmethod
    def record(bill_id, tenders, tip, actor_id, idempotency_key):
        """Record what the guest handed over: one tender or several (a split), each
        {"method", "amount_paise", "reference"}, and optionally a tip {"amount_paise", "tender_no",
        "staff_user_id"} that arrived with one of them. The sum may never exceed what is due; only
        the amount applied to the bill is stored (change is not). When the payments reach the total,
        the bill is PAID and the visit closes in this same transaction."""
        _check_key(idempotency_key)
        with transaction.atomic():
            target, table, visit, bill = _locked_bill(bill_id)
            if _seen_before(bill, idempotency_key):
                return bill_id, False
            if bill["status"] != "ISSUED":
                raise DomainError("BILL_NOT_ISSUED", "This bill is not open for payment.", 409)
            due = bill["total_paise"] - service.paid_paise(bill_id)
            offered = sum(tender["amount_paise"] for tender in tenders)
            if offered > due:
                raise DomainError("OVERPAYMENT", "That is more than what is due on this bill.", 409, {"due_paise": due})
            payment_ids = [_insert_payment(bill, actor_id, idempotency_key, number, tender["method"],
                                           tender["amount_paise"], tender.get("reference", ""))
                           for number, tender in enumerate(tenders, start=1)]
            audit(target["tenant_id"], target["outlet_id"], actor_id, "payment.recorded", "bill", bill_id,
                  after={"tenders": [{"method": tender["method"], "amount_paise": tender["amount_paise"]}
                                     for tender in tenders]})
            events = [_money_event("payment.recorded", bill, payment_ids=[str(entry) for entry in payment_ids])]
            if tip:
                carrier = tip.get("tender_no") or 1
                if carrier > len(tenders):
                    raise DomainError("INVALID_TIP", "The tip names a tender that is not in this payment.", 422)
                events += _record_tip(bill, actor_id, idempotency_key, tip["amount_paise"],
                                      tenders[carrier - 1]["method"], tip.get("staff_user_id"), payment_ids[carrier - 1])
            if offered == due:
                events += service.settle(target, table, visit, bill, actor_id)
            execute("SELECT bill_assert_consistent(%s)", [bill_id])
            emit(target["tenant_id"], target["outlet_id"], events, bill["visit_id"])
        return bill_id, True

    @staticmethod
    def reverse(payment_id, actor_id, reason, replacement, idempotency_key):
        """Cancel a wrong tender with a negative row. On an ISSUED bill the amount becomes due again.
        On a PAID bill a reversal is accepted only together with its replacement {"method",
        "reference"} for the same amount, so that what was received never leaves the total.
        A tip that arrived with the tender is reversed with it and, on a PAID bill, recorded again
        with the replacement for the same people."""
        _check_key(idempotency_key)
        reason = (reason or "").strip()
        found = one("SELECT bill_id FROM payment WHERE id = %s", [payment_id])
        if not found:
            raise DomainError("PAYMENT_NOT_FOUND", "Payment not found.", 404)
        with transaction.atomic():
            target, table, visit, bill = _locked_bill(found["bill_id"])
            if _seen_before(bill, idempotency_key):
                return bill["id"], False
            payment = one("SELECT * FROM payment WHERE id = %s", [payment_id])
            if payment["amount_paise"] < 0 or one("SELECT id FROM payment WHERE reverses_payment_id = %s", [payment_id]):
                raise DomainError("ALREADY_REVERSED", "This payment has already been reversed, or is itself a "
                                  "reversal or refund.", 409)
            if not reason:
                raise DomainError("REASON_REQUIRED", "Say why this payment is being reversed.", 422)
            if bill["status"] == "VOID":
                raise DomainError("BILL_NOT_ISSUED", "This bill is void.", 409)
            paid = bill["status"] == "PAID"
            if paid and one("SELECT id FROM credit_note WHERE bill_id = %s", [bill["id"]]):
                raise DomainError("BILL_CREDITED", "This bill has a credit note: its payments were refunded.", 409)
            if paid and not replacement:
                raise DomainError("REPLACEMENT_REQUIRED", "This bill is paid. Record how the amount was really "
                                  "paid in the same step.", 409)
            reversal_id = _insert_payment(bill, actor_id, idempotency_key, 1, payment["method"], -payment["amount_paise"],
                                          payment["reference"], reverses_payment_id=payment_id, reason=reason)
            replacement_id = None
            if paid:
                replacement_id = _insert_payment(bill, actor_id, idempotency_key, 2, replacement["method"],
                                                 payment["amount_paise"], replacement.get("reference", ""))
            events = [_money_event("payment.reversed", bill, payment_id=str(payment_id))]
            for number, standing in enumerate(_live_tips(bill["id"], payment_id), start=1):
                tip_events, tip, shares = _reverse_tip(bill, actor_id, f"{idempotency_key}#r{number}", standing["id"])
                events += tip_events
                if paid:
                    again = _insert_tip(bill, actor_id, f"{idempotency_key}#t{number}", tip["amount_paise"],
                                        replacement["method"],
                                        [(share["staff_user_id"], share["amount_paise"], share["basis"]) for share in shares],
                                        payment_id=replacement_id)
                    events.append(("tip.recorded", {"bill_id": str(bill["id"]), "tip_id": str(again),
                                                    "amount_paise": tip["amount_paise"]}))
            audit(target["tenant_id"], target["outlet_id"], actor_id, "payment.reversed", "payment", payment_id,
                  reason=reason, before={"method": payment["method"], "amount_paise": payment["amount_paise"]},
                  after={"reversal_id": str(reversal_id),
                         "replacement": {"id": str(replacement_id), "method": replacement["method"]} if paid else None})
            execute("SELECT bill_assert_consistent(%s)", [bill["id"]])
            emit(target["tenant_id"], target["outlet_id"], events, bill["visit_id"])
        return bill["id"], True

    @staticmethod
    def tip(bill_id, amount_paise, method, staff_user_id, actor_id, idempotency_key):
        """A tip by itself, against an ISSUED or PAID bill, until the end of the bill's business day."""
        _check_key(idempotency_key)
        with transaction.atomic():
            target, table, visit, bill = _locked_bill(bill_id)
            if _seen_before(bill, idempotency_key):
                return bill_id, False
            if bill["status"] == "VOID":
                raise DomainError("BILL_NOT_ISSUED", "This bill is void.", 409)
            if _business_date(bill["outlet_id"]) != bill["business_date"]:
                raise DomainError("TIP_WINDOW_CLOSED", "A tip can be added only on the bill's business day.", 409)
            events = _record_tip(bill, actor_id, idempotency_key, amount_paise, method, staff_user_id)
            emit(target["tenant_id"], target["outlet_id"], events, bill["visit_id"])
        return bill_id, True

    @staticmethod
    def credit_note(bill_id, actor_id, reason, refunds, idempotency_key):
        """Reverse a PAID bill in full: a credit note in its own number series and, in the same
        transaction, the refund tenders as negative payments that add up to the bill's total.
        The bill stays PAID and the visit stays closed."""
        _check_key(idempotency_key)
        reason = (reason or "").strip()
        with transaction.atomic():
            target, table, visit, bill = _locked_bill(bill_id)
            if _seen_before(bill, idempotency_key):
                return bill_id, False
            if one("SELECT id FROM credit_note WHERE bill_id = %s", [bill_id]):
                raise DomainError("ALREADY_CREDITED", "This bill already has a credit note.", 409)
            if bill["status"] != "PAID":
                raise DomainError("BILL_NOT_PAID", "Only a paid bill gets a credit note. Void an unpaid one instead.", 409)
            if not reason:
                raise DomainError("REASON_REQUIRED", "Say why this bill is being credited.", 422)
            if sum(refund["amount_paise"] for refund in refunds) != bill["total_paise"]:
                raise DomainError("REFUND_MISMATCH", "The refunds must add up to the bill's total.", 422,
                                  {"total_paise": bill["total_paise"]})
            outlet = one("""SELECT o.timezone, s.credit_note_prefix FROM outlet o
                            JOIN outlet_billing_settings s ON s.outlet_id = o.id WHERE o.id = %s""", [bill["outlet_id"]])
            issued_at = service.clock()
            fy = numbering.fy_start_year(issued_at, outlet["timezone"])
            series_id, serial, number = numbering.allocate(bill["tenant_id"], bill["outlet_id"], "CREDIT_NOTE", fy,
                                                           bill["issuer_key"], outlet["credit_note_prefix"])
            note_id = one(
                """INSERT INTO credit_note(tenant_id, outlet_id, bill_id, series_id, serial_no, credit_note_number,
                                           fy_start_year, issuer_key, issued_at, business_date, issued_by_id, reason,
                                           taxable_paise, cgst_paise, sgst_paise, utgst_paise, round_off_paise, total_paise)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, outlet_business_date(%s, %s), %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING id""",
                [bill["tenant_id"], bill["outlet_id"], bill_id, series_id, serial, number, fy, bill["issuer_key"],
                 issued_at, bill["outlet_id"], issued_at, actor_id, reason, bill["taxable_paise"], bill["cgst_paise"],
                 bill["sgst_paise"], bill["utgst_paise"], bill["round_off_paise"], bill["total_paise"]])["id"]
            for tender_no, refund in enumerate(refunds, start=1):
                _insert_payment(bill, actor_id, idempotency_key, tender_no, refund["method"], -refund["amount_paise"],
                                refund.get("reference", ""), credit_note_id=note_id, reason=reason)
            execute("SELECT bill_assert_consistent(%s)", [bill_id])
            audit(target["tenant_id"], target["outlet_id"], actor_id, "credit_note.issued", "credit_note", note_id,
                  reason=reason, after={"bill_id": str(bill_id), "credit_note_number": number,
                                        "total_paise": bill["total_paise"]})
            emit(target["tenant_id"], target["outlet_id"],
                 [("credit_note.issued", {"bill_id": str(bill_id), "credit_note_id": str(note_id),
                                          "credit_note_number": number, "total_paise": bill["total_paise"]})],
                 bill["visit_id"])
        return bill_id, True
```

`credit_note` and `reverse_tips` are complete here and get their routes and tests in Task 10.

- [ ] **Step 4: Inputs and routes**

Append to `api/billing/serializers.py`:

```python
class TenderInput(serializers.Serializer):
    method = serializers.ChoiceField(choices=METHODS)
    amount_paise = serializers.IntegerField(min_value=1, max_value=10**10)
    reference = serializers.CharField(max_length=100, allow_blank=True, required=False, default="")

    def validate(self, attrs):
        if attrs["method"] == "OTHER" and not attrs["reference"].strip():
            raise serializers.ValidationError({"reference": "Name the payment method."})
        return attrs


class TipWithPaymentInput(serializers.Serializer):
    amount_paise = serializers.IntegerField(min_value=1, max_value=10**10)
    tender_no = serializers.IntegerField(min_value=1, max_value=10, required=False, default=1)
    staff_user_id = serializers.UUIDField(required=False, allow_null=True, default=None)


class PaymentInput(serializers.Serializer):
    tenders = TenderInput(many=True)
    tip = TipWithPaymentInput(required=False, allow_null=True, default=None)

    def validate_tenders(self, value):
        if not 1 <= len(value) <= 10:
            raise serializers.ValidationError("A payment has 1 to 10 tenders.")
        return value


class ReplacementInput(serializers.Serializer):
    method = serializers.ChoiceField(choices=METHODS)
    reference = serializers.CharField(max_length=100, allow_blank=True, required=False, default="")

    def validate(self, attrs):
        if attrs["method"] == "OTHER" and not attrs["reference"].strip():
            raise serializers.ValidationError({"reference": "Name the payment method."})
        return attrs


class ReverseInput(serializers.Serializer):
    reason = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")
    replacement = ReplacementInput(required=False, allow_null=True, default=None)


class TipInput(serializers.Serializer):
    amount_paise = serializers.IntegerField(min_value=1, max_value=10**10)
    method = serializers.ChoiceField(choices=METHODS)
    staff_user_id = serializers.UUIDField(required=False, allow_null=True, default=None)
```

In `api/billing/views.py`, replace the import block (everything above `OWNERS = `) with:

```python
"""Staff, guest and public routes of billing."""
from rest_framework.response import Response

from api.billing import config, service
from api.billing.payments import PaymentService
from api.billing.serializers import (AdjustmentInput, BillingSettingsInput, BillListInput, IssueInput,
                                     LegalProfileInput, PaymentInput, ReverseInput, TaxCategoryInput,
                                     TaxCategoryUpdateInput, TipInput)
from api.security import limits
from api.security.policy import MANAGERS, AccessPolicy, staff_route
```

and append:

```python
def _key(request):
    return request.headers.get("Idempotency-Key", "")


def _answer(bill_id, created):
    return Response(service.bill_detail(bill_id), status=201 if created else 200)


@staff_route(["POST"], entity="bill", roles=TILL, limit=limits.BILL_WRITE)
def bill_payments(request, principal, target, bill_id):
    serializer = PaymentInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    return _answer(*PaymentService.record(bill_id, data["tenders"], data["tip"], principal.id, _key(request)))


@staff_route(["POST"], entity="payment", roles=MANAGERS, limit=limits.BILL_WRITE)
def payment_reverse(request, principal, target, payment_id):
    serializer = ReverseInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    return _answer(*PaymentService.reverse(payment_id, principal.id, data["reason"], data["replacement"], _key(request)))


@staff_route(["POST"], entity="bill", roles=TILL, limit=limits.BILL_WRITE)
def bill_tips(request, principal, target, bill_id):
    serializer = TipInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    return _answer(*PaymentService.tip(bill_id, data["amount_paise"], data["method"], data["staff_user_id"],
                                       principal.id, _key(request)))
```

In `dinebridge/urls.py`, append to `urlpatterns`:

```python
    path("api/v1/staff/bills/<uuid:bill_id>/payments", billing_views.bill_payments),
    path("api/v1/staff/payments/<uuid:payment_id>/reverse", billing_views.payment_reverse),
    path("api/v1/staff/bills/<uuid:bill_id>/tips", billing_views.bill_tips),
```

- [ ] **Step 5: Run**

Run: `uv run pytest tests/test_payments.py tests/test_route_isolation.py -q`
Expected: every test passes (`tests/test_payments.py`: 7 passed; the sweep checks 73).

Run: `uv run pytest -q`
Expected: every test passes.

Checked while writing this plan: the Python compiles and passes `pyflakes`; every SQL string parses; the membership lookup of a named tip was run through `EXPLAIN`; `allocate(5001, [1, 1])` is `[2501, 2500]`. **Unverified:** nothing here has run. Two things to know when reading a first failure: inside one test every row has the same timestamp, so the tests never rely on the order of two payments or two tips made in the same test; and `test_tips_follow_the_outlets_setting_and_the_business_day` moves the outlet's day start to 23:59:59 to put "today" on yesterday's business date, so it fails if it happens to run during the last second before local midnight.

- [ ] **Step 6: Commit**

```bash
git add api/billing/payments.py api/billing/serializers.py api/billing/views.py dinebridge/urls.py \
        tests/billing.py tests/test_payments.py tests/test_route_isolation.py
git commit -m "feat(billing): record cash, card and UPI payments with split tenders; tips by who served; the table closes when the bill is paid"
```

---

### Task 10: Void and reissue, credit notes, empty visits, and the phase 3 paths under a bill

An issued bill is never edited. Before payment the correction is a void and a new bill with the next number; after payment it is a full credit note in its own series. And while a bill is in force (`ISSUED` or `PAID`), nothing else may change what it was computed from: this task puts that guard into the phase 3 code paths by name.

**Every path that changes order lines or the visit, with a bill in force.**

| Path | Code | Answer | Why |
|---|---|---|---|
| Undo of the last move (`POST /staff/lines/{id}/undo`) | `staff.undo_line` → `lines.apply_move` | 409 `BILL_ISSUED` | new: the guard in `apply_move` |
| Any other move of a unit: progress, cancel, the kitchen's ticket button, "Served" on a delivery | `lines.apply_move` | 409 `BILL_ISSUED` | new, the same guard; nothing is outstanding after issue, so only a bug or a later feature could get here |
| Return to ordering (`POST …/cancel-checkout`) | `staff.cancel_checkout` | 409 `BILL_ISSUED` | new: `guard.require_no_bill` |
| External bill (`POST …/complete-billing`) | `staff.complete_billing` | 409 `BILLING_MODE_DINEBRIDGE` | new: the mode check. Unchanged in `EXTERNAL` mode |
| Close without a bill (`POST …/close-empty`) | `service.close_empty` | 409 `BILL_ISSUED` | new route |
| A guest's order, a staff order | `services.place_order`, `place_staff_order` | 409 `VISIT_IN_CHECKOUT` | already so: an issued bill keeps the visit in checkout |
| Move the party, reject or release the table | `visits.move_visit`, `visits.void_visit` | 409 `INVALID_VISIT_STATE` | already so, for the same reason |
| Anything else, by any role | triggers `order_line_billed`, `dining_visit_billing` (Task 5) | the statement fails | the backstop |

`test_while_a_bill_is_in_force_nothing_changes_the_order_or_the_visit` exercises every row of this table and then shows that voiding the bill frees all of them again.

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| Void: owner or manager, a reason, zero net payments; idempotent; the visit stays in checkout with its adjustments; the reissue has the next number and points at the void bill | `test_a_manager_voids_an_unpaid_bill_and_the_reissue_takes_the_next_number` |
| The external flow works exactly as before for an outlet that has not switched | `test_the_external_bill_flow_is_untouched_for_an_outlet_that_has_not_switched`, and the phase 1 to 3 suites, unchanged |
| `close-empty`: owner or manager; only with no billable unit; no bill and no `closure_record` is written; audited as `visit.closed_empty` | `test_a_table_with_nothing_to_bill_is_closed_without_a_bill` |
| Credit note: owner or manager; only on a `PAID` bill; a reason; refunds that add up to the total; its own series; the bill stays `PAID`, the visit closed; one per bill | `test_a_paid_bill_is_corrected_by_a_full_credit_note_with_its_refunds` |
| Another tenant's bill or visit: 403 on the three new routes | the route sweep (count 76) |

**Files:**
- Create: `tests/test_bill_corrections.py`
- Modify: `api/lines.py`, `api/staff.py`, `api/billing/service.py`, `api/billing/serializers.py`, `api/billing/views.py`, `dinebridge/urls.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_bill_corrections.py`:

```python
"""Corrections are new rows: void and reissue before payment, a credit note after. And while a
bill is in force, nothing else may change the order it was computed from."""
import pytest
from django.db import transaction
from django.test import Client

from api import lines, staff, visits
from api.db import all_rows, one
from api.errors import DomainError
from tests import billing
from tests.factory import event_types, make_table, member, order_body, post, scan_and_order, set_ctx, staff_client

TOTAL = billing.BASE["total_paise"]
BILL = {"external_bill_ref": "POS-118", "external_total_paise": 62800, "payment_method_label": "Cash"}


def void(client, bill_id, reason="Wrong table"):
    return post(client, f"/api/v1/staff/bills/{bill_id}/void", {"reason": reason})


def credit(client, bill_id, refunds, reason="Guest was charged twice", key="credit-key-0001"):
    return post(client, f"/api/v1/staff/bills/{bill_id}/credit-note", {"reason": reason, "refunds": refunds},
                HTTP_IDEMPOTENCY_KEY=key)


def refused(response, code, status=409):
    assert (response.status_code, response.json()["code"]) == (status, code), response.content


def test_a_manager_voids_an_unpaid_bill_and_the_reissue_takes_the_next_number(alpha):
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000)
    order, bill_id = billing.billed_visit(alpha)
    visit_id = order["visit_id"]
    _, cashier = member(alpha, "CASHIER", "kiran")
    manager_id, manager = member(alpha, "MANAGER", "meera")
    refused(void(cashier, bill_id), "FORBIDDEN", 403)
    refused(void(manager, bill_id, reason="  "), "REASON_REQUIRED", 422)
    billing.pay(alpha, bill_id, 10000)
    refused(void(manager, bill_id), "PAYMENTS_RECORDED")             # reverse the money first
    payment_id = one("SELECT id FROM payment")["id"]
    assert post(manager, f"/api/v1/staff/payments/{payment_id}/reverse", {"reason": "Voiding the bill"},
                HTTP_IDEMPOTENCY_KEY="reverse-for-void").status_code == 201
    done = void(manager, bill_id, reason="Guest did not agree to the service charge")
    assert done.status_code == 200, done.content
    assert (done.json()["bill"]["status"], done.json()["bill"]["void_reason"]) == (
        "VOID", "Guest did not agree to the service charge")
    assert void(manager, bill_id).status_code == 200                 # voiding twice changes nothing
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"] == "CHECKOUT"
    audit = one("SELECT actor_id, reason, after_state FROM audit_event WHERE action = 'bill.voided'")
    assert (audit["actor_id"], audit["reason"]) == (manager_id, "Guest did not agree to the service charge")
    assert event_types(alpha).count("bill.voided") == 1

    # The estimate is back, with the visit's adjustments free again; the reissue points at the void bill.
    assert post(cashier, f"/api/v1/staff/visits/{visit_id}/adjustments", {"kind": "SERVICE_CHARGE"}).status_code == 201
    view = cashier.get(f"/api/v1/staff/visits/{visit_id}/bill").json()
    assert view["bill"] is None and view["preview"]["service_charge_paise"] == 5980
    assert [(row["id"], row["void_reason"]) for row in view["previous_bills"]] == [
        (str(bill_id), "Guest did not agree to the service charge")]
    reissued = post(cashier, f"/api/v1/staff/visits/{visit_id}/bill", {"expected_total_paise": view["preview"]["total_paise"]})
    assert reissued.status_code == 201, reissued.content
    bill = reissued.json()["bill"]
    first = one("SELECT invoice_number, serial_no FROM bill WHERE id = %s", [bill_id])
    assert (bill["sequence_in_visit"], bill["replaces_invoice_number"]) == (2, first["invoice_number"])
    assert bill["invoice_number"].endswith("/000002") and first["invoice_number"].endswith("/000001")
    billing.flush_constraints()


def test_while_a_bill_is_in_force_nothing_changes_the_order_or_the_visit(alpha):
    billing.enable_billing(alpha)
    guest = Client()
    order = scan_and_order(guest, alpha)
    visit_id, line_id = order["visit_id"], order["lines"][0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(line_id, alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(visit_id, alpha.owner_id)
    bill_id = billing.issue(alpha, visit_id)
    owner = staff_client(alpha.owner_email)
    free_table, _ = make_table(alpha, "T2")

    # Phase 3's undo of the last "Served", within its two minutes: refused, by name.
    undo = post(owner, f"/api/v1/staff/lines/{line_id}/undo", {"expected_revision": 4})
    refused(undo, "BILL_ISSUED")
    assert undo.json()["details"] == {"bill_id": str(bill_id)}
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/cancel-checkout", {}), "BILL_ISSUED")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/complete-billing", BILL), "BILLING_MODE_DINEBRIDGE")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/close-empty", {}), "BILL_ISSUED")
    # These were already refused for any visit in checkout; they stay refused.
    refused(post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="late-order"), "VISIT_IN_CHECKOUT")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/void", {"reason": "Left"}), "INVALID_VISIT_STATE")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/move", {"to_table_id": str(free_table)}), "INVALID_VISIT_STATE")
    refused(post(owner, f"/api/v1/staff/tables/{alpha.table_id}/orders", order_body(alpha),
                 HTTP_IDEMPOTENCY_KEY="late-staff-order"), "VISIT_IN_CHECKOUT")
    # The primitive itself refuses, whoever calls it.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    line = one("SELECT * FROM order_line WHERE id = %s", [line_id])
    with pytest.raises(DomainError) as caught, transaction.atomic():
        lines.apply_move(line, alpha.owner_id, "SERVED", "READY", 1, "Undo", reverses_id=None)
    assert caught.value.code == "BILL_ISSUED"
    with pytest.raises(DomainError) as caught:
        visits.void_visit(visit_id, alpha.owner_id, "Left")
    assert caught.value.code == "INVALID_VISIT_STATE"
    assert one("SELECT served_qty, revision FROM order_line WHERE id = %s", [line_id]) == {"served_qty": 2, "revision": 4}
    assert one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"] == "CHECKOUT"

    # Void the bill and the table can go back to ordering, be corrected, and be billed again.
    assert void(owner, bill_id).status_code == 200
    assert post(owner, f"/api/v1/staff/lines/{line_id}/undo", {"expected_revision": 4}).status_code == 200
    assert post(owner, f"/api/v1/staff/visits/{visit_id}/cancel-checkout", {}).status_code == 200
    assert post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="one-more").status_code == 201


def test_the_external_bill_flow_is_untouched_for_an_outlet_that_has_not_switched(alpha):
    order = billing.served_visit(alpha)   # no legal profile: EXTERNAL
    owner = staff_client(alpha.owner_email)
    closed = post(owner, f"/api/v1/staff/visits/{order['visit_id']}/complete-billing", BILL)
    assert closed.status_code == 201, closed.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [order["visit_id"]])["status"] == "CLOSED"
    assert one("SELECT external_bill_ref FROM closure_record")["external_bill_ref"] == "POS-118"
    assert one("SELECT count(*) AS n FROM bill")["n"] == 0
    billing.flush_constraints()   # a closure_record closes a visit with billable units


def test_a_table_with_nothing_to_bill_is_closed_without_a_bill(alpha):
    billing.enable_billing(alpha)
    order = scan_and_order(Client(), alpha)
    visit_id = order["visit_id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.start_checkout(visit_id, alpha.owner_id)
    _, cashier = member(alpha, "CASHIER", "kiran")
    _, manager = member(alpha, "MANAGER", "meera")
    url = f"/api/v1/staff/visits/{visit_id}/close-empty"
    refused(post(cashier, url, {}), "FORBIDDEN", 403)
    refused(post(manager, url, {}), "VISIT_HAS_ORDERS")              # two units are still to be made
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "CANCELLED", 2, 1, "Guests left", "QUEUED")
    view = manager.get(f"/api/v1/staff/visits/{visit_id}/bill").json()
    assert view["preview"] is None and view["blockers"] == ["NO_BILLABLE_UNITS"]
    refused(post(manager, f"/api/v1/staff/visits/{visit_id}/bill", {"expected_total_paise": 0}), "NO_BILLABLE_UNITS")
    done = post(manager, url, {})
    assert (done.status_code, done.json()) == (200, {"visit_id": visit_id, "status": "CLOSED"})
    assert post(manager, url, {}).status_code == 200                 # closing twice changes nothing
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [alpha.table_id])["next_visit_number"] == 2
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'visit.closed_empty'")["n"] == 1
    assert one("SELECT count(*) AS n FROM bill")["n"] + one("SELECT count(*) AS n FROM closure_record")["n"] == 0
    assert event_types(alpha)[-1] == "visit.closed"
    billing.flush_constraints()


def test_a_paid_bill_is_corrected_by_a_full_credit_note_with_its_refunds(alpha):
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    _, cashier = member(alpha, "CASHIER", "kiran")
    manager_id, manager = member(alpha, "MANAGER", "meera")
    refund = [{"method": "CASH", "amount_paise": TOTAL}]
    refused(credit(manager, bill_id, refund), "BILL_NOT_PAID")       # an unpaid bill is voided instead
    billing.pay(alpha, bill_id)
    refused(void(manager, bill_id), "BILL_NOT_ISSUED")               # and a paid one is never voided
    refused(credit(cashier, bill_id, refund), "FORBIDDEN", 403)
    refused(credit(manager, bill_id, refund, reason=""), "REASON_REQUIRED", 422)
    refused(credit(manager, bill_id, [{"method": "CASH", "amount_paise": TOTAL - 1}]), "REFUND_MISMATCH", 422)
    assert post(manager, f"/api/v1/staff/bills/{bill_id}/credit-note", {"reason": "x", "refunds": refund}).json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    done = credit(manager, bill_id, [{"method": "CASH", "amount_paise": 30000},
                                     {"method": "UPI_OFFLINE", "amount_paise": TOTAL - 30000, "reference": "UPI 9911"}])
    assert done.status_code == 201, done.content
    bill = done.json()["bill"]
    note = bill["credit_note"]
    assert (bill["status"], bill["paid_paise"], bill["due_paise"], done.json()["visit_closed"]) == ("PAID", 0, 0, True)
    assert note["credit_note_number"].startswith("CRN/") and note["credit_note_number"].endswith("/000001")
    assert (note["total_paise"], note["reason"]) == (TOTAL, "Guest was charged twice")
    assert sorted(entry["amount_paise"] for entry in bill["payments"]) == [-(TOTAL - 30000), -30000, TOTAL]
    assert credit(manager, bill_id, refund).status_code == 200       # the retry writes nothing
    refused(credit(manager, bill_id, refund, key="credit-key-0002"), "ALREADY_CREDITED")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    stored = one("SELECT issued_by_id, issuer_key, taxable_paise, cgst_paise, total_paise FROM credit_note")
    assert stored == {"issued_by_id": manager_id, "issuer_key": billing.GSTIN, "taxable_paise": 59800,
                      "cgst_paise": 1495, "total_paise": TOTAL}
    assert [(row["doc_kind"], row["prefix"], row["next_serial"]) for row in all_rows(
        "SELECT doc_kind, prefix, next_serial FROM invoice_series ORDER BY doc_kind")] == [
        ("BILL", "INV", 2), ("CREDIT_NOTE", "CRN", 2)]
    assert one("SELECT count(*) AS n FROM payment WHERE credit_note_id IS NOT NULL AND amount_paise < 0")["n"] == 2
    assert event_types(alpha)[-1] == "credit_note.issued"
    assert one("SELECT reason FROM audit_event WHERE action = 'credit_note.issued'")["reason"] == "Guest was charged twice"
    assert billing.violations(bill_id) == set()
    billing.flush_constraints()
```

In `tests/test_route_isolation.py`, change the count to `assert checked == 76`.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_bill_corrections.py tests/test_route_isolation.py -q`
Expected: the five tests fail with 404 on `/void`, `/credit-note` and `/close-empty`, and the undo is refused by the database trigger with a 500 instead of a 409; the sweep fails with `assert 73 == 76`.

- [ ] **Step 3: The guard in the phase 3 code paths**

In `api/lines.py`, add the import `from api.billing import guard` above `from api.db import execute, one`, and make these the first lines of `apply_move`, directly below its docstring:

```python
    # No unit moves while the line's visit has a bill in force: the bill was computed from these
    # buckets. Every caller ends up here (progress, cancel, undo, the ticket button, "Served" on a
    # delivery, rejecting a table), so this is the one place the rule lives.
    guard.require_order_unbilled(line["order_id"])
```

In `api/staff.py`:

1. Add the import `from api.billing import guard` below `from api import dispatch, eta, lines`.
2. In `cancel_checkout`, add directly after the `INVALID_VISIT_STATE` check:

```python
        # An issued bill holds the visit in checkout. A manager voids it first.
        guard.require_no_bill(visit_id)
```

3. In `complete_billing`, add directly after `target, table, visit = locked_visit(visit_id)`:

```python
        mode = one("SELECT billing_mode FROM outlet_billing_settings WHERE outlet_id = %s", [target["outlet_id"]])
        if mode["billing_mode"] != "EXTERNAL":
            raise DomainError("BILLING_MODE_DINEBRIDGE", "This outlet bills from DineBridge. Issue the bill and "
                              "record its payment instead.", 409)
```

and replace the two lines

```python
            closure = one("SELECT * FROM closure_record WHERE visit_id = %s", [visit_id])
            return closure, False
```

with

```python
            closure = one("SELECT * FROM closure_record WHERE visit_id = %s", [visit_id])
            if not closure:  # closed by a paid bill, before the outlet went back to its own system
                raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)
            return closure, False
```

`api/billing/guard.py` imports only `api.db` and `api.errors`, so neither import creates a cycle (`api/billing/service.py` imports `api.staff`, never the other way round).

- [ ] **Step 4: Void and close-empty**

Append to `api/billing/service.py`:

```python
# --- void, and a visit with nothing to bill ----------------------------------------------------

def void_bill(bill_id, actor_id, reason):
    """ISSUED -> VOID, before any money is kept. The number stays used; the visit stays in checkout
    with its adjustments, ready for a corrected bill or for more orders. Voiding twice changes nothing."""
    reason = (reason or "").strip()
    found = one("SELECT visit_id FROM bill WHERE id = %s", [bill_id])
    if not found:
        raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
    with transaction.atomic():
        target, table, visit = locked_visit(found["visit_id"])
        bill = one("SELECT * FROM bill WHERE id = %s FOR UPDATE", [bill_id])
        if bill["status"] == "VOID":
            return
        if bill["status"] != "ISSUED":
            raise DomainError("BILL_NOT_ISSUED", "A paid bill cannot be voided. Issue a credit note instead.", 409)
        if not reason:
            raise DomainError("REASON_REQUIRED", "Say why this bill is being voided.", 422)
        if paid_paise(bill_id) != 0:
            raise DomainError("PAYMENTS_RECORDED", "Reverse the payments on this bill before voiding it.", 409)
        from api.billing import payments  # payments imports this module
        events = payments.reverse_tips(bill, actor_id, f"void-{bill_id}")
        execute("UPDATE bill SET status = 'VOID', voided_at = now(), voided_by_id = %s, void_reason = %s WHERE id = %s",
                [actor_id, reason, bill_id])
        execute("SELECT bill_assert_consistent(%s)", [bill_id])
        audit(target["tenant_id"], target["outlet_id"], actor_id, "bill.voided", "bill", bill_id, reason=reason,
              before={"status": "ISSUED"}, after={"status": "VOID", "invoice_number": bill["invoice_number"]})
        events.append(("bill.voided", {"bill_id": str(bill_id), "visit_id": str(bill["visit_id"]),
                                       "invoice_number": bill["invoice_number"]}))
        emit(target["tenant_id"], target["outlet_id"], events, bill["visit_id"])


def close_empty(visit_id, actor_id):
    """Close a visit in checkout that has nothing to bill (every unit cancelled, or no order at
    all), without a bill. Works in either billing mode."""
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        if visit["status"] == "CLOSED":
            return
        if visit["status"] != "CHECKOUT":
            raise DomainError("INVALID_VISIT_STATE", "Start checkout before closing the table.", 409)
        guard.require_no_bill(visit_id)
        left = one("""SELECT coalesce(sum(ol.quantity - ol.cancelled_qty), 0)::integer AS billable
                      FROM order_line ol JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = %s""", [visit_id])
        if left["billable"]:
            raise DomainError("VISIT_HAS_ORDERS", "This table has dishes to bill. Issue its bill instead.", 409)
        events = _resolve_requests(visit_id, actor_id, only_bill=False)
        events += close_visit(target, table, visit, actor_id, action="visit.closed_empty")
        emit(target["tenant_id"], target["outlet_id"], events, visit_id)
```

- [ ] **Step 5: Inputs and routes**

Append to `api/billing/serializers.py`:

```python
class ReasonInput(serializers.Serializer):
    reason = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")


class CreditNoteInput(serializers.Serializer):
    reason = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")
    refunds = TenderInput(many=True, required=False, default=list)

    def validate_refunds(self, value):
        if len(value) > 10:
            raise serializers.ValidationError("A credit note has at most 10 refund tenders.")
        return value
```

In `api/billing/views.py`, add `CreditNoteInput` and `ReasonInput` to the import from `api.billing.serializers`, and append:

```python
@staff_route(["POST"], entity="bill", roles=MANAGERS, limit=limits.BILL_WRITE)
def bill_void(request, principal, target, bill_id):
    serializer = ReasonInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    service.void_bill(bill_id, principal.id, serializer.validated_data["reason"])
    return Response(service.bill_detail(bill_id))


@staff_route(["POST"], entity="bill", roles=MANAGERS, limit=limits.BILL_WRITE)
def bill_credit_note(request, principal, target, bill_id):
    serializer = CreditNoteInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    return _answer(*PaymentService.credit_note(bill_id, principal.id, data["reason"], data["refunds"], _key(request)))


@staff_route(["POST"], entity="visit", roles=MANAGERS, limit=limits.BILL_WRITE)
def visit_close_empty(request, principal, target, visit_id):
    service.close_empty(visit_id, principal.id)
    return Response({"visit_id": visit_id, "status": "CLOSED"})
```

In `dinebridge/urls.py`, append to `urlpatterns`:

```python
    path("api/v1/staff/bills/<uuid:bill_id>/void", billing_views.bill_void),
    path("api/v1/staff/bills/<uuid:bill_id>/credit-note", billing_views.bill_credit_note),
    path("api/v1/staff/visits/<uuid:visit_id>/close-empty", billing_views.visit_close_empty),
```

- [ ] **Step 6: Run**

Run: `uv run pytest tests/test_bill_corrections.py tests/test_route_isolation.py tests/test_undo.py tests/test_lines.py tests/test_smoke_flow.py -q`
Expected: every test passes (`tests/test_bill_corrections.py`: 5 passed; the sweep checks 76). The three older files exercise `apply_move`, `cancel_checkout` and `complete_billing` for outlets without a bill: unchanged.

Run: `uv run pytest -q`
Expected: every test passes.

Checked while writing this plan: the anchors of Step 3 were read in `api/lines.py` and `api/staff.py` as they stood when phase 3's Tasks 8 to 10 had landed; the routes `…/lines/{id}/undo`, `…/tables/{id}/orders` and `…/visits/{id}/move` and the codes they answer with in checkout were read in the code. **Unverified:** nothing here has run. `apply_move` now makes one more indexed query per move; if `tests/test_service_concurrency.py` becomes slower or flaky, that query is the first thing to look at.

- [ ] **Step 7: Commit**

```bash
git add api/lines.py api/staff.py api/billing/service.py api/billing/serializers.py api/billing/views.py \
        dinebridge/urls.py tests/test_bill_corrections.py tests/test_route_isolation.py
git commit -m "feat(billing): void and reissue, full credit notes, closing an empty visit; no order change under a bill in force"
```

---

### Task 11: Races, on real connections

Everything so far was tested one request at a time, inside one transaction. This task runs the pairs and crowds that can collide, on real threads, each with its own connection, its own context and real commits. Nothing in `api/` changes unless a test here fails.

Each connection sets `lock_timeout = 15s` and `statement_timeout = 30s`, and the barrier itself times out, so a deadlock or a lost wake-up fails the test in seconds instead of hanging the suite.

**What is proven.**

| Claim | Test |
|---|---|
| Fifty bills issued at once for fifty tables of one outlet take the numbers 1 to 50: no gap, no duplicate, each at most 16 characters | `test_fifty_bills_issued_at_once_take_fifty_consecutive_numbers` |
| An issue that fails after it has taken its number leaves no gap | `test_an_issue_that_fails_after_taking_its_number_leaves_no_gap` |
| Two concurrent issues for one visit produce one bill | `test_two_cashiers_issuing_one_tables_bill_at_once_produce_one_bill` |
| Two cashiers paying one bill at once cannot overpay | `test_two_cashiers_paying_one_bill_at_once_cannot_overpay` |
| The same payment sent twice at once is recorded once and closes the table once | `test_the_same_payment_sent_twice_at_once_is_recorded_once_and_closes_the_table_once` |
| A void and a payment of one bill at once: one wins, the other is refused | `test_a_void_and_a_payment_of_one_bill_at_once_leave_it_either_void_or_paying_never_both` |
| Voiding one bill while two others are issued: the series stays whole, the void bill keeps its number, the reissue takes the next | `test_voiding_one_bill_while_another_is_issued_keeps_the_series_whole` |
| As the database owner, where row-level security does not apply: no statement edits a bill, a line, a payment or a series; and a figure changed with a trigger disabled is found by the report | `test_the_owner_role_cannot_edit_the_books_either_and_the_report_finds_what_a_disabled_trigger_let_in` |

These tests commit real bills to the test database, and they are real bills: issued by `service.issue`, with real hashes. Task 14 checks every one of them.

**Files:**
- Create: `tests/test_billing_concurrency.py`

- [ ] **Step 1: Write the tests**

`tests/test_billing_concurrency.py`:

```python
"""Billing under real concurrency: every test commits and runs its work on real threads, each with
its own connection. A hang fails fast: every connection carries a lock and a statement timeout."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import psycopg
import pytest
from django.conf import settings
from django.db import connections

from api.billing import integrity, service
from api.billing.payments import PaymentService
from api.db import all_rows, execute, one
from api.errors import DomainError
from db.migrate import connection_options
from tests import billing
from tests.factory import make_restaurant, make_table, set_ctx

pytestmark = [pytest.mark.concurrency, pytest.mark.django_db(transaction=True)]
TOTAL = billing.BASE["total_paise"]


def restaurant(**settings_columns):
    """A restaurant that bills from DineBridge, with a slug no other test uses: its rows are really committed."""
    r = make_restaurant(f"bill-{uuid.uuid4().hex[:8]}")
    billing.enable_billing(r, **settings_columns)
    return r


def race(*jobs):
    """Run every job on its own thread and connection, released together. A job is (restaurant,
    work). Returns "ok" or the DomainError code for each, in order."""
    barrier = Barrier(len(jobs))

    def run(job):
        r, work = job
        try:
            set_ctx(r.tenant_id, r.owner_id)
            execute("SET lock_timeout = '15s'")
            execute("SET statement_timeout = '30s'")
            barrier.wait(timeout=30)
            work()
            return "ok"
        except DomainError as error:
            return error.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return list(pool.map(run, jobs))


def tables_ready_to_bill(r, count):
    """count visits of one outlet, each served and in checkout. Returns their visit IDs."""
    visit_ids = []
    for index in range(count):
        _, qr_raw = make_table(r, f"C{index}")
        visit_ids.append(billing.served_visit(r, qr_raw=qr_raw, key=f"race-order-{index}")["visit_id"])
    return visit_ids


def serials(r):
    set_ctx(r.tenant_id, r.owner_id)
    return [row["serial_no"] for row in all_rows("SELECT serial_no FROM bill WHERE outlet_id = %s ORDER BY serial_no",
                                                 [r.outlet_id])]


def test_fifty_bills_issued_at_once_take_fifty_consecutive_numbers(committed):
    r = restaurant()
    visit_ids = tables_ready_to_bill(r, 50)
    results = race(*[(r, lambda visit_id=visit_id: service.issue(visit_id, r.owner_id, TOTAL)) for visit_id in visit_ids])
    assert results == ["ok"] * 50
    assert serials(r) == list(range(1, 51))                      # no gap, no duplicate
    numbers = [row["invoice_number"] for row in all_rows("SELECT invoice_number FROM bill WHERE outlet_id = %s", [r.outlet_id])]
    assert len(set(numbers)) == 50 and all(len(number) <= 16 for number in numbers)
    assert one("SELECT next_serial FROM invoice_series WHERE outlet_id = %s", [r.outlet_id])["next_serial"] == 51


def test_an_issue_that_fails_after_taking_its_number_leaves_no_gap(committed, monkeypatch):
    r = restaurant()
    first, second = tables_ready_to_bill(r, 2)
    with monkeypatch.context() as patched:
        patched.setattr(integrity, "problems", lambda loaded: ["forced failure after the number was taken"])
        with pytest.raises(RuntimeError):
            service.issue(first, r.owner_id, TOTAL)
    assert serials(r) == []
    service.issue(second, r.owner_id, TOTAL)
    service.issue(first, r.owner_id, TOTAL)
    assert serials(r) == [1, 2]


def test_two_cashiers_issuing_one_tables_bill_at_once_produce_one_bill(committed):
    r = restaurant()
    (visit_id,) = tables_ready_to_bill(r, 1)
    results = race(*[(r, lambda: service.issue(visit_id, r.owner_id, TOTAL))] * 2)
    assert results == ["ok", "ok"]                               # the second gets the first one's bill back
    assert serials(r) == [1]


def test_two_cashiers_paying_one_bill_at_once_cannot_overpay(committed):
    r = restaurant()
    (visit_id,) = tables_ready_to_bill(r, 1)
    bill_id = service.issue(visit_id, r.owner_id, TOTAL)[0]

    def pay(key):
        PaymentService.record(bill_id, [{"method": "CASH", "amount_paise": 40000, "reference": ""}], None, r.owner_id, key)

    results = race((r, lambda: pay("race-pay-0001")), (r, lambda: pay("race-pay-0002")))
    assert sorted(results) == ["OVERPAYMENT", "ok"]
    set_ctx(r.tenant_id, r.owner_id)
    assert service.paid_paise(bill_id) == 40000


def test_the_same_payment_sent_twice_at_once_is_recorded_once_and_closes_the_table_once(committed):
    r = restaurant()
    (visit_id,) = tables_ready_to_bill(r, 1)
    bill_id = service.issue(visit_id, r.owner_id, TOTAL)[0]

    def pay():
        PaymentService.record(bill_id, [{"method": "CASH", "amount_paise": TOTAL, "reference": ""}], None, r.owner_id,
                              "race-pay-same-key")

    assert race((r, pay), (r, pay)) == ["ok", "ok"]
    set_ctx(r.tenant_id, r.owner_id)
    assert one("SELECT count(*) AS n FROM payment WHERE bill_id = %s", [bill_id])["n"] == 1
    table = one("""SELECT dt.next_visit_number FROM dining_table dt JOIN dining_visit dv ON dv.table_id = dt.id
                   WHERE dv.id = %s""", [visit_id])
    assert table["next_visit_number"] == 2


def test_a_void_and_a_payment_of_one_bill_at_once_leave_it_either_void_or_paying_never_both(committed):
    r = restaurant()
    (visit_id,) = tables_ready_to_bill(r, 1)
    bill_id = service.issue(visit_id, r.owner_id, TOTAL)[0]
    results = race(
        (r, lambda: service.void_bill(bill_id, r.owner_id, "Wrong table")),
        (r, lambda: PaymentService.record(bill_id, [{"method": "CASH", "amount_paise": 10000, "reference": ""}], None,
                                          r.owner_id, "race-void-pay-1")))
    set_ctx(r.tenant_id, r.owner_id)
    status = one("SELECT status FROM bill WHERE id = %s", [bill_id])["status"]
    assert (sorted(results), status, service.paid_paise(bill_id)) in (
        (["BILL_NOT_ISSUED", "ok"], "VOID", 0), (["PAYMENTS_RECORDED", "ok"], "ISSUED", 10000))


def test_voiding_one_bill_while_another_is_issued_keeps_the_series_whole(committed):
    r = restaurant()
    first, second, third = tables_ready_to_bill(r, 3)
    bill_id = service.issue(first, r.owner_id, TOTAL)[0]
    results = race((r, lambda: service.void_bill(bill_id, r.owner_id, "Wrong table")),
                   (r, lambda: service.issue(second, r.owner_id, TOTAL)),
                   (r, lambda: service.issue(third, r.owner_id, TOTAL)))
    assert results == ["ok", "ok", "ok"]
    assert serials(r) == [1, 2, 3]                               # the void bill keeps its number
    service.issue(first, r.owner_id, TOTAL)                      # and the reissue takes the next one
    assert serials(r) == [1, 2, 3, 4]
    assert one("SELECT status FROM bill WHERE id = %s", [bill_id])["status"] == "VOID"


def test_the_owner_role_cannot_edit_the_books_either_and_the_report_finds_what_a_disabled_trigger_let_in(committed):
    """As the database owner (migrations, ops): row-level security does not apply, the triggers do."""
    r = restaurant()
    (visit_id,) = tables_ready_to_bill(r, 1)
    bill_id = service.issue(visit_id, r.owner_id, TOTAL)[0]
    PaymentService.record(bill_id, [{"method": "CASH", "amount_paise": 10000, "reference": ""}], None, r.owner_id,
                          "owner-test-pay-1")
    connections.close_all()
    name = settings.DATABASES["default"]["NAME"]
    with psycopg.connect(**connection_options(dbname=name)) as owner:
        for statement in (
            "UPDATE bill SET total_paise = total_paise - 100 WHERE id = %s",
            "UPDATE bill SET status = 'ISSUED' WHERE id = %s",
            "DELETE FROM bill WHERE id = %s",
            "UPDATE bill_line SET quantity = quantity + 1 WHERE bill_id = %s",
            "DELETE FROM bill_tax_group WHERE bill_id = %s",
            "UPDATE payment SET amount_paise = 1 WHERE bill_id = %s",
            "DELETE FROM payment WHERE bill_id = %s",
            """INSERT INTO bill_line(tenant_id, outlet_id, bill_id, line_no, order_line_id, item_name, variant_name,
                                     tax_category_id, hsn_sac, tax_rate_bp, unit_price_paise, quantity, gross_paise,
                                     line_discount_paise, bill_discount_share_paise, net_paise)
               SELECT tenant_id, outlet_id, bill_id, 2, order_line_id, 'Late', 'Regular', tax_category_id, hsn_sac,
                      tax_rate_bp, 100, 1, 100, 0, 0, 100 FROM bill_line WHERE bill_id = %s""",
        ):
            with pytest.raises(psycopg.Error), owner.transaction():
                owner.execute(statement, [bill_id])
        with pytest.raises(psycopg.Error), owner.transaction():
            owner.execute("UPDATE invoice_series SET next_serial = next_serial + 5 WHERE outlet_id = %s", [r.outlet_id])
        assert owner.execute("SELECT count(*) FROM billing_integrity_report() WHERE bill_id = %s", [bill_id]).fetchone()[0] == 0

        # What the report is for: someone disabled a trigger and edited a figure. Rolled back at the end.
        owner.execute("ALTER TABLE payment DISABLE TRIGGER payment_append_only")
        owner.execute("UPDATE payment SET amount_paise = %s WHERE bill_id = %s", [TOTAL + 500, bill_id])
        found = owner.execute("SELECT check_name FROM billing_integrity_report() WHERE bill_id = %s", [bill_id]).fetchall()
        assert [row[0] for row in found] == ["C9"]
        owner.rollback()
        assert owner.execute("SELECT count(*) FROM billing_integrity_report() WHERE bill_id = %s", [bill_id]).fetchone()[0] == 0
```

Committed rows stay in the test database until the next run rebuilds it; number series and invoice numbers are unique per tenant, so the restaurants of different tests never meet.

- [ ] **Step 2: Run**

Run: `uv run pytest tests/test_billing_concurrency.py -q`
Expected: `8 passed`. The fifty-table test seeds fifty visits through the API first and takes the longest (tens of seconds).

Run it five times: `for i in 1 2 3 4 5; do uv run pytest tests/test_billing_concurrency.py -q || break; done`
Expected: five passes. A race that fails once in five is a bug: read which claim failed. `lock timeout` or `deadlock detected` means two transactions took the locks in different orders: compare both with the lock order in the docstring of `api/billing/service.py` (table, visit, lines, bill, series, the event mutex last).

Run: `uv run pytest -q`
Expected: every test passes.

**Unverified:** these tests have never run. Three things may need adjusting to the machine rather than to the code: the server's `max_connections` (fifty threads open fifty connections; PostgreSQL's default of 100 is enough, a smaller setting is not); the owner connection of the last test, which uses `db.migrate.connection_options` exactly as `tests/conftest.py` does; and the time the fifty-table seed takes on a slow machine.

- [ ] **Step 3: Commit**

```bash
git add tests/test_billing_concurrency.py
git commit -m "test(billing): gap-free numbers, single payment and void-or-pay under real concurrency; the owner role cannot edit the books"
```

---

### Task 12: The bill as a PDF

Staff download and print the bill: A4 for download and business guests, an 80 mm roll for the thermal printer at the till. Nothing is stored: the PDF is rendered on demand by WeasyPrint from the rows written when the bill was issued (`service.load_bill`), so a bill prints the same content for good and a void one carries its watermark. This is the first task that needs system libraries (Pango and HarfBuzz shape Indian scripts), so it also changes the Docker image and CI. The guest and shared-link routes of Task 13 reuse `document.render` and `document.pdf_response` from here.

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| Every field of the design's section 7 is printed, in print order; fields marked T only on a Tax Invoice; tips never | `test_a_tax_invoice_prints_every_field_in_order`, `test_buyer_adjustments_tenders_and_the_amount_due`, `test_the_total_in_words_and_the_tax_summary_are_on_the_a4_page` |
| A Bill of Supply opens with the composition statement and shows no tax; an unregistered seller issues a "Bill" with the PAN and no GSTIN | `test_a_bill_of_supply_opens_with_the_composition_statement_and_shows_no_tax`, `test_an_unregistered_seller_issues_a_bill_with_the_pan_and_no_gstin`, `test_sellers_without_gst_on_the_bill_issue_their_own_document` |
| A void bill says CANCELLED across the page and under the title, and nothing about payment; the void reason is never printed | `test_a_void_bill_is_marked_cancelled_and_says_nothing_about_payment`, `test_the_paid_bill_says_paid_and_the_void_one_cancelled` |
| A union territory prints UTGST; inclusive prices print the note; a credit note is named on the bill ("Refund Note" for a seller that is not `REGULAR`) | `test_a_union_territory_prints_utgst_and_inclusive_prices_print_the_note`, `test_a_credit_note_is_named_on_the_bill_and_is_a_refund_note_for_a_seller_without_gst` |
| ₹ and item names in every bundled script are drawn with the bundled fonts, never a font of the machine | `test_item_names_in_indian_scripts_and_the_rupee_sign_survive`, `test_every_bundled_script_is_drawn_with_its_own_font`, `test_a_logo_is_embedded_and_bundled_fonts_are_the_only_fonts` |
| The total in words uses Indian numbering; amounts are integers of paise | `test_amount_in_words_uses_indian_numbering`, `test_amount_in_words_refuses_floats_and_negative_amounts`, `test_money_groups_digits_the_indian_way_and_percentages_drop_trailing_zeros` |
| The roll is one page, 80 mm wide, as long as the bill | `test_the_roll_is_72_mm_of_print_on_one_page_as_long_as_the_bill` |
| A name is text, never markup; nothing is fetched over the network | `test_markup_in_a_name_is_printed_not_interpreted_and_an_unknown_template_is_refused`, `test_rendering_never_goes_to_the_network_and_reads_only_stored_rows` |
| The document reads only what was frozen at issue | `test_an_issued_bill_prints_the_same_after_everything_it_was_made_from_has_changed` |
| Every staff role of the outlet may download; no session is 401; another tenant's owner is 403 and gets no PDF | `test_every_role_of_the_outlet_reads_the_pdf_and_nobody_else`; the route sweep with `bill_id` (count 77) |
| A PDF route answers `Accept: application/pdf` and a browser's navigation header; its errors are JSON; other routes are unchanged | `test_the_pdf_route_answers_a_browser_and_a_pdf_only_client_and_errors_stay_json` |
| Downloads are limited per person (`BILL_PDF_STAFF`), inside the view because the route is a GET | `test_pdf_downloads_are_limited_per_person` |
| The logo is read through the storage interface, kept for an hour, and skipped when it cannot be read | `test_the_logo_is_read_through_storage_once_an_hour_and_a_missing_one_is_skipped`, `test_both_stores_read_back_what_was_saved`, `test_reading_a_missing_object_is_a_storage_error` |

**Decisions the design left open, settled here.**

- **`document.render_data(data, template, logo)`** renders from a `load_bill`-shaped dict and touches no database, cache or storage; `render(bill_id, template)` is `load_bill` + the logo + `render_data`. Most tests and the image check in CI use `render_data` with `document.sample_data()`, so they need no database.
- **WeasyPrint is imported inside the functions that use it.** It loads Pango when imported; a laptop without Pango can then still import `api.billing.document`, start the API and run every suite except this one.
- **One render at a time per process** (a lock): the font configuration is built once and shared. A render takes about 0.1 s (measured: A4 0.08 s, roll 0.12 s, two passes; the first render of a process 0.5 s), so the lock is not a bottleneck at restaurant volumes.
- **The roll's length** comes from an empty `<a id="bill-end">` at the end of the document: WeasyPrint reports its position on the first pass (`Page.anchors`, public API), and the second pass uses a page that long plus the bottom margin.
- **On the roll the SAC is printed under each item** instead of in a column: 72 mm has no room for six columns, and the code must still be on the document.
- **A corrected tender is not printed**: a payment and the negative row that reverses it cancel out, and neither appears. Refunds under a credit note are printed as "Refund (Cash)".
- **Template choice:** `?template=A4|THERMAL_80`; without it, the outlet's `default_bill_template`. That is a printing preference, not content: the same fields are printed either way.
- **Fonts:** static hinted TTFs from the Noto project's own distribution repository, pinned to one commit. Twenty files, 4.0 MB (the design estimated 7 MB).

**What PDF text extraction can and cannot prove.** The tests read text back with `pypdf`. Extraction maps glyphs back to characters, and for Indian scripts that mapping is lossy for some words even though the page is drawn correctly: a glyph that stands for a reordered or split vowel sign has no single character to map back to. Found by experiment with these fonts: `पनीर टिक्का`, `சாம்பார் வடை`, `పెసరట్టు` (all with conjuncts or vowel signs) come back exactly; `தோசை`, `बटर नान`, `রসগোল্লা` do not. The tests therefore assert on words that round-trip, and separately that each script was drawn with its own bundled font (the PDF's font list), which is the stronger check that shaping had the right font. Whether a page *looks* right is checked once by eye in Step 13.

**Files:**
- Create: `api/billing/document.py`, `api/billing/render_check.py`, `api/billing/templates/billing/v1/bill.html`, `api/billing/templates/billing/v1/a4.css`, `api/billing/templates/billing/v1/thermal.css`, `api/billing/fonts/` (20 `.ttf` files, `OFL.txt`, `SHA256SUMS`, `README.md`), `tests/test_bill_document.py`
- Modify: `pyproject.toml`, `uv.lock`, `requirements.txt`, `Dockerfile`, `.github/workflows/ci.yml`, `api/storage.py`, `api/security/policy.py`, `api/billing/views.py`, `dinebridge/urls.py`, `tests/test_storage.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: System libraries on this machine**

WeasyPrint draws text with Pango and HarfBuzz, which are system libraries, not Python packages.

- macOS: `brew install pango` (it brings HarfBuzz, fontconfig and GLib).
- Debian or Ubuntu: `sudo apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fontconfig`

Without them, the first render (not the import of `api.billing.document`) prints "WeasyPrint could not import some external libraries. Please carefully follow the installation steps before reporting an issue" and raises `OSError: cannot load library 'libgobject-2.0-0'`. On macOS with Homebrew under `/opt/homebrew`, if that still appears after the install, run the tests with `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib uv run pytest …`.

- [ ] **Step 2: Dependencies, pinned exactly**

```bash
uv add "weasyprint==70.0"
uv add --dev "pypdf==7.2.0"
uv export --no-hashes --format requirements-txt -o requirements.txt
```

`pyproject.toml` now has `"weasyprint==70.0"` in `dependencies` and `"pypdf==7.2.0"` in the `dev` group. Exact pins, unlike the ranges above them: a new WeasyPrint can move text on a legal document, so an upgrade is a deliberate change that is looked at (Step 13) before it ships. `pypdf` only reads PDFs back in tests and is not in the image.

`requirements.txt` gains `weasyprint==70.0` and what it brings: `brotli`, `cffi`, `cssselect2`, `fonttools`, `pycparser`, `pydyf`, `pyphen`, `tinycss2`, `tinyhtml5`, `webencodings`, `zopfli` (and `pillow`, already there). `git diff requirements.txt` must show only added lines for these packages and `pypdf`: if another package's version moved, `uv add` re-resolved the lock; restore it with `git checkout uv.lock requirements.txt` and repeat with `uv add --frozen` followed by `uv lock`.

Unverified: WeasyPrint 70.0 and its dependencies were installed and exercised for this plan on Python 3.14.7 on macOS (arm64); the resolution inside this project's lock file was not run.

- [ ] **Step 3: Bundle the fonts**

Rendering must never depend on fonts installed on a machine, so the fonts are files in the repository, loaded with `@font-face`: Noto Sans (Latin, digits and ₹ U+20B9) and Noto Sans Devanagari, Bengali, Gujarati, Gurmukhi, Kannada, Malayalam, Oriya, Tamil and Telugu, Regular and Bold, static hinted TrueType, under the SIL Open Font License 1.1.

Create `api/billing/fonts/SHA256SUMS`:

```text
1df075a380fc7cb898acf64c1f7b3b4dd780de3caa860178bf929de35817a913  NotoSans-Bold.ttf
478c558ea716033cd60c03438f628dfa75694dcf6b5f6d505a2f05fd2b4f3823  NotoSans-Regular.ttf
923c6a4c2eb618a57ed83f4bca855b4f5287b87906a4d9df40a2ffa8ebd8c2e8  NotoSansBengali-Bold.ttf
b55c62ee531e3214da6c0701daecea89a52ba42db7d8206b92e6b51f397a3193  NotoSansBengali-Regular.ttf
6a09c8d797cfc803d32cdc731e809424d74cbaff59f503de34ade421a08e5bc2  NotoSansDevanagari-Bold.ttf
4e3c66638958c3e2ab5d37f47a8deb89fffeb7be9985c665a519bbc7ba762313  NotoSansDevanagari-Regular.ttf
7c1da9cad53f83804a330bad413b015987f4b6520da54263b0e39b7b8736525b  NotoSansGujarati-Bold.ttf
9b5a7aaeeb649a2e75a49d8b006a1f87db1b61c0df3b001609f4e0725d88dbf6  NotoSansGujarati-Regular.ttf
4f1bb4b1a05a0ebe1520678132a9448fce8f1741552c5292d7df7a7786d2c956  NotoSansGurmukhi-Bold.ttf
658d0207da305a1411c539a8b0bbeda64d4146e54fb4827facddb890b6b90d74  NotoSansGurmukhi-Regular.ttf
3db1507b3f856185fc7c00dc0addfd4797a8ea6955b86d1d21fa659cc9d5e849  NotoSansKannada-Bold.ttf
9ad74dc64838c6855b96f671fc08e425a58921b9d0c71712ea79c328a27e6e38  NotoSansKannada-Regular.ttf
d5c52d4fdf019feb21cdb748573308fa5fdd94a81d5bc71c603c076207039590  NotoSansMalayalam-Bold.ttf
c08de7fa8d032a5d6a4d120fb82c78cec60b362a4e73fa26360d89759ff2a7f9  NotoSansMalayalam-Regular.ttf
1c575e8aba40d6baf200e8abac534e9517f431d38cc8131715643037eec149da  NotoSansOriya-Bold.ttf
a16645d056017927406546aa78e4ce15e782fd8783467267b75450453d007415  NotoSansOriya-Regular.ttf
683682d585698b8b44da066d4903762d8aaa471bdffb919ac869753689ba3950  NotoSansTamil-Bold.ttf
3c0a186feb3c63c7f6d63e1511dcdc144e745ae09b98e217c83f3e317974f6f9  NotoSansTamil-Regular.ttf
ec98c4f82abfe52ebe00be298d39c469deb86cf027929987759ba1eab361fbb4  NotoSansTelugu-Bold.ttf
b274780b69d1d23fe84b55e809a152cb2ac5306d33864b1f87622f6971871aae  NotoSansTelugu-Regular.ttf
f2095b08bed08b23a6fe26112fcd679a2bee3f002eef077eb05d215ed1051bd8  OFL.txt
```

Download the files from the Noto project's distribution repository at one pinned commit and verify them (the host can be slow: each file is 55 to 630 KB):

```bash
cd api/billing/fonts
COMMIT=e785e59e4275d8f69cdb745a2c45a1d02fd50414
BASE="https://raw.githubusercontent.com/notofonts/notofonts.github.io/$COMMIT/fonts"
for family in NotoSans NotoSansDevanagari NotoSansBengali NotoSansGujarati NotoSansGurmukhi \
              NotoSansKannada NotoSansMalayalam NotoSansOriya NotoSansTamil NotoSansTelugu; do
  for weight in Regular Bold; do
    curl -fsSL --retry 3 -o "$family-$weight.ttf" "$BASE/$family/hinted/ttf/$family-$weight.ttf"
  done
done
curl -fsSL --retry 3 -o OFL.txt "$BASE/LICENSE"
shasum -a 256 -c SHA256SUMS
cd ../../..
```

Expected: 21 lines ending in `: OK`. A mismatch means the download was cut short or the file is not the pinned one: delete it and download again; never edit `SHA256SUMS` to make it pass.

Create `api/billing/fonts/README.md`:

```markdown
# Fonts for bill PDFs

`api/billing/document.py` loads these files with `@font-face`. A bill is never drawn with a font
installed on the machine, so the same bill looks the same on every server.

| Family | Files | Version |
|---|---|---|
| Noto Sans (Latin, digits, ₹) | `NotoSans-Regular.ttf`, `NotoSans-Bold.ttf` | 2.015 |
| Noto Sans Devanagari | `NotoSansDevanagari-{Regular,Bold}.ttf` | 2.007 |
| Noto Sans Bengali | `NotoSansBengali-{Regular,Bold}.ttf` | 3.011 |
| Noto Sans Gujarati | `NotoSansGujarati-{Regular,Bold}.ttf` | 2.106 |
| Noto Sans Gurmukhi | `NotoSansGurmukhi-{Regular,Bold}.ttf` | 2.004 |
| Noto Sans Kannada | `NotoSansKannada-{Regular,Bold}.ttf` | 2.006 |
| Noto Sans Malayalam | `NotoSansMalayalam-{Regular,Bold}.ttf` | 2.104 |
| Noto Sans Oriya | `NotoSansOriya-{Regular,Bold}.ttf` | 2.007 |
| Noto Sans Tamil | `NotoSansTamil-{Regular,Bold}.ttf` | 2.004 |
| Noto Sans Telugu | `NotoSansTelugu-{Regular,Bold}.ttf` | 2.005 |

Source: `https://github.com/notofonts/notofonts.github.io`, commit
`e785e59e4275d8f69cdb745a2c45a1d02fd50414`, path `fonts/<Family>/hinted/ttf/<Family>-<Weight>.ttf`
(static, hinted TrueType). `OFL.txt` is `fonts/LICENSE` of the same commit.

Licence: SIL Open Font License 1.1 (`OFL.txt`), copyright The Noto Project Authors. The licence
allows bundling and embedding in documents; the files must stay unmodified and keep their names,
and `OFL.txt` must stay next to them.

`SHA256SUMS` lists the SHA-256 of every file here: `shasum -a 256 -c SHA256SUMS`.

To add a script (Urdu is not bundled): add both weights from the same repository, add the family
to `FONT_FAMILIES` in `document.py`, add the checksums and a row above, and add a word of that
script to `OTHER_SCRIPTS` in `tests/test_bill_document.py`. To upgrade a font, replace the files,
the checksums and the version here in one commit, and look at the rendered samples
(`python -m api.billing.render_check <directory>`) before merging: glyph shapes and line breaks
can move.
```

- [ ] **Step 4: Write the failing tests**

`tests/test_bill_document.py`:

```python
"""The bill as a PDF: what it says, for each template and each kind of seller, read back out of
the PDF with pypdf. The first half renders canned data and needs no database; the second half
issues real bills and reads them through the staff route."""
import copy
import io
from datetime import datetime, timezone

import pypdf
import pytest
from django.test import Client, override_settings
from django.utils import timezone as django_timezone
from PIL import Image

from api import storage
from api.billing import document, numbering, service
from api.db import execute, one
from api.security import limits
from tests.billing import GSTIN, enable_billing, issue, pay, served_visit
from tests.factory import member, set_ctx, staff_client

COMPOSITION = "composition taxable person, not eligible to collect tax on supplies"
BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
# Words that come back out of the PDF exactly as they went in (see the task's note on extraction).
HINDI, TAMIL, TELUGU = "पनीर टिक्का", "சாம்பார் வடை", "పెసరట్టు"
OTHER_SCRIPTS = {"Bengali": "মাছ ভাত", "Gujarati": "ઢોકળા", "Gurmukhi": "ਲੱਸੀ", "Kannada": "ಇಡ್ಲಿ",
                 "Malayalam": "അപ്പം", "Odia": "ଦହି ବରା"}


def text_of(pdf):
    """The PDF's text with every run of white space as one space: the roll wraps long lines."""
    pages = pypdf.PdfReader(io.BytesIO(pdf)).pages
    return " ".join(" ".join(page.extract_text() for page in pages).split())


def fonts_of(pdf):
    """The font families embedded in the first page, without the subset tag and the weight."""
    page = pypdf.PdfReader(io.BytesIO(pdf)).pages[0]
    names = (str(entry.get_object()["/BaseFont"]) for entry in page["/Resources"]["/Font"].values())
    return {name.lstrip("/").split("+")[-1].split("-")[0] for name in names}


def canned(**bill):
    """document.sample_data() with columns of the bill row replaced."""
    data = copy.deepcopy(document.sample_data())
    data["bill"].update(bill)
    return data


def untaxed(document_type, registration_type, **bill):
    """The sample bill as issued by a seller that charges no tax."""
    data = canned(document_type=document_type, seller_registration_type=registration_type, cgst_paise=0,
                  sgst_paise=0, round_off_paise=0, total_paise=111100, **bill)
    data["groups"] = [{**data["groups"][0], "rate_bp": 0, "cgst_paise": 0, "sgst_paise": 0}]
    data["lines"] = [{**line, "tax_rate_bp": 0} for line in data["lines"]]
    data["payments"][0]["amount_paise"] = 111100
    return data


# --- amounts ------------------------------------------------------------------------------------

@pytest.mark.parametrize("paise, words", [
    (0, "Rupees Zero Only"),
    (100, "Rupees One Only"),
    (1900, "Rupees Nineteen Only"),
    (116700, "Rupees One Thousand One Hundred Sixty-Seven Only"),
    (50525, "Rupees Five Hundred Five and Paise Twenty-Five Only"),
    (5, "Rupees Zero and Paise Five Only"),
    (10000000, "Rupees One Lakh Only"),
    (1234567800, "Rupees One Crore Twenty-Three Lakh Forty-Five Thousand Six Hundred Seventy-Eight Only"),
    (25000000000, "Rupees Twenty-Five Crore Only"),
    (1000000000000, "Rupees One Thousand Crore Only"),
])
def test_amount_in_words_uses_indian_numbering(paise, words):
    assert document.amount_in_words(paise) == words


def test_amount_in_words_refuses_floats_and_negative_amounts():
    for bad in (1167.0, -100, "100", True):
        with pytest.raises(ValueError):
            document.amount_in_words(bad)


def test_money_groups_digits_the_indian_way_and_percentages_drop_trailing_zeros():
    assert [document.money(paise) for paise in (0, 5, 116700, 12345678, 1234567800, -36)] == [
        "0.00", "0.05", "1,167.00", "1,23,456.78", "1,23,45,678.00", "-0.36"]
    assert [document.percent(bp) for bp in (250, 900, 500, 1800, 25, 0)] == ["2.5", "9", "5", "18", "0.25", "0"]


# --- what each document says (canned data, no database) ------------------------------------------

@pytest.mark.parametrize("template", document.TEMPLATES)
def test_a_tax_invoice_prints_every_field_in_order(template):
    text = text_of(document.render_data(canned(), template))
    expected = ["Sample Kitchen", "Sample Foods Private Limited", "12 MG Road", "Bengaluru, Karnataka 560001",
                f"GSTIN: {GSTIN}", "FSSAI Lic. No. 12345678901234", "Tax Invoice", "INV/2627/000001",
                "02 Dec 2026, 07:45 PM", "Table T1", "Place of supply Karnataka (29)", "996331",
                "2 289.00 578.00", "Subtotal 1,111.00", "Taxable value 1,111.00", "CGST @ 2.5% 27.78",
                "SGST @ 2.5% 27.78", "Round-off +0.44", "Total ₹ 1,167.00",
                "Tax is not payable on reverse charge", "Cash 1,167.00", "PAID 02 Dec 2026, 07:45 PM", "Thank you",
                "This is a computer-generated document and does not require a signature.", "Billed by Asha"]
    positions = [text.find(part) for part in expected]
    assert -1 not in positions, [part for part, at in zip(expected, positions) if at == -1]
    assert positions == sorted(positions), "the blocks are out of print order"
    for absent in (COMPOSITION, "CANCELLED", "UTGST", "Prices are inclusive of GST", "Amount due", "Replaces",
                   "Billed to", "Tip", "PAN:"):
        assert absent not in text, absent


def test_the_total_in_words_and_the_tax_summary_are_on_the_a4_page():
    a4 = text_of(document.render_data(canned(), "A4"))
    assert "Rupees One Thousand One Hundred Sixty-Seven Only" in a4
    assert "SAC Rate Taxable value CGST SGST Total tax" in a4 and "996331 5% 1,111.00 27.78 27.78 55.56" in a4
    roll = text_of(document.render_data(canned(), "THERMAL_80"))
    assert "Total tax" not in roll           # the roll has no summary table: the rates are on the tax lines
    assert "Rupees One Thousand One Hundred" in roll and "SAC 996331" in roll


@pytest.mark.parametrize("template", document.TEMPLATES)
def test_item_names_in_indian_scripts_and_the_rupee_sign_survive(template):
    text = text_of(document.render_data(canned(), template))
    for words in (HINDI, TAMIL, TELUGU, "₹"):
        assert words in text, words


def test_every_bundled_script_is_drawn_with_its_own_font():
    data = canned()
    data["lines"] = [{**data["lines"][0], "line_no": number, "item_name": f"{script} {word}"}
                     for number, (script, word) in enumerate(OTHER_SCRIPTS.items(), start=1)]
    pdf = document.render_data(data, "A4")
    text = text_of(pdf)
    for script, word in OTHER_SCRIPTS.items():
        assert word in text, script
    assert {"NotoSansBengali", "NotoSansGujarati", "NotoSansGurmukhi", "NotoSansKannada", "NotoSansMalayalam",
            "NotoSansOriya"} <= fonts_of(pdf)


@pytest.mark.parametrize("template", document.TEMPLATES)
def test_a_bill_of_supply_opens_with_the_composition_statement_and_shows_no_tax(template):
    text = text_of(document.render_data(untaxed("BILL_OF_SUPPLY", "COMPOSITION"), template))
    assert text.startswith(COMPOSITION)
    assert "Bill of Supply" in text and f"GSTIN: {GSTIN}" in text and "Total ₹ 1,111.00" in text
    for absent in ("Tax Invoice", "CGST", "SGST", "Taxable value", "Place of supply", "reverse charge", "Total tax"):
        assert absent not in text, absent


@pytest.mark.parametrize("template", document.TEMPLATES)
def test_an_unregistered_seller_issues_a_bill_with_the_pan_and_no_gstin(template):
    data = untaxed("BILL", "UNREGISTERED", seller_gstin=None)
    data["bill"]["seller_snapshot"]["pan"] = "ABCDE1234F"
    text = text_of(document.render_data(data, template))
    assert "PAN: ABCDE1234F" in text and "FSSAI Lic. No. 12345678901234" in text
    assert " Bill No. INV/2627/000001" in text   # the title is the one word
    for absent in ("GSTIN", "Tax Invoice", "Bill of Supply", COMPOSITION, "CGST", "Taxable value"):
        assert absent not in text, absent
    data["bill"]["seller_snapshot"]["pan"] = None
    assert "PAN" not in text_of(document.render_data(data, template))


@pytest.mark.parametrize("template", document.TEMPLATES)
def test_a_void_bill_is_marked_cancelled_and_says_nothing_about_payment(template):
    data = canned(status="VOID", paid_at=None)
    data["payments"] = []
    text = text_of(document.render_data(data, template))
    assert text.count("CANCELLED") == 2          # across the page, and under the title
    assert "PAID" not in text and "Amount due" not in text and "INV/2627/000001" in text


def test_a_union_territory_prints_utgst_and_inclusive_prices_print_the_note():
    data = canned(uses_utgst=True, seller_state_code="04", sgst_paise=0, utgst_paise=2778)
    data["bill"]["seller_snapshot"]["state_name"] = "Chandigarh"
    data["groups"] = [{**data["groups"][0], "sgst_paise": 0, "utgst_paise": 2778}]
    text = text_of(document.render_data(data, "A4"))
    assert "UTGST @ 2.5% 27.78" in text and "Place of supply Chandigarh (04)" in text and "SGST" not in text
    assert "SAC Rate Taxable value CGST UTGST Total tax" in text

    inclusive = canned(prices_include_tax=True, gross_paise=80900, net_paise=80900, taxable_paise=77048,
                       cgst_paise=1926, sgst_paise=1926, round_off_paise=0, total_paise=80900)
    inclusive["groups"] = [{**inclusive["groups"][0], "base_paise": 80900, "taxable_paise": 77048,
                            "cgst_paise": 1926, "sgst_paise": 1926}]
    text = text_of(document.render_data(inclusive, "THERMAL_80"))
    assert "Prices are inclusive of GST" in text and "Taxable value 770.48" in text and "Round-off" not in text


def full_bill():
    """An issued, part-paid reissue with a buyer, every kind of adjustment, a corrected tender,
    certificates and a header."""
    data = canned(status="ISSUED", paid_at=None, buyer_name="Acme Traders", buyer_gstin="27AAPFU0939F1ZV",
                  buyer_address="4 Fort Road, Mumbai", gross_paise=159300, line_discount_paise=17675,
                  bill_discount_paise=14163, net_paise=127462, service_charge_paise=12746, taxable_paise=140208,
                  cgst_paise=3505, sgst_paise=3505, round_off_paise=-18, total_paise=147200)
    data["bill"]["seller_snapshot"].update(
        phone="080 4000 1234", email="hello@sample.example", bill_header="Open 11 am to 11 pm",
        certificates=[{"label": "Halal", "number": "HC-778"}, {"label": "ISO 22000", "number": "Q-91"}])
    base = {"hsn_sac": "996331", "tax_rate_bp": 500, "variant_name": "Regular", "modifiers_text": "",
            "complimentary_qty": 0, "line_discount_paise": 0}
    data["lines"] = [
        {**base, "line_no": 1, "item_name": "Butter Chicken", "unit_price_paise": 42500, "quantity": 1,
         "gross_paise": 42500, "bill_discount_share_paise": 4250, "net_paise": 38250},
        {**base, "line_no": 2, "item_name": "Veg Pulao", "unit_price_paise": 18500, "quantity": 1, "gross_paise": 18500,
         "modifiers_text": "Extra cheese, No onion", "line_discount_paise": 2775, "bill_discount_share_paise": 1573,
         "net_paise": 14152},
        {**base, "line_no": 3, "item_name": "Butter Chicken", "unit_price_paise": 42500, "quantity": 1,
         "gross_paise": 42500, "bill_discount_share_paise": 4250, "net_paise": 38250},
        {**base, "line_no": 4, "item_name": "Roti", "unit_price_paise": 6500, "quantity": 4, "gross_paise": 26000,
         "bill_discount_share_paise": 2600, "net_paise": 23400},
        {**base, "line_no": 5, "item_name": "Gulab Jamun", "unit_price_paise": 14900, "quantity": 2,
         "gross_paise": 29800, "complimentary_qty": 1, "line_discount_paise": 14900,
         "bill_discount_share_paise": 1490, "net_paise": 13410},
    ]
    data["groups"] = [{"rate_bp": 500, "hsn_sac": "996331", "base_paise": 140208, "service_charge_share_paise": 12746,
                       "taxable_paise": 140208, "cgst_paise": 3505, "sgst_paise": 3505, "utgst_paise": 0}]
    data["adjustments"] = [
        {"kind": "LINE_DISCOUNT", "method": "PERCENT", "value_bp": 1500, "value_paise": None, "amount_paise": 2775},
        {"kind": "COMPLIMENTARY", "method": None, "value_bp": None, "value_paise": None, "amount_paise": 14900},
        {"kind": "BILL_DISCOUNT", "method": "PERCENT", "value_bp": 1000, "value_paise": None, "amount_paise": 14163},
        {"kind": "SERVICE_CHARGE", "method": "PERCENT", "value_bp": 1000, "value_paise": None, "amount_paise": 12746},
    ]
    tender = {"reference": "", "reverses_payment_id": None, "credit_note_id": None}
    data["payments"] = [
        {**tender, "id": "p1", "method": "CARD_OFFLINE", "amount_paise": 50000, "reference": "SLIP-1"},
        {**tender, "id": "p2", "method": "CARD_OFFLINE", "amount_paise": -50000, "reverses_payment_id": "p1"},
        {**tender, "id": "p3", "method": "UPI_OFFLINE", "amount_paise": 50000, "reference": "UPI-4471"},
        {**tender, "id": "p4", "method": "OTHER", "amount_paise": 20000, "reference": "Meal voucher"},
    ]
    data["replaces_invoice_number"] = "INV/2627/000000"
    return data


@pytest.mark.parametrize("template", document.TEMPLATES)
def test_buyer_adjustments_tenders_and_the_amount_due(template):
    text = text_of(document.render_data(full_bill(), template))
    for part in ("080 4000 1234", "hello@sample.example", "Halal: HC-778", "ISO 22000: Q-91", "Open 11 am to 11 pm",
                 "Replaces INV/2627/000000", "Billed to Acme Traders 4 Fort Road, Mumbai GSTIN: 27AAPFU0939F1ZV",
                 "Extra cheese, No onion", "Item discount: -27.75", "Complimentary × 1: -149.00",
                 "Subtotal 1,593.00", "Complimentary and item discounts -176.75", "Discount (10%) -141.63",
                 "Service charge (voluntary) 127.46", "Taxable value 1,402.08", "CGST @ 2.5% 35.05",
                 "Round-off -0.18", "Total ₹ 1,472.00", "UPI UPI-4471 500.00", "Meal voucher 200.00",
                 "Amount due ₹ 772.00"):
        assert part in text, part
    assert text.count("Butter Chicken") == 1 and "2 425.00 850.00" in text    # two identical lines, printed as one
    assert "SLIP-1" not in text and "PAID" not in text                          # the corrected tender is not printed


def test_a_credit_note_is_named_on_the_bill_and_is_a_refund_note_for_a_seller_without_gst():
    note = {"credit_note_number": "CRN/2627/000001", "issued_at": datetime(2026, 12, 3, 6, 0, tzinfo=timezone.utc)}
    refund = {"id": "p2", "method": "CASH", "amount_paise": -116700, "reference": "", "reverses_payment_id": None,
              "credit_note_id": "n1"}
    data = canned()
    data["credit_note"], data["payments"] = note, [*data["payments"], refund]
    text = text_of(document.render_data(data, "A4"))
    assert "Credit Note CRN/2627/000001 dated 03 Dec 2026, 11:30 AM" in text and "Refund (Cash) -1,167.00" in text
    unregistered = untaxed("BILL", "UNREGISTERED", seller_gstin=None)
    unregistered["credit_note"] = note
    assert "Refund Note CRN/2627/000001" in text_of(document.render_data(unregistered, "THERMAL_80"))


def test_the_roll_is_72_mm_of_print_on_one_page_as_long_as_the_bill():
    short = pypdf.PdfReader(io.BytesIO(document.render_data(canned(), "THERMAL_80")))
    long = pypdf.PdfReader(io.BytesIO(document.render_data(full_bill(), "THERMAL_80")))
    millimetres = lambda points: float(points) / 72 * 25.4
    for reader in (short, long):
        assert len(reader.pages) == 1 and round(millimetres(reader.pages[0].mediabox.width)) == 80
    assert 100 < millimetres(short.pages[0].mediabox.height) < millimetres(long.pages[0].mediabox.height) < 600
    a4 = pypdf.PdfReader(io.BytesIO(document.render_data(canned(), "A4"))).pages[0].mediabox
    assert (round(millimetres(a4.width)), round(millimetres(a4.height))) == (210, 297)


def test_markup_in_a_name_is_printed_not_interpreted_and_an_unknown_template_is_refused():
    data = canned(seller_trade_name="<b>Bold</b> & Sons")
    data["lines"][3]["item_name"] = '<img src="http://example.invalid/x.png">Lassi'
    text = text_of(document.render_data(data, "A4"))
    assert "<b>Bold</b> & Sons" in text and '<img src="http://example.invalid/x.png">Lassi' in text
    with pytest.raises(ValueError):
        document.render_data(canned(), "LETTER")


def test_a_logo_is_embedded_and_bundled_fonts_are_the_only_fonts():
    buffer = io.BytesIO()
    Image.new("RGB", (120, 60), "tomato").save(buffer, format="PNG")
    with_logo = pypdf.PdfReader(io.BytesIO(document.render_data(canned(), "A4", logo=buffer.getvalue())))
    assert len(with_logo.pages[0].images) == 1
    plain = pypdf.PdfReader(io.BytesIO(document.render_data(canned(), "A4")))
    assert len(plain.pages[0].images) == 0
    fonts = fonts_of(document.render_data(canned(), "A4"))
    # Nothing came from a font of the machine, and each script of the sample used its own family.
    assert fonts == {"NotoSans", "NotoSansDevanagari", "NotoSansTamil", "NotoSansTelugu"}


def test_the_logo_is_read_through_storage_once_an_hour_and_a_missing_one_is_skipped(tmp_path):
    with override_settings(MEDIA_ROOT=tmp_path):
        storage.LocalStorage().save("uploaded/t/logo.png", b"\x89PNG-bytes", "image/png")
        assert document._logo("uploaded/t/logo.png") == b"\x89PNG-bytes"
        storage.LocalStorage().delete("uploaded/t/logo.png")
        assert document._logo("uploaded/t/logo.png") == b"\x89PNG-bytes"   # from the cache
        assert document._logo("uploaded/t/never.png") is None and document._logo(None) is None


# --- real bills, through the staff route --------------------------------------------------------

def pdf_url(bill_id, template=None):
    return f"/api/v1/staff/bills/{bill_id}/pdf" + (f"?template={template}" if template else "")


def year_label():
    """Today's financial year as a bill number carries it, e.g. '2627': these bills are issued now."""
    fy = numbering.fy_start_year(django_timezone.now(), "Asia/Kolkata")
    return f"{fy % 100:02d}{(fy + 1) % 100:02d}"


def test_a_cashier_downloads_the_issued_bill_in_both_templates(alpha):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    _, cashier = member(alpha, "CASHIER", "kiran")
    for template, summary in (("A4", True), ("THERMAL_80", False), (None, False)):   # the outlet's default is the roll
        response = cashier.get(pdf_url(bill_id, template))
        assert response.status_code == 200, response.content[:200]
        assert response["Content-Type"] == "application/pdf" and response.content.startswith(b"%PDF")
        assert response["Cache-Control"] == "private, no-store" and response["Referrer-Policy"] == "no-referrer"
        assert response["Content-Disposition"] == f'inline; filename="INV-{year_label()}-000001.pdf"'
        text = text_of(response.content)
        # Two Biryani at 299.00, 5% GST: taxable 598.00, each half 14.95, total 627.90, rounded to 628.00.
        for part in ("Tax Invoice", f"INV/{year_label()}/000001", f"GSTIN: {GSTIN}", "FSSAI Lic. No.", "Table T1", "Biryani",
                     "2 299.00 598.00", "Taxable value 598.00", "CGST @ 2.5% 14.95", "SGST @ 2.5% 14.95",
                     "Round-off +0.10", "Total ₹ 628.00", "Amount due ₹ 628.00"):
            assert part in text, (template, part)
        assert ("Total tax" in text) is summary
    assert cashier.get(pdf_url(bill_id, "LETTER")).status_code == 422


def test_the_paid_bill_says_paid_and_the_void_one_cancelled(alpha):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    owner = staff_client(alpha.owner_email)
    pay(alpha, bill_id)
    text = text_of(owner.get(pdf_url(bill_id, "A4")).content)
    assert "Cash 628.00" in text and "PAID" in text and "Amount due" not in text and "CANCELLED" not in text

    second_bill = issue(alpha, served_visit(alpha, key="order-key-two")["visit_id"])
    voided = owner.post(f"/api/v1/staff/bills/{second_bill}/void", data='{"reason": "Wrong table"}',
                        content_type="application/json")
    assert voided.status_code == 200, voided.content
    text = text_of(owner.get(pdf_url(second_bill, "THERMAL_80")).content)
    assert text.count("CANCELLED") == 2 and f"INV/{year_label()}/000002" in text and "Wrong table" not in text


@pytest.mark.parametrize("registration_type, title", [("COMPOSITION", "Bill of Supply"), ("UNREGISTERED", "Bill")])
def test_sellers_without_gst_on_the_bill_issue_their_own_document(alpha, registration_type, title):
    enable_billing(alpha, registration_type=registration_type)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    text = text_of(staff_client(alpha.owner_email).get(pdf_url(bill_id, "A4")).content)
    assert title in text and "Total ₹ 598.00" in text and "CGST" not in text and "Tax Invoice" not in text
    assert text.startswith(COMPOSITION) is (registration_type == "COMPOSITION")
    assert ("GSTIN" in text) is (registration_type == "COMPOSITION")


def test_an_issued_bill_prints_the_same_after_everything_it_was_made_from_has_changed(alpha):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    owner = staff_client(alpha.owner_email)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    before = (service.load_bill(bill_id), text_of(owner.get(pdf_url(bill_id, "A4")).content))

    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("""UPDATE outlet_legal_profile SET trade_name = 'Renamed Kitchen', legal_name = 'Renamed Foods',
                      address_line1 = '99 New Road', bill_footer = 'New footer', version = version + 1
               WHERE outlet_id = %s""", [alpha.outlet_id])
    execute("UPDATE tax_category SET name = 'Renamed rate' WHERE tenant_id = %s", [alpha.tenant_id])
    execute("UPDATE menu_item SET name = 'Renamed dish' WHERE id = %s", [alpha.item_id])
    execute("UPDATE dining_table SET label = 'T99' WHERE id = %s", [alpha.table_id])
    execute("""UPDATE outlet_billing_settings SET prices_include_tax = true, round_to_rupee = false,
                      invoice_prefix = 'NEW', version = version + 1 WHERE outlet_id = %s""", [alpha.outlet_id])
    execute("UPDATE outlet SET timezone = 'Asia/Kolkata', name = 'Renamed outlet' WHERE id = %s", [alpha.outlet_id])

    assert service.load_bill(bill_id) == before[0]
    after = text_of(owner.get(pdf_url(bill_id, "A4")).content)
    assert after == before[1] and "Renamed" not in after and "T99" not in after and "New footer" not in after


def test_every_role_of_the_outlet_reads_the_pdf_and_nobody_else(alpha, beta):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    for role, name in (("MANAGER", "meera"), ("CASHIER", "kiran"), ("WAITER", "ravi"), ("KITCHEN", "anil")):
        _, client = member(alpha, role, name)
        assert client.get(pdf_url(bill_id)).status_code == 200, role
    assert Client().get(pdf_url(bill_id)).status_code == 401
    outsider = staff_client(beta.owner_email).get(pdf_url(bill_id))
    assert outsider.status_code == 403 and outsider.json()["code"] == "FORBIDDEN"
    assert b"%PDF" not in outsider.content


def test_the_pdf_route_answers_a_browser_and_a_pdf_only_client_and_errors_stay_json(alpha):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    owner = staff_client(alpha.owner_email)
    for accept in ("application/pdf", BROWSER_ACCEPT, "*/*"):
        response = owner.get(pdf_url(bill_id), HTTP_ACCEPT=accept)
        assert response.status_code == 200 and response["Content-Type"] == "application/pdf", accept
    refused = Client().get(pdf_url(bill_id), HTTP_ACCEPT="application/pdf")
    assert refused.status_code == 401 and refused["Content-Type"] == "application/json"
    assert refused.json()["code"] == "AUTH_REQUIRED"
    # A route that was not declared with pdf=True still negotiates JSON only.
    assert owner.get(f"/api/v1/staff/bills/{bill_id}", HTTP_ACCEPT="application/pdf").status_code == 406


def test_pdf_downloads_are_limited_per_person(alpha, frozen_limit_clock, monkeypatch):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    monkeypatch.setattr(limits, "BILL_PDF_STAFF", limits.Limit("bill_pdf_staff", 2, 60))
    owner = staff_client(alpha.owner_email)
    assert [owner.get(pdf_url(bill_id)).status_code for _ in range(3)] == [200, 200, 429]
    _, cashier = member(alpha, "CASHIER", "kiran")
    assert cashier.get(pdf_url(bill_id)).status_code == 200   # another person has their own allowance


def test_rendering_never_goes_to_the_network_and_reads_only_stored_rows(alpha, monkeypatch):
    enable_billing(alpha)
    bill_id = issue(alpha, served_visit(alpha)["visit_id"])
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT template_version FROM bill WHERE id = %s", [bill_id])["template_version"] == document.TEMPLATE_VERSION

    def refuse(*args, **kwargs):
        raise AssertionError("a bill must render without opening a socket")
    monkeypatch.setattr("socket.socket.connect", refuse)
    monkeypatch.setattr(service, "load_bill", lambda _: document.sample_data())
    assert document.render(bill_id, "A4").startswith(b"%PDF")
```

The arithmetic behind the expectations: `tests/factory.py` sells Biryani at ₹299.00 and `served_visit` orders two, so the bill is 2 × 299.00 = 598.00 taxable; each half of 5% is 598.00 × 2.5% = 14.95; 598.00 + 29.90 = 627.90, rounded to 628.00 with a round-off of +0.10. A seller that is not `REGULAR` charges 598.00. `full_bill()` is worked example C of the design with Butter Chicken split into two identical lines and a 10% voluntary service charge: net 1,274.62, service charge 127.46, taxable 1,402.08, each half 35.052 → 35.05, 1,472.18 rounded to 1,472.00 (round-off −0.18), of which 700.00 is paid and 772.00 due. `1234567800` paise is ₹1,23,45,678.00.

In `tests/test_storage.py`, add this method to `FakeS3` (below `delete_object`):

```python
    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "Not Found"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key]["Body"])}
```

change its docstring to `"""The four boto3 client calls S3Storage makes."""`, and append:

```python
def test_both_stores_read_back_what_was_saved(tmp_path):
    with override_settings(MEDIA_ROOT=tmp_path):
        local = storage.LocalStorage()
        local.save("uploaded/t/logo.png", b"\x89PNG-bytes", "image/png")
        assert local.read("uploaded/t/logo.png") == b"\x89PNG-bytes"
    bucket = storage.S3Storage("photos", "https://cdn.example.test", FakeS3())
    bucket.save("uploaded/t/logo.webp", b"abc", "image/webp")
    assert bucket.read("uploaded/t/logo.webp") == b"abc"


def test_reading_a_missing_object_is_a_storage_error(tmp_path):
    with override_settings(MEDIA_ROOT=tmp_path), pytest.raises(storage.StorageError):
        storage.LocalStorage().read("uploaded/t/missing.png")
    with pytest.raises(storage.StorageError):
        storage.S3Storage("photos", "https://cdn.example.test", FakeS3()).read("uploaded/t/missing.webp")
```

In `tests/test_route_isolation.py`, change `assert checked == 76` to `assert checked == 77`. `bill_id` is already in `_beta_ids` (Task 8).

- [ ] **Step 5: Run to confirm failure**

Run: `uv run pytest tests/test_bill_document.py tests/test_storage.py tests/test_route_isolation.py -q`
Expected: `tests/test_bill_document.py` fails at collection with `ImportError: cannot import name 'document' from 'api.billing'`; the two new storage tests fail with `AttributeError: 'LocalStorage' object has no attribute 'read'`; the route sweep fails with `assert 76 == 77`.

- [ ] **Step 6: `api/storage.py` reads**

Change the second line of the module docstring to:

```python
Both classes offer save(key, content, content_type), delete(key), exists(key), read(key) and url(key),
```

and the docstring of `StorageError` to `"""The file could not be stored, checked, read or removed."""`.

In `LocalStorage`, add below `exists`:

```python
    def read(self, key):
        try:
            return (settings.MEDIA_ROOT / key).read_bytes()
        except OSError as exc:
            raise StorageError(str(exc)) from exc
```

In `S3Storage`, add below `exists` (above `url`):

```python
    def read(self, key):
        try:
            return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(str(exc)) from exc
```

A missing object is a `StorageError` in both: the one caller, the bill's logo, treats every failure the same way (the bill is printed without it). `docs/deployment.md` already lists `s3:GetObject` among the permissions the credentials need; nothing changes there.

- [ ] **Step 7: `api/security/policy.py`: a route may answer with a PDF**

DRF negotiates the response type before the view runs, and this project renders JSON only: a request with `Accept: application/pdf` would get 406 from a route that returns a PDF. Phase 2 solved the same problem for event streams; this generalises it.

Add below the class `_EventStreamMedia`:

```python
class _PdfMedia(BaseRenderer):
    """Names the media type of a PDF route for content negotiation. Like _EventStreamMedia it never
    renders: the view returns an HttpResponse, and errors are rendered as JSON."""
    media_type = "application/pdf"
    format = "pdf"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        raise NotImplementedError("a PDF is not rendered from response data")
```

Replace the function `_declare` with:

```python
def _declare(kind, methods, handler, stream=False, pdf=False):
    view = api_view(methods)(handler)
    view.route_kind = kind
    media = ([_EventStreamMedia] if stream else []) + ([_PdfMedia] if pdf else [])
    if media:
        # On this view's own class: no other route's negotiation changes.
        view.cls.renderer_classes = [JSONRenderer, *media]
        view.cls.content_negotiation_class = _StreamNegotiation
    return view
```

`_StreamNegotiation` is reused as it is: it accepts what the listed renderers accept and renders whatever DRF itself produces (an error body) as JSON.

Then give the three decorators the flag. Each change is one signature line, one docstring line and one call:

| Decorator | Signature becomes | Its `return _declare(...)` becomes |
|---|---|---|
| `staff_route` | `def staff_route(methods, *, entity=None, roles=ALL_STAFF, scope="outlet", limit=None, stream=False, pdf=False):` | `return _declare("staff", methods, handler, stream, pdf)` |
| `guest_route` | `def guest_route(methods, *, limit=None, allow_revoked_for=(), stream=False, pdf=False):` | `return _declare("guest", methods, handler, stream, pdf)` |
| `public_route` | `def public_route(methods, *, tenant_from=None, limit=limits.PUBLIC_DEFAULT, pdf=False):` | `return _declare("public", methods, handler, pdf=pdf)` |

and add to the docstring of each: `pdf=True for a view that returns a PDF (see _PdfMedia).`

- [ ] **Step 8: The template and its two stylesheets**

`api/billing/templates/billing/v1/bill.html` (one template for both sizes; every value is a string prepared by `document.build_context`, and autoescaping is on):

```html
<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>{{ title }} {{ number }}</title></head>
<body class="{% if thermal %}thermal{% else %}a4{% endif %}">
{% if cancelled %}<div class="watermark">CANCELLED</div>{% endif %}
{% if composition_statement %}<p class="composition">{{ composition_statement }}</p>{% endif %}
<header class="seller">
  {% if logo_uri %}<img class="logo" src="{{ logo_uri }}" alt="">{% endif %}
  <h1>{{ trade_name }}</h1>
  {% if legal_name %}<p class="legal-name">{{ legal_name }}</p>{% endif %}
  {% for part in address %}<p>{{ part }}</p>{% endfor %}
  {% if contact %}<p>{{ contact }}</p>{% endif %}
  {% if registration %}<p>{{ registration }}</p>{% endif %}
  <p>FSSAI Lic. No. {{ fssai }}</p>
  {% for certificate in certificates %}<p>{{ certificate }}</p>{% endfor %}
  {% if bill_header %}<p class="note">{{ bill_header }}</p>{% endif %}
</header>
<h2 class="title">{{ title }}</h2>
{% if cancelled %}<p class="cancelled">CANCELLED</p>{% endif %}
<table class="meta">
  <tr><th>No.</th><td>{{ number }}</td></tr>
  <tr><th>Date</th><td>{{ issued }}</td></tr>
  <tr><th>Table</th><td>{{ table_label }}</td></tr>
  {% if replaces %}<tr><th>Replaces</th><td>{{ replaces }}</td></tr>{% endif %}
  {% if tax_invoice %}<tr><th>Place of supply</th><td>{{ place_of_supply }}</td></tr>{% endif %}
</table>
{% if buyer %}
<section class="buyer">
  <h3>Billed to</h3>
  {% if buyer.name %}<p>{{ buyer.name }}</p>{% endif %}
  {% if buyer.address %}<p>{{ buyer.address }}</p>{% endif %}
  {% if buyer.gstin %}<p>GSTIN: {{ buyer.gstin }}</p>{% endif %}
</section>
{% endif %}
<table class="lines">
  <thead><tr><th class="serial">#</th><th class="description">Item</th>{% if not thermal %}<th class="sac">SAC</th>{% endif %}<th class="number">Qty</th><th class="number">Rate</th><th class="number">Amount</th></tr></thead>
  <tbody>
  {% for line in lines %}
    <tr>
      <td class="serial">{{ line.serial }}</td>
      <td class="description">{{ line.item_name }}{% if line.variant_name %} <span class="variant">{{ line.variant_name }}</span>{% endif %}
        {% if thermal %}<div class="detail">SAC {{ line.hsn_sac }}</div>{% endif %}
        {% if line.modifiers_text %}<div class="detail">{{ line.modifiers_text }}</div>{% endif %}
        {% if line.complimentary_qty %}<div class="detail">Complimentary × {{ line.complimentary_qty }}: -{{ line.complimentary }}</div>{% endif %}
        {% if line.discount %}<div class="detail">Item discount: -{{ line.discount }}</div>{% endif %}
      </td>
      {% if not thermal %}<td class="sac">{{ line.hsn_sac }}</td>{% endif %}
      <td class="number">{{ line.quantity }}</td>
      <td class="number">{{ line.unit_price }}</td>
      <td class="number">{{ line.amount }}</td>
    </tr>
  {% endfor %}
  </tbody>
</table>
<table class="totals">
  <tr><th>Subtotal</th><td>{{ subtotal }}</td></tr>
  {% if line_discount %}<tr><th>Complimentary and item discounts</th><td>-{{ line_discount }}</td></tr>{% endif %}
  {% if bill_discount %}<tr><th>{{ discount_label }}</th><td>-{{ bill_discount }}</td></tr>{% endif %}
  {% if service_charge %}<tr><th>Service charge (voluntary)</th><td>{{ service_charge }}</td></tr>{% endif %}
  {% if tax_invoice %}
  <tr><th>Taxable value</th><td>{{ taxable }}</td></tr>
  {% for group in groups %}
  <tr><th>CGST @ {{ group.half_rate }}%</th><td>{{ group.cgst }}</td></tr>
  <tr><th>{{ state_tax_name }} @ {{ group.half_rate }}%</th><td>{{ group.state_tax }}</td></tr>
  {% endfor %}
  {% endif %}
  {% if round_off %}<tr><th>Round-off</th><td>{{ round_off }}</td></tr>{% endif %}
  <tr class="grand"><th>Total</th><td>₹ {{ total }}</td></tr>
</table>
<p class="words">{{ total_words }}</p>
{% if tax_invoice and not thermal %}
<table class="tax-summary">
  <thead><tr><th>SAC</th><th class="number">Rate</th><th class="number">Taxable value</th><th class="number">CGST</th><th class="number">{{ state_tax_name }}</th><th class="number">Total tax</th></tr></thead>
  <tbody>
  {% for group in groups %}
    <tr><td>{{ group.hsn_sac }}</td><td class="number">{{ group.rate }}%</td><td class="number">{{ group.taxable }}</td><td class="number">{{ group.cgst }}</td><td class="number">{{ group.state_tax }}</td><td class="number">{{ group.total_tax }}</td></tr>
  {% endfor %}
  </tbody>
</table>
{% endif %}
<section class="notes">
  {% if inclusive %}<p>Prices are inclusive of GST</p>{% endif %}
  {% if tax_invoice %}<p>Tax is not payable on reverse charge</p>{% endif %}
</section>
{% if tenders or due or paid_at or credit_note %}
<section class="payment">
  <h3>Payment</h3>
  <table class="tenders">
  {% for tender in tenders %}
    <tr><th>{{ tender.label }}{% if tender.reference %} <span class="detail">{{ tender.reference }}</span>{% endif %}</th><td>{{ tender.amount }}</td></tr>
  {% endfor %}
  {% if due %}<tr class="grand"><th>Amount due</th><td>₹ {{ due }}</td></tr>{% endif %}
  </table>
  {% if paid_at %}<p class="paid">PAID {{ paid_at }}</p>{% endif %}
  {% if credit_note %}<p>{{ credit_note.title }} {{ credit_note.number }} dated {{ credit_note.issued }}</p>{% endif %}
</section>
{% endif %}
<footer>
  {% if bill_footer %}<p class="note">{{ bill_footer }}</p>{% endif %}
  <p>This is a computer-generated document and does not require a signature.</p>
  {% if cashier %}<p>Billed by {{ cashier }}</p>{% endif %}
</footer>
<a id="bill-end"></a>
</body>
</html>
```

`api/billing/templates/billing/v1/a4.css`:

```css
/* Bill, A4: for download, email and business guests. Fonts are declared by document.py. */
@page { size: A4; margin: 16mm 15mm; }
html { font-size: 10pt; color: #111; }
body { margin: 0; line-height: 1.35; }
p { margin: 0; }
h1 { font-size: 16pt; margin: 0 0 1mm; }
h2.title { font-size: 13pt; text-align: center; margin: 5mm 0 2mm; letter-spacing: 0.5px; }
h3 { font-size: 10pt; margin: 4mm 0 1mm; }
.composition { text-align: center; font-weight: 700; margin-bottom: 3mm; }
.seller { text-align: center; }
.logo { max-height: 18mm; max-width: 50mm; margin-bottom: 2mm; }
.legal-name { font-weight: 700; }
.note { margin-top: 1.5mm; }
.cancelled { text-align: center; font-weight: 700; font-size: 12pt; color: #b00020; }
.watermark { position: fixed; top: 105mm; left: 0; right: 0; text-align: center; font-size: 68pt; font-weight: 700;
             color: rgba(176, 0, 32, 0.18); transform: rotate(-28deg); }
table { border-collapse: collapse; width: 100%; }
th { text-align: left; font-weight: 700; }
.meta { width: auto; margin: 2mm 0; }
.meta th { padding-right: 6mm; font-weight: 400; color: #444; }
.lines { margin-top: 3mm; }
.lines th { border-bottom: 0.4pt solid #111; padding: 1.2mm 1mm; }
.lines td { border-bottom: 0.2pt solid #bbb; padding: 1.2mm 1mm; vertical-align: top; }
.serial { width: 7mm; }
.sac { width: 17mm; }
.number { text-align: right; white-space: nowrap; }
.variant, .detail { color: #444; font-size: 9pt; }
.totals { width: 82mm; margin: 3mm 0 0 auto; }
.totals th { font-weight: 400; padding: 0.6mm 1mm; }
.totals td, .tenders td { text-align: right; padding: 0.6mm 1mm; white-space: nowrap; }
.grand th, .grand td { font-weight: 700; font-size: 12pt; border-top: 0.4pt solid #111; padding-top: 1.2mm; }
.words { text-align: right; margin-top: 1mm; }
.tax-summary { margin-top: 5mm; font-size: 9pt; }
.tax-summary th, .tax-summary td { border: 0.2pt solid #888; padding: 1mm; }
.notes { margin-top: 4mm; font-size: 9pt; }
.tenders { width: 82mm; }
.tenders th { font-weight: 400; padding: 0.6mm 1mm; }
.paid { font-weight: 700; margin-top: 1mm; }
footer { margin-top: 8mm; text-align: center; font-size: 9pt; color: #333; }
```

`api/billing/templates/billing/v1/thermal.css`:

```css
/* Bill, 80 mm roll: 72 mm printable width, larger type, no tax-summary table (rates are on the
   tax lines). document.py replaces the page height with the measured length of the bill. */
@page { size: 80mm 297mm; margin: 4mm; }
html { font-size: 10.5pt; color: #000; }
body { margin: 0; line-height: 1.3; }
p { margin: 0; }
h1 { font-size: 14pt; margin: 0 0 1mm; }
h2.title { font-size: 12pt; text-align: center; margin: 3mm 0 1.5mm; }
h3 { font-size: 10.5pt; margin: 3mm 0 1mm; }
.composition { text-align: center; font-weight: 700; margin-bottom: 2mm; }
.seller { text-align: center; }
.logo { max-height: 14mm; max-width: 40mm; margin-bottom: 1.5mm; }
.legal-name { font-weight: 700; }
.note { margin-top: 1mm; }
.cancelled { text-align: center; font-weight: 700; font-size: 13pt; }
.watermark { position: absolute; top: 45mm; left: 0; right: 0; text-align: center; font-size: 26pt; font-weight: 700;
             color: rgba(0, 0, 0, 0.16); transform: rotate(-24deg); }
table { border-collapse: collapse; width: 100%; }
th { text-align: left; font-weight: 700; }
.meta th { font-weight: 400; padding-right: 2mm; white-space: nowrap; }
.lines { margin-top: 2mm; border-top: 0.5pt dashed #000; border-bottom: 0.5pt dashed #000; }
.lines th, .lines td { padding: 0.8mm 0.4mm; vertical-align: top; }
.serial { width: 5mm; }
.number { text-align: right; white-space: nowrap; padding-left: 1.5mm; }
.variant, .detail { font-size: 9pt; }
.totals { margin-top: 2mm; }
.totals th, .tenders th { font-weight: 400; padding: 0.4mm; }
.totals td, .tenders td { text-align: right; padding: 0.4mm; white-space: nowrap; }
.grand th, .grand td { font-weight: 700; font-size: 13pt; border-top: 0.5pt dashed #000; padding-top: 1mm; }
.words { margin-top: 1mm; font-size: 9pt; }
.notes { margin-top: 2mm; font-size: 9pt; }
.paid { font-weight: 700; margin-top: 1mm; }
footer { margin-top: 4mm; text-align: center; font-size: 9pt; }
```

`v1` is `service.TEMPLATE_VERSION` (Task 8 defines it, because `issue()` stamps it on the bill; `document.TEMPLATE_VERSION` is the same value, resolved lazily). A bill is rendered with the directory its own `template_version` names. A change to what a document says (a field, a label, a legal sentence) is a new directory `v2` and a new version number; `v1` stays, because bills issued under it are rendered with it for good. A change of spacing or type size may be made in place.

- [ ] **Step 9: `api/billing/document.py` and the image check**

`api/billing/document.py`:

```python
"""The bill as a PDF: one HTML template, two stylesheets (A4 and the 80 mm roll), WeasyPrint.

Nothing is stored. A document is rendered on demand from the rows written when the bill was
issued (service.load_bill): no current setting, menu name or profile is read, so an old bill
prints the same content for good, and a void one carries its watermark. What a document says is
fixed by TEMPLATE_VERSION: a change of wording or fields is a new directory under
templates/billing/ and a new version; bill.template_version says which one a bill uses.

Fonts come from files in fonts/ through @font-face, never from the machine. Rendering takes on
the order of a hundred milliseconds: call it outside any database transaction.

WeasyPrint is imported where it is used, not at the top: it loads Pango and HarfBuzz from the
system, and a machine without them must still be able to import this module, and so the API.
"""
import base64
import threading
from datetime import timezone as dt_timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from django.http import HttpResponse
from django.template import Context, Engine

TEMPLATES = ("A4", "THERMAL_80")
HERE = Path(__file__).resolve().parent
FONT_DIR = HERE / "fonts"
# Latin first: digits, punctuation and the rupee sign come from Noto Sans; each Indian script
# falls back, glyph by glyph, to its own family.
FONT_FAMILIES = ("NotoSans", "NotoSansDevanagari", "NotoSansBengali", "NotoSansGujarati", "NotoSansGurmukhi",
                 "NotoSansKannada", "NotoSansMalayalam", "NotoSansOriya", "NotoSansTamil", "NotoSansTelugu")
TITLES = {"TAX_INVOICE": "Tax Invoice", "BILL_OF_SUPPLY": "Bill of Supply", "BILL": "Bill"}
COMPOSITION_STATEMENT = "composition taxable person, not eligible to collect tax on supplies"
METHODS = {"CASH": "Cash", "CARD_OFFLINE": "Card", "UPI_OFFLINE": "UPI", "OTHER": "Other"}
LOGO_CACHE_SECONDS = 3600
LONG_PAGE_MM = 2500        # the first pass of the roll: long enough for any bill
PX_PER_MM = 96 / 25.4      # CSS pixels, the unit WeasyPrint reports positions in

_engine = Engine(dirs=[str(HERE / "templates")], autoescape=True)
# One render at a time per process: the font configuration below is shared between renders.
_render_lock = threading.Lock()

ONES = ("Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen "
        "Sixteen Seventeen Eighteen Nineteen").split()
TENS = "Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def _below_hundred(number):
    if number < 20:
        return ONES[number]
    return TENS[number // 10 - 2] + (f"-{ONES[number % 10]}" if number % 10 else "")


def _below_thousand(number):
    words = [f"{ONES[number // 100]} Hundred"] if number >= 100 else []
    if number % 100:
        words.append(_below_hundred(number % 100))
    return " ".join(words)


def _in_words(number):
    """A non-negative whole number in Indian numbering: crore, lakh, thousand, hundred."""
    if number == 0:
        return "Zero"
    words = []
    crore, number = divmod(number, 10_000_000)
    lakh, number = divmod(number, 100_000)
    thousand, number = divmod(number, 1000)
    if crore:
        words.append(f"{_in_words(crore)} Crore")
    if lakh:
        words.append(f"{_below_hundred(lakh)} Lakh")
    if thousand:
        words.append(f"{_below_hundred(thousand)} Thousand")
    if number:
        words.append(_below_thousand(number))
    return " ".join(words)


def amount_in_words(paise):
    """11670000 -> 'Rupees One Lakh Sixteen Thousand Seven Hundred Only'."""
    if type(paise) is not int or paise < 0:
        raise ValueError("an amount in words needs a non-negative int of paise")
    rupees, rest = divmod(paise, 100)
    tail = f" and Paise {_below_hundred(rest)}" if rest else ""
    return f"Rupees {_in_words(rupees)}{tail} Only"


def money(paise):
    """Two decimals with Indian digit grouping: 12345678 -> '1,23,456.78'."""
    sign, paise = ("-" if paise < 0 else ""), abs(paise)
    rupees, rest = divmod(paise, 100)
    digits = str(rupees)
    head, last3 = digits[:-3], digits[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return f"{sign}{','.join([*groups, last3])}.{rest:02d}"


def percent(basis_points):
    """250 -> '2.5', 900 -> '9', 25 -> '0.25'."""
    return f"{basis_points // 100}.{basis_points % 100:02d}".rstrip("0").rstrip(".")


def _when(moment, zone):
    return moment.astimezone(zone).strftime("%d %b %Y, %I:%M %p")


def _display_lines(lines):
    """The lines as printed. Identical lines (same item, variant, modifiers, SAC, rate and price,
    no line adjustment) are merged; the stored rows are not changed."""
    shown, merged = [], {}
    for line in lines:
        plain = line["line_discount_paise"] == 0 and line["complimentary_qty"] == 0
        key = (line["item_name"], line["variant_name"], line["modifiers_text"], line["hsn_sac"],
               line["tax_rate_bp"], line["unit_price_paise"])
        if plain and key in merged:
            merged[key]["quantity"] += line["quantity"]
            merged[key]["gross_paise"] += line["gross_paise"]
            continue
        complimentary = line["unit_price_paise"] * line["complimentary_qty"]
        entry = {
            "item_name": line["item_name"], "variant_name": line["variant_name"],
            "modifiers_text": line["modifiers_text"], "hsn_sac": line["hsn_sac"],
            "unit_price_paise": line["unit_price_paise"], "quantity": line["quantity"],
            "gross_paise": line["gross_paise"], "complimentary_qty": line["complimentary_qty"],
            "complimentary_paise": complimentary, "discount_paise": line["line_discount_paise"] - complimentary,
        }
        shown.append(entry)
        if plain:
            merged[key] = entry
    # Strings only: the template engine would run numbers through Django's localisation.
    return [{
        "serial": str(number), "item_name": entry["item_name"], "variant_name": entry["variant_name"],
        "modifiers_text": entry["modifiers_text"], "hsn_sac": entry["hsn_sac"], "quantity": str(entry["quantity"]),
        "unit_price": money(entry["unit_price_paise"]), "amount": money(entry["gross_paise"]),
        "complimentary_qty": str(entry["complimentary_qty"]) if entry["complimentary_qty"] else "",
        "complimentary": money(entry["complimentary_paise"]),
        "discount": money(entry["discount_paise"]) if entry["discount_paise"] else "",
    } for number, entry in enumerate(shown, start=1)]


def _tenders(payments, credit_note):
    """What the guest handed over: every payment that was not taken back, then any refund."""
    reversed_ids = {row["reverses_payment_id"] for row in payments if row["reverses_payment_id"]}
    shown = []
    for row in payments:
        if row["reverses_payment_id"] or row["id"] in reversed_ids:
            continue  # a mistake and its correction cancel out: neither is printed
        label = METHODS[row["method"]]
        if row["method"] == "OTHER":
            label, reference = row["reference"], ""
        else:
            reference = row["reference"]
        if row["credit_note_id"]:
            label = f"Refund ({label})"
        shown.append({"label": label, "amount": money(row["amount_paise"]), "reference": reference})
    return shown


def build_context(data, template="A4", logo=None):
    """Everything the template prints, as strings. data: what service.load_bill returns.
    logo: the logo's bytes, or None. Reads nothing else."""
    bill, snapshot = data["bill"], data["bill"]["seller_snapshot"]
    zone = ZoneInfo(data["timezone"])
    tax_invoice = bill["document_type"] == "TAX_INVOICE"
    state_tax = "UTGST" if bill["uses_utgst"] else "SGST"
    paid = sum(row["amount_paise"] for row in data["payments"])
    note = data["credit_note"]
    address = [snapshot["address_line1"], snapshot["address_line2"],
               f"{snapshot['city']}, {snapshot['state_name']} {snapshot['pincode']}"]
    registration = (f"GSTIN: {bill['seller_gstin']}" if bill["seller_gstin"]
                    else f"PAN: {snapshot['pan']}" if snapshot.get("pan") else "")
    bill_discount = next((row for row in data["adjustments"] if row["kind"] == "BILL_DISCOUNT"), None)
    discount_label = "Discount"
    if bill_discount and bill_discount["method"] == "PERCENT":
        discount_label = f"Discount ({percent(bill_discount['value_bp'])}%)"
    groups = [{
        "hsn_sac": group["hsn_sac"], "rate": percent(group["rate_bp"]), "half_rate": percent(group["rate_bp"] // 2),
        "taxable": money(group["taxable_paise"]), "cgst": money(group["cgst_paise"]),
        "state_tax": money(group["sgst_paise"] + group["utgst_paise"]),
        "total_tax": money(group["cgst_paise"] + group["sgst_paise"] + group["utgst_paise"]),
    } for group in data["groups"]]
    round_off = bill["round_off_paise"]
    return {
        "template": template, "thermal": template == "THERMAL_80", "tax_invoice": tax_invoice,
        "title": TITLES[bill["document_type"]],
        "composition_statement": COMPOSITION_STATEMENT if bill["document_type"] == "BILL_OF_SUPPLY" else "",
        "cancelled": bill["status"] == "VOID",
        "logo_uri": _data_uri(logo) if logo else "",
        "trade_name": bill["seller_trade_name"],
        "legal_name": bill["seller_legal_name"] if bill["seller_legal_name"] != bill["seller_trade_name"] else "",
        "address": [part for part in address if part],
        "contact": " · ".join(part for part in (snapshot.get("phone"), snapshot.get("email")) if part),
        "registration": registration, "fssai": bill["seller_fssai_number"],
        "certificates": [f"{entry['label']}: {entry['number']}" for entry in snapshot.get("certificates", [])],
        "bill_header": snapshot.get("bill_header", ""), "bill_footer": snapshot.get("bill_footer", ""),
        "number": bill["invoice_number"], "issued": _when(bill["issued_at"], zone),
        "table_label": bill["table_label"], "replaces": data["replaces_invoice_number"] or "",
        "place_of_supply": f"{snapshot['state_name']} ({bill['seller_state_code']})",
        "buyer": {"name": bill["buyer_name"] or "", "address": bill["buyer_address"] or "",
                  "gstin": bill["buyer_gstin"] or ""} if (bill["buyer_name"] or bill["buyer_gstin"]) else None,
        "lines": _display_lines(data["lines"]),
        "subtotal": money(bill["gross_paise"]),
        "line_discount": money(bill["line_discount_paise"]) if bill["line_discount_paise"] else "",
        "bill_discount": money(bill["bill_discount_paise"]) if bill["bill_discount_paise"] else "",
        "discount_label": discount_label,
        "service_charge": money(bill["service_charge_paise"]) if bill["service_charge_paise"] else "",
        "taxable": money(bill["taxable_paise"]), "state_tax_name": state_tax, "groups": groups,
        "round_off": (("+" if round_off > 0 else "") + money(round_off)) if round_off else "",
        "total": money(bill["total_paise"]), "total_words": amount_in_words(bill["total_paise"]),
        "inclusive": bill["prices_include_tax"],
        "tenders": _tenders(data["payments"], note),
        "due": money(bill["total_paise"] - paid) if bill["status"] == "ISSUED" and paid < bill["total_paise"] else "",
        "paid_at": _when(bill["paid_at"], zone) if bill["status"] == "PAID" else "",
        "credit_note": {
            "title": "Credit Note" if bill["seller_registration_type"] == "REGULAR" else "Refund Note",
            "number": note["credit_note_number"], "issued": _when(note["issued_at"], zone),
        } if note else None,
        "cashier": data["issued_by_name"],
    }


def _data_uri(content):
    if content.startswith(b"\x89PNG"):
        kind = "image/png"
    elif content.startswith(b"\xff\xd8"):
        kind = "image/jpeg"
    elif content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        kind = "image/webp"
    else:
        kind = "image/svg+xml"
    return f"data:{kind};base64,{base64.b64encode(content).decode('ascii')}"


@lru_cache(maxsize=1)
def _fetcher():
    """Font files and the embedded logo only: nothing is fetched over the network for a bill."""
    from weasyprint.urls import URLFetcher
    return URLFetcher(allowed_protocols=("file", "data"))


@lru_cache(maxsize=1)
def _fonts():
    """The font configuration and the @font-face rules, built once per process."""
    from weasyprint import CSS
    from weasyprint.text.fonts import FontConfiguration
    configuration = FontConfiguration()
    rules = []
    for family in FONT_FAMILIES:
        for weight, style in ((400, "Regular"), (700, "Bold")):
            path = FONT_DIR / f"{family}-{style}.ttf"
            if not path.is_file():
                raise RuntimeError(f"Bill font missing: {path}")
            rules.append(f'@font-face {{ font-family: "{family}"; font-weight: {weight}; src: url("{path.as_uri()}"); }}')
    families = ", ".join(f'"{family}"' for family in FONT_FAMILIES)
    rules.append(f"html {{ font-family: {families}; }}")
    return configuration, CSS(string="\n".join(rules), font_config=configuration, url_fetcher=_fetcher())


def __getattr__(name):
    """document.TEMPLATE_VERSION is service.TEMPLATE_VERSION: issue() stamps it on the bill, so it
    is defined once, there. Resolved on first use, because importing the service imports the whole
    API and render_data must work without it."""
    if name == "TEMPLATE_VERSION":
        from api.billing.service import TEMPLATE_VERSION
        return TEMPLATE_VERSION
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@lru_cache(maxsize=8)
def _stylesheet(version, template):
    from weasyprint import CSS
    name = "a4.css" if template == "A4" else "thermal.css"
    configuration, _ = _fonts()
    return CSS(filename=str(HERE / "templates" / "billing" / f"v{version}" / name),
               font_config=configuration, url_fetcher=_fetcher())


def render_data(data, template="A4", logo=None, *, uncompressed=False):
    """PDF bytes for a load_bill-shaped dict. Touches no database, cache or storage.
    uncompressed: leave the PDF's objects readable as text (render_check looks for font names)."""
    from weasyprint import CSS, HTML
    if template not in TEMPLATES:
        raise ValueError(f"unknown bill template {template!r}")
    version = data["bill"]["template_version"]
    markup = _engine.get_template(f"billing/v{version}/bill.html").render(Context(build_context(data, template, logo)))
    with _render_lock:
        configuration, faces = _fonts()
        sheets = [faces, _stylesheet(version, template)]
        html = HTML(string=markup, url_fetcher=_fetcher())
        if template == "THERMAL_80":
            # A roll has no page length: lay the bill out on one very long page, see where it
            # ends, and render again on a page exactly that long.
            long_page = CSS(string=f"@page {{ size: 80mm {LONG_PAGE_MM}mm; }}")
            draft = html.render(stylesheets=[*sheets, long_page], font_config=configuration)
            if len(draft.pages) == 1 and "bill-end" in draft.pages[0].anchors:
                end_px = draft.pages[0].anchors["bill-end"][1]
                height_mm = int(end_px / PX_PER_MM) + 6  # the bottom margin, rounded up
                sheets.append(CSS(string=f"@page {{ size: 80mm {height_mm}mm; }}"))
            else:  # longer than the long page: keep its pages rather than cut the bill
                sheets.append(long_page)
        return html.write_pdf(stylesheets=sheets, font_config=configuration, uncompressed_pdf=uncompressed)


def _logo(key):
    """The logo's bytes, kept for an hour (asset keys are never reused). None if it cannot be read:
    a bill is printed without its logo rather than not at all."""
    from django.core.cache import cache

    from api.storage import StorageError, get_storage

    if not key:
        return None
    cache_key = f"bill-logo:{key}"
    content = cache.get(cache_key)
    if content is None:
        try:
            content = get_storage().read(key)
        except StorageError:
            return None
        cache.set(cache_key, content, LOGO_CACHE_SECONDS)
    return content


def render(bill_id, template="A4"):
    """PDF bytes for a stored bill, void ones included. The caller has authorized the reader and
    set the tenant context. Call outside transaction.atomic()."""
    from api.billing import service
    from api.errors import DomainError

    data = service.load_bill(bill_id)
    if data is None:
        raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
    return render_data(data, template, _logo(data["bill"]["seller_snapshot"].get("logo_key")))


def pdf_response(pdf, invoice_number):
    """The response of every route that serves a bill. Never cached, never sent on as a referrer."""
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{invoice_number.replace("/", "-")}.pdf"'
    response["Cache-Control"] = "private, no-store"
    response["Referrer-Policy"] = "no-referrer"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def sample_data():
    """A canned bill in the shape of service.load_bill, with item names in three Indian scripts.
    For `python -m api.billing.render_check` (the image check in CI) and for nothing else."""
    from datetime import datetime
    issued = datetime(2026, 12, 2, 14, 15, tzinfo=dt_timezone.utc)
    line = {"hsn_sac": "996331", "tax_rate_bp": 500, "complimentary_qty": 0, "line_discount_paise": 0,
            "bill_discount_share_paise": 0, "variant_name": "Regular", "modifiers_text": ""}
    lines = [
        {**line, "line_no": 1, "item_name": "Paneer Tikka पनीर टिक्का", "unit_price_paise": 28900, "quantity": 2,
         "gross_paise": 57800, "net_paise": 57800},
        {**line, "line_no": 2, "item_name": "Sambar Vadai சாம்பார் வடை", "unit_price_paise": 24900, "quantity": 1,
         "gross_paise": 24900, "net_paise": 24900},
        {**line, "line_no": 3, "item_name": "Pesarattu పెసరట్టు", "unit_price_paise": 5500, "quantity": 3,
         "gross_paise": 16500, "net_paise": 16500},
        {**line, "line_no": 4, "item_name": "Sweet Lassi", "unit_price_paise": 11900, "quantity": 1,
         "gross_paise": 11900, "net_paise": 11900},
    ]
    bill = {
        "id": "00000000-0000-0000-0000-000000000001", "status": "PAID", "document_type": "TAX_INVOICE",
        "invoice_number": "INV/2627/000001", "table_label": "T1", "issued_at": issued, "paid_at": issued,
        "seller_registration_type": "REGULAR", "seller_legal_name": "Sample Foods Private Limited",
        "seller_trade_name": "Sample Kitchen", "seller_gstin": "29ABCDE1234F1ZW",
        "seller_fssai_number": "12345678901234", "seller_state_code": "29", "uses_utgst": False,
        "seller_snapshot": {"address_line1": "12 MG Road", "address_line2": "", "city": "Bengaluru",
                            "state_name": "Karnataka", "pincode": "560001", "phone": "", "email": "", "pan": None,
                            "certificates": [], "bill_header": "", "bill_footer": "Thank you", "logo_key": None,
                            "profile_version": 1},
        "buyer_name": None, "buyer_gstin": None, "buyer_address": None,
        "prices_include_tax": False, "round_to_rupee": True, "calc_version": 1, "template_version": 1,
        "gross_paise": 111100, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 111100,
        "service_charge_paise": 0, "taxable_paise": 111100, "cgst_paise": 2778, "sgst_paise": 2778,
        "utgst_paise": 0, "round_off_paise": 44, "total_paise": 116700,
    }
    group = {"rate_bp": 500, "hsn_sac": "996331", "base_paise": 111100, "service_charge_share_paise": 0,
             "taxable_paise": 111100, "cgst_paise": 2778, "sgst_paise": 2778, "utgst_paise": 0}
    payment = {"id": "p1", "method": "CASH", "amount_paise": 116700, "reference": "", "reverses_payment_id": None,
               "credit_note_id": None}
    return {"bill": bill, "lines": lines, "groups": [group], "adjustments": [], "payments": [payment],
            "credit_note": None, "replaces_invoice_number": None, "timezone": "Asia/Kolkata",
            "issued_by_name": "Asha"}
```

`api/billing/render_check.py`:

```python
"""Render the canned sample bill in both templates and check the result, without a database.

    python -m api.billing.render_check [directory to keep the two PDFs in]

Run in the built image (CI does): it fails if a system library, a font file or a template is
missing there. Exit status 0 means both PDFs were made and every bundled script was used.
"""
import re
import sys
from pathlib import Path

from api.billing import document

# One family per script in the sample: Latin, Devanagari, Tamil and Telugu.
EXPECTED_FAMILIES = {"NotoSans", "NotoSansDevanagari", "NotoSansTamil", "NotoSansTelugu"}
FONT_NAME = re.compile(rb"/BaseFont ?/(?:[A-Z]{6}\+)?([A-Za-z0-9-]+)")


def main(arguments):
    keep = Path(arguments[0]) if arguments else None
    for template in document.TEMPLATES:
        pdf = document.render_data(document.sample_data(), template, uncompressed=True)
        if not pdf.startswith(b"%PDF") or len(pdf) < 10_000:
            print(f"{template}: not a PDF ({len(pdf)} bytes)", file=sys.stderr)
            return 1
        families = {name.decode().split("-")[0] for name in FONT_NAME.findall(pdf)}
        if not EXPECTED_FAMILIES <= families or not all(name.startswith("NotoSans") for name in families):
            # A family that is not ours means a glyph came from a font of the machine: a bundled
            # font file is missing or was not picked up.
            print(f"{template}: fonts used: {sorted(families)}; expected {sorted(EXPECTED_FAMILIES)}", file=sys.stderr)
            return 1
        if keep:
            keep.mkdir(parents=True, exist_ok=True)
            (keep / f"sample-{template}.pdf").write_bytes(pdf)
        print(f"{template}: {len(pdf)} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
```

Things in `document.py` that are easy to get wrong:

- The context holds strings only. Django's template engine passes numbers through localisation, which needs configured settings; `render_data` must work without them (the image check runs with none).
- `service` and `storage` are imported inside `render` and `_logo`: `api.billing.service` pulls in the whole API, which needs settings, and `render_data` must not.
- `position: fixed` repeats the A4 watermark on every page of a long bill; on the roll it is `absolute`, once.
- `TEMPLATE_VERSION` is not defined here a second time: the module's `__getattr__` hands out `service.TEMPLATE_VERSION` on first use.
- `sample_data()` must stay consistent with worked example A of the design (taxable 1,111.00, each half 27.78, total 1,167.00): `tests/test_bill_document.py` asserts those figures.

- [ ] **Step 10: The staff route**

In `api/billing/views.py`, make sure the module imports these (add what is missing to the existing import lines; do not import them twice):

```python
from api.billing import document
from api.db import one
from api.errors import DomainError
from api.security import limits
from api.security.policy import staff_route
```

and append:

```python
def _template(request, outlet_id):
    """The template a PDF route renders: ?template=, or the outlet's default. A printing
    preference, not content: both templates print the same stored fields."""
    wanted = request.query_params.get("template") or one(
        "SELECT default_bill_template FROM outlet_billing_settings WHERE outlet_id = %s",
        [outlet_id])["default_bill_template"]
    if wanted not in document.TEMPLATES:
        raise DomainError("INVALID_TEMPLATE", "Choose the A4 or the THERMAL_80 template.", 422)
    return wanted


@staff_route(["GET"], entity="bill", pdf=True)
def bill_pdf(request, principal, target, bill_id):
    """The bill as a PDF, for every staff role of the outlet. Void bills too: they print CANCELLED."""
    # A GET: the decorator's limit counts writes only, so this one is counted here. Looked up on
    # the module at call time, so a test can replace it.
    limits.BILL_PDF_STAFF.hit(principal.id)
    template = _template(request, target.outlet_id)
    number = one("SELECT invoice_number FROM bill WHERE id = %s", [bill_id])["invoice_number"]
    return document.pdf_response(document.render(bill_id, template), number)
```

The view opens no transaction, so the render runs outside one. Task 13 uses `_template` for the guest and shared-link routes.

In `dinebridge/urls.py`, add below the line for `api/v1/staff/bills/<uuid:bill_id>`:

```python
    path("api/v1/staff/bills/<uuid:bill_id>/pdf", billing_views.bill_pdf),
```

(`billing_views` is the name under which Task 6 imported `api.billing.views`; if that import uses another name, use it.)

- [ ] **Step 11: `Dockerfile`**

Insert between the `WORKDIR /app` line and the `COPY requirements.txt` line:

```dockerfile
# Bill PDFs (api/billing/document.py): WeasyPrint lays text out with Pango and HarfBuzz. The fonts
# themselves are files in api/billing/fonts, not packages.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fontconfig \
    && rm -rf /var/lib/apt/lists/*

```

Nothing else changes: the fonts and templates are under `api/`, which is already copied (`.dockerignore` excludes neither). The layer sits above `requirements.txt`, so a change of Python dependencies does not repeat the apt step. The three packages bring GLib, HarfBuzz, FreeType, FriBidi and libfontconfig with them; `fontconfig` adds the configuration files Pango's font map expects. `api`, `worker` and `ops` share this one image tag: rebuild with a plain `docker compose build`.

Image size. Today's image is 464 MB (`docker image ls dinebridge-app`). Expect roughly 55 MB more: about 25 MB for the apt layer, about 28 MB of Python packages (fontTools alone is 21 MB, Pyphen 6 MB) and 4 MB of fonts. Measure after the build with `docker image ls dinebridge-app` and `docker history dinebridge-app | head -8`, and put the measured figure in the pull request.

Unverified: the image was not built for this plan. The four package names were confirmed to exist in Debian 13 "trixie" (the base of `python:3.14-slim`; Pango 1.56.3, HarfBuzz 10.2.0) and in Ubuntu 24.04 (Pango 1.52.1, HarfBuzz 8.3.0), and the libraries WeasyPrint 70 opens (`libgobject-2.0`, `libpango-1.0`, `libharfbuzz`, `libharfbuzz-subset`, `libfontconfig`, `libpangoft2-1.0`) are all in them or their dependencies. The first proof is the image check below; if it fails with `cannot load library`, the name in the message says which package is missing.

- [ ] **Step 12: `.github/workflows/ci.yml`**

In the `api` job, insert before `- run: uv sync`:

```yaml
      - name: System libraries for bill PDFs (the same packages as the Dockerfile)
        run: |
          sudo apt-get update
          sudo apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fontconfig
```

and add this job after the `api` job (same indentation as `api:`):

```yaml
  image:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Build the application image
        run: docker build -t dinebridge-app:ci .
      - name: Render a bill inside the image
        run: |
          mkdir -p bill-samples && chmod 777 bill-samples
          docker run --rm -v "$PWD/bill-samples:/samples" dinebridge-app:ci python -m api.billing.render_check /samples
      - uses: actions/upload-artifact@v4
        with:
          name: bill-samples
          path: bill-samples/
```

The pytest run proves the document on the runner's libraries; the `image` job proves the libraries, fonts and templates are in the image that is deployed, and keeps the two sample PDFs as an artifact to look at. `render_check` needs no database and no settings: it exits non-zero if a library fails to load, a font file is missing, or a glyph was drawn with a font that is not bundled.

Unverified: neither job was run. In the first run check that the `image` job prints `A4: … bytes` and `THERMAL_80: … bytes`, and open both artifacts.

- [ ] **Step 13: Run, and look at the result**

Run: `uv run pytest tests/test_bill_document.py tests/test_storage.py tests/test_route_isolation.py -q`
Expected: `51 passed` (41 in `test_bill_document.py`, 9 in `test_storage.py`, the route sweep).

Unverified: the 32 tests of `test_bill_document.py` that take no fixture (everything above "real bills, through the staff route", and `test_the_logo_is_read_through_storage…`) were executed for this plan against this `document.py`, these templates and these font files, and passed; so were `render_check`, the storage reads and the negotiation change (the last against a stand-alone DRF view). The nine tests that issue real bills were not run: they depend on Tasks 3 to 10. If one of them fails on a figure, recompute it from the arithmetic under Step 4 before touching the assertion; if one fails on a field label, compare with the passing canned tests, which print the same template.

Run: `uv run python -m api.billing.render_check /tmp/bill-samples`
Expected: two lines, `A4: … bytes` and `THERMAL_80: … bytes`. Open both PDFs and check by eye, once: the Hindi, Tamil and Telugu item names are joined-up words (no boxes, no dotted circles), the ₹ sign is there, the roll is one narrow page that ends just under "Billed by", and nothing overlaps.

Run: `uv run pytest -q`
Expected: every test passes.

- [ ] **Step 14: Commit**

```bash
git add pyproject.toml uv.lock requirements.txt Dockerfile .github/workflows/ci.yml api/storage.py api/security/policy.py api/billing/document.py api/billing/render_check.py api/billing/templates api/billing/fonts api/billing/views.py dinebridge/urls.py tests/test_bill_document.py tests/test_storage.py tests/test_route_isolation.py
git commit -m "feat(billing): the bill as a PDF, A4 and 80 mm, with bundled fonts"
```

---

### Task 13: The guest's bill and shared links

Three readers outside the staff portal: the guest at the table (estimate, then the bill and its PDF), the same guest after the visit has closed, and anyone who holds a link a member of staff made for one bill.

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| A guest sees the table's estimate, then the issued bill, and still the paid bill after the visit has closed and their access was revoked; an estimate has no PDF | `test_a_guest_sees_the_estimate_then_the_bill_and_still_after_the_table_has_closed` |
| A guest never reads a void bill, a void or credit reason, a tip or a staff ID; another table's phone, another tenant's phone, and a phone that scans after the visit closed see nothing; a phone of an earlier visit keeps seeing only its own visit's bill | `test_a_guest_never_sees_a_void_bill_a_reason_or_another_visits_bill` |
| In `EXTERNAL` mode a guest gets no estimate (the app keeps today's subtotal) | `test_an_outlet_that_bills_elsewhere_shows_guests_no_estimate` |
| 10 downloads a minute per phone | `test_guest_downloads_are_limited_per_phone` |
| A share link: created by the till only, for a bill of the caller's own tenant; the token is 32 random bytes and only its SHA-256 is stored; it opens the PDF with no cookie; `Cache-Control: private, no-store` and `Referrer-Policy: no-referrer`; unknown, malformed, expired and revoked tokens are the same 404; revoking is audited | `test_a_share_link_opens_one_bill_until_it_expires_or_is_revoked` |
| 30 requests a minute per client address; the token is in no log line, whatever the formatter | `test_shared_links_are_limited_per_address_and_never_logged` |
| Guests are told that the bill changed (`bill.issued`, `bill.voided`, `bill.paid`, `visit.adjustments_changed`) as type and ID only, and nothing about payments, tips or credit notes | `test_guests_hear_that_the_bill_changed_and_nothing_about_money_or_tips` |
| Another tenant's bill: 403 on creating and revoking links | the route sweep (count 79) |

**Which visit is "the guest's".** Phase 3's `services.guest_visit` finds the visit in progress at the access's table with the access's generation number. A bill outlives that: `service.guest_visit` matches the same table and generation but also a `CLOSED` visit, and the two routes are declared with `allow_revoked_for=("GET",)`. A later visit of the table has another generation number and can never match; neither can a visit that was moved away, because moving a visit moves its accesses with it (migration 020).

Settled while writing this plan (the spec is updated): revoking is `DELETE /staff/bills/{bill_id}/share-links`, which revokes every live link of the bill; the spec named the audit action but no route.

**Files:**
- Create: `api/billing/links.py`, `tests/test_guest_bill.py`
- Modify: `api/billing/service.py`, `api/billing/views.py`, `api/streams.py`, `api/logs.py`, `dinebridge/urls.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_guest_bill.py`:

```python
"""What a guest sees of a bill, and the link that opens one bill for whoever holds it."""
import hashlib
import io
import logging

from django.test import Client
from pypdf import PdfReader

from api import logs, streams
from api.billing import service
from api.db import execute, one
from tests import billing
from tests.factory import make_table, member, post, scan, set_ctx

TOTAL = billing.BASE["total_paise"]
NAVIGATION = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"   # what a browser tab sends


def text_of(response):
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf", response.content[:200]
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(response.content)).pages)


def guest_at(r, qr_raw=None):
    client = Client()
    scan(client, r, qr_raw)
    return client


def test_a_guest_sees_the_estimate_then_the_bill_and_still_after_the_table_has_closed(alpha):
    billing.enable_billing(alpha)
    order = billing.served_visit(alpha)
    guest = guest_at(alpha)   # a second phone at the table: it never ordered, and sees the table's bill
    before = guest.get("/api/v1/bill").json()
    assert (before["mode"], before["table_label"], before["visit_status"], before["bill"]) == (
        "DINEBRIDGE", "T1", "CHECKOUT", None)
    assert before["estimate"]["total_paise"] == TOTAL and before["estimate"]["lines"][0]["item_name"] == "Biryani"
    assert guest.get("/api/v1/bill/pdf").status_code == 404     # an estimate is not a document

    bill_id = billing.issue(alpha, order["visit_id"])
    number = one("SELECT invoice_number FROM bill WHERE id = %s", [bill_id])["invoice_number"]
    issued = guest.get("/api/v1/bill").json()
    assert issued["estimate"] is None
    assert (issued["bill"]["invoice_number"], issued["bill"]["status"], issued["bill"]["due_paise"]) == (
        number, "ISSUED", TOTAL)
    assert "void_reason" not in issued["bill"] and "tips" not in issued
    assert issued["bill"]["invoice_number"] in text_of(guest.get("/api/v1/bill/pdf", HTTP_ACCEPT=NAVIGATION))

    billing.pay(alpha, bill_id)   # the visit closes and every phone at the table is signed out
    assert guest.get("/api/v1/table").status_code == 401
    after = guest.get("/api/v1/bill")
    assert after.status_code == 200
    assert (after.json()["visit_status"], after.json()["bill"]["status"], after.json()["bill"]["paid_paise"]) == (
        "CLOSED", "PAID", TOTAL)
    assert "PAID" in text_of(guest.get("/api/v1/bill/pdf?template=A4"))
    assert guest.get("/api/v1/bill/pdf?template=LETTER").status_code == 422
    assert Client().get("/api/v1/bill").status_code == 401       # no access cookie at all


def test_a_guest_never_sees_a_void_bill_a_reason_or_another_visits_bill(alpha, beta):
    billing.enable_billing(alpha)
    billing.enable_billing(beta)
    second_table, second_qr = make_table(alpha, "T2")
    order, bill_id = billing.billed_visit(alpha)
    here, next_table, other_restaurant = guest_at(alpha), guest_at(alpha, second_qr), guest_at(beta)
    for stranger in (next_table, other_restaurant):
        body = stranger.get("/api/v1/bill").json()
        assert (body["visit_status"], body["estimate"], body["bill"]) == (None, None, None)
        assert stranger.get("/api/v1/bill/pdf").status_code == 404
    # Voided: the guest is back to an estimate and reads nothing of the void bill.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    service.void_bill(bill_id, alpha.owner_id, "Wrong table charged")
    body = here.get("/api/v1/bill").json()
    assert body["bill"] is None and body["estimate"]["total_paise"] == TOTAL
    assert "Wrong table" not in here.get("/api/v1/bill").content.decode()
    # Reissued and paid. A phone that scans the table afterwards belongs to the next visit: nothing.
    paid = billing.issue(alpha, order["visit_id"])
    billing.pay(alpha, paid)
    latecomer = guest_at(alpha)
    assert latecomer.get("/api/v1/bill").json()["bill"] is None
    assert latecomer.get("/api/v1/bill/pdf").status_code == 404
    # The next visit gets its own bill; the first visit's phone keeps seeing only its own.
    next_order, next_bill = billing.billed_visit(alpha, key="next-visit")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    numbers = {row: one("SELECT invoice_number FROM bill WHERE id = %s", [row])["invoice_number"]
               for row in (paid, next_bill)}
    assert here.get("/api/v1/bill").json()["bill"]["invoice_number"] == numbers[paid]
    assert latecomer.get("/api/v1/bill").json()["bill"]["invoice_number"] == numbers[next_bill]


def test_an_outlet_that_bills_elsewhere_shows_guests_no_estimate(alpha):
    billing.served_visit(alpha)
    body = guest_at(alpha).get("/api/v1/bill").json()
    assert (body["mode"], body["visit_status"], body["estimate"], body["bill"]) == ("EXTERNAL", "CHECKOUT", None, None)


def test_guest_downloads_are_limited_per_phone(alpha, frozen_limit_clock):
    billing.enable_billing(alpha)
    billing.billed_visit(alpha)
    guest = guest_at(alpha)
    assert [guest.get("/api/v1/bill/pdf").status_code for _ in range(11)] == [200] * 10 + [429]
    assert guest.get("/api/v1/bill").status_code == 200          # reading the bill is not a download


def link_for(client, bill_id):
    return post(client, f"/api/v1/staff/bills/{bill_id}/share-links", {})


def path_of(url):
    return url[url.index("/api/v1/shared-bills/"):]


def test_a_share_link_opens_one_bill_until_it_expires_or_is_revoked(alpha, beta):
    billing.enable_billing(alpha)
    billing.enable_billing(beta)
    order, bill_id = billing.billed_visit(alpha)
    _, other_bill = billing.billed_visit(beta)
    _, cashier = member(alpha, "CASHIER", "kiran")
    assert link_for(member(alpha, "WAITER", "ravi")[1], bill_id).status_code == 403
    assert link_for(cashier, other_bill).status_code == 403      # another tenant's bill
    created = link_for(cashier, bill_id)
    assert created.status_code == 201, created.content
    path = path_of(created.json()["url"])
    token = path.rsplit("/", 1)[1]
    assert len(token) >= 43                                      # 32 random bytes, URL-safe
    set_ctx(alpha.tenant_id, alpha.owner_id)
    stored = one("SELECT token_hash, expires_at - created_at AS life FROM bill_share_link")
    assert bytes(stored["token_hash"]) == hashlib.sha256(token.encode()).digest() and stored["life"].days == 30
    assert token not in str(one("SELECT after_state FROM audit_event WHERE action = 'bill.share_link_created'"))
    number = one("SELECT invoice_number FROM bill WHERE id = %s", [bill_id])["invoice_number"]

    anyone = Client()   # no cookie of any kind
    opened = anyone.get(path, HTTP_ACCEPT=NAVIGATION)
    assert number in text_of(opened)
    assert (opened["Cache-Control"], opened["Referrer-Policy"]) == ("private, no-store", "no-referrer")
    assert anyone.get(f"{path}?template=THERMAL_80").status_code == 200
    # Every wrong token looks the same: 404, no detail.
    missing = anyone.get("/api/v1/shared-bills/" + "x" * 43)
    assert (missing.status_code, missing.json()) == (404, {"code": "NOT_FOUND", "message": "Not found."})
    assert anyone.get("/api/v1/shared-bills/café").json() == missing.json()
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("""INSERT INTO bill_share_link(tenant_id, outlet_id, bill_id, token_hash, created_by_id, created_at, expires_at)
               VALUES (%s, %s, %s, sha256('expired-token-expired-token-expired-token-1'::bytea), %s,
                       now() - interval '31 days', now() - interval '1 day')""",
            [alpha.tenant_id, alpha.outlet_id, bill_id, alpha.owner_id])
    assert anyone.get("/api/v1/shared-bills/expired-token-expired-token-expired-token-1").json() == missing.json()
    revoked = cashier.delete(f"/api/v1/staff/bills/{bill_id}/share-links")
    assert (revoked.status_code, revoked.json()) == (200, {"revoked": 1})   # the expired one was already dead
    assert anyone.get(path).json() == missing.json()
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'bill.share_link_revoked'")["n"] == 1


def test_shared_links_are_limited_per_address_and_never_logged(alpha, caplog, frozen_limit_clock):
    token = "S3cret-Share_Token" * 3
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    anyone = Client()
    statuses = [anyone.get(f"/api/v1/shared-bills/{token}").status_code for _ in range(31)]
    assert statuses == [404] * 30 + [429]
    assert any(record.name == "django.request" for record in caplog.records)
    for record in caplog.records:
        for line in (logs.JsonFormatter().format(record), logs.TextFormatter("%(levelname)s %(name)s %(message)s").format(record)):
            assert token not in line, line
    access = [record for record in caplog.records if record.name == "dinebridge.access"]
    assert access and access[0].route == "api/v1/shared-bills/<str:token>"
    assert logs.redact(f"GET /api/v1/shared-bills/{token}?template=A4") == "GET /api/v1/shared-bills/[redacted]?template=A4"
    assert logs.redact(f"/q/{token}") == "/q/[redacted]"


def test_guests_hear_that_the_bill_changed_and_nothing_about_money_or_tips():
    visit = "0b8f5a3e-0000-4000-8000-000000000001"

    def frame(event_type):
        return streams.guest_frame({"id": 7, "type": event_type, "visit_id": visit, "payload": {"total_paise": 1}}, visit)

    for event_type in ("bill.issued", "bill.voided", "bill.paid", "visit.adjustments_changed", "visit.closed"):
        assert frame(event_type) == f'id: 7\ndata: {{"id":7,"type":"{event_type}"}}\n\n', event_type
    for event_type in ("payment.recorded", "payment.reversed", "tip.recorded", "credit_note.issued"):
        assert frame(event_type) is None, event_type
```

In `tests/test_route_isolation.py`, change the count to `assert checked == 79`.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_guest_bill.py tests/test_route_isolation.py -q`
Expected: the tests fail with 404 on `/api/v1/bill`, `/api/v1/shared-bills/…` and `/share-links`; the stream test fails because the four event types are not forwarded; the sweep fails with `assert 77 == 79`.

- [ ] **Step 3: The guest's side of the service**

Append to `api/billing/service.py`:

```python
# --- what a guest sees -------------------------------------------------------------------------

def guest_visit(access):
    """The visit a guest's bill belongs to: the visit of their table for the generation they
    scanned, in progress or closed (services.guest_visit knows only visits in progress). Another
    table's visit can never match, nor an earlier or later visit of this table."""
    return one("""SELECT id, tenant_id, outlet_id, status FROM dining_visit
                  WHERE table_id = %s AND visit_number = %s AND status IN ('OPEN','CHECKOUT','CLOSED')""",
               [access["table_id"], access["expected_visit_number"]])


def guest_bill(access):
    """The table's estimate before a bill is issued, the bill afterwards (the `GuestBill` type).
    The bill belongs to the table: every phone at it sees every line. Never a void bill, a reason,
    a tip or anything about staff."""
    settings = one("SELECT billing_mode FROM outlet_billing_settings WHERE outlet_id = %s", [access["outlet_id"]])
    table = one("SELECT label FROM dining_table WHERE id = %s", [access["table_id"]])
    visit = guest_visit(access)
    body = {"mode": settings["billing_mode"], "table_label": table["label"] if table else "",
            "visit_status": visit["status"] if visit else None, "estimate": None, "bill": None}
    if not visit:
        return body
    current = guard.bill_in_force(visit["id"])
    if current:
        body["bill"] = bill_json(load_bill(current["id"]))
    elif settings["billing_mode"] == "DINEBRIDGE" and visit["status"] != "CLOSED":
        draft = draft_of(visit)
        body["estimate"] = figures_json(draft) if draft.figures else None
    return body


def guest_bill_in_force(access):
    """The bill a guest may download: {id, status, invoice_number}, or None."""
    visit = guest_visit(access)
    return guard.bill_in_force(visit["id"]) if visit else None
```

- [ ] **Step 4: Share links**

`api/billing/links.py`:

```python
"""Links that open one bill's PDF without signing in: for the guest who asks for a copy.

The token is 32 random bytes, shown once to the member of staff who creates the link; only its
SHA-256 is stored. A link expires after the outlet's share_link_days and can be revoked. The token
is a secret in a URL, so api/logs.py hides whatever follows /shared-bills/ in every log line.
"""
import hashlib
import secrets

from django.conf import settings
from django.db import transaction

from api.db import execute, one
from api.errors import DomainError
from api.security.context import TenantContext
from api.services import audit


def _hash(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def create(bill_id, actor_id, request):
    """A new link for a bill. Returns {"url", "expires_at"}; the URL is never shown again."""
    token = secrets.token_urlsafe(32)
    with transaction.atomic():
        bill = one("SELECT id, tenant_id, outlet_id, status FROM bill WHERE id = %s", [bill_id])
        if not bill:
            raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
        link = one(
            """INSERT INTO bill_share_link(tenant_id, outlet_id, bill_id, token_hash, created_by_id, expires_at)
               SELECT %s, %s, %s, %s, %s, now() + make_interval(days => s.share_link_days)
               FROM outlet_billing_settings s WHERE s.outlet_id = %s RETURNING id, expires_at""",
            [bill["tenant_id"], bill["outlet_id"], bill_id, _hash(token), actor_id, bill["outlet_id"]])
        audit(bill["tenant_id"], bill["outlet_id"], actor_id, "bill.share_link_created", "bill", bill_id,
              after={"link_id": str(link["id"]), "expires_at": link["expires_at"].isoformat()})
    base = (settings.QR_PUBLIC_BASE_URL or request.build_absolute_uri("/")).rstrip("/")
    return {"url": f"{base}/api/v1/shared-bills/{token}", "expires_at": link["expires_at"]}


def revoke_all(bill_id, actor_id):
    """Revoke every link of a bill that still works. Returns how many."""
    with transaction.atomic():
        bill = one("SELECT tenant_id, outlet_id FROM bill WHERE id = %s", [bill_id])
        if not bill:
            raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
        revoked = execute("""UPDATE bill_share_link SET revoked_at = now()
                             WHERE bill_id = %s AND revoked_at IS NULL AND expires_at > now()""", [bill_id])
        if revoked:
            audit(bill["tenant_id"], bill["outlet_id"], actor_id, "bill.share_link_revoked", "bill", bill_id,
                  after={"links": revoked})
    return revoked


def resolve(token):
    """The bill a token opens, with the tenant context set for reading it; None for a token that is
    unknown, expired, revoked or not even well formed. The caller answers every None the same way."""
    try:
        token_hash = _hash(token)
    except UnicodeEncodeError:
        return None
    found = one("SELECT tenant_id, bill_id FROM resolve_bill_share(%s)", [token_hash])
    if not found:
        return None
    TenantContext.set(tenant_id=found["tenant_id"])
    return found["bill_id"]
```

- [ ] **Step 5: Routes**

In `api/billing/views.py`, add `links` to `from api.billing import …`, and `guest_route` and `public_route` to the import from `api.security.policy`, so that the two lines read:

```python
from api.billing import config, document, links, service
from api.security.policy import MANAGERS, AccessPolicy, guest_route, public_route, staff_route
```

(`document`, `one` and `DomainError` were imported in Task 12.) Append:

```python
@staff_route(["POST", "DELETE"], entity="bill", roles=TILL, limit=limits.BILL_WRITE)
def bill_share_links(request, principal, target, bill_id):
    """POST: a new link (its URL is shown once). DELETE: revoke every link of the bill."""
    if request.method == "DELETE":
        return Response({"revoked": links.revoke_all(bill_id, principal.id)})
    return Response(links.create(bill_id, principal.id, request), status=201)


# allow_revoked_for: a guest can still open the paid bill after the visit has closed and signed
# their phone out, until the access cookie itself expires.
@guest_route(["GET"], allow_revoked_for=("GET",))
def guest_bill(request, principal):
    return Response(service.guest_bill(principal.access))


@guest_route(["GET"], allow_revoked_for=("GET",), pdf=True)
def guest_bill_pdf(request, principal):
    limits.BILL_PDF_GUEST.hit(principal.id)
    bill = service.guest_bill_in_force(principal.access)
    if not bill:
        raise DomainError("BILL_NOT_FOUND", "There is no bill for this table yet.", 404)
    template = _template(request, principal.access["outlet_id"])
    return document.pdf_response(document.render(bill["id"], template), bill["invoice_number"])


@public_route(["GET"], limit=limits.BILL_SHARE, pdf=True)
def shared_bill(request, token):
    """One bill, for whoever holds the link. Unknown, expired and revoked tokens look the same."""
    bill_id = links.resolve(token)
    bill = one("SELECT outlet_id, invoice_number FROM bill WHERE id = %s", [bill_id]) if bill_id else None
    if not bill:
        raise DomainError("NOT_FOUND", "Not found.", 404)
    return document.pdf_response(document.render(bill_id, _template(request, bill["outlet_id"])), bill["invoice_number"])
```

In `dinebridge/urls.py`, add below the line for `api/v1/table`:

```python
    path("api/v1/bill", billing_views.guest_bill),
    path("api/v1/bill/pdf", billing_views.guest_bill_pdf),
    path("api/v1/shared-bills/<str:token>", billing_views.shared_bill),
```

and append to `urlpatterns`:

```python
    path("api/v1/staff/bills/<uuid:bill_id>/share-links", billing_views.bill_share_links),
```

- [ ] **Step 6: The guest stream's allow-list**

In `api/streams.py`, add one line to `GUEST_VISIT_EVENTS`, before its closing `})`:

```python
    "bill.issued", "bill.voided", "bill.paid", "visit.adjustments_changed",
```

Nothing else changes: a guest frame carries the event's ID and type and never its payload, and `outlet.legal_profile_updated` and `outlet.billing_settings_updated` already reach guests as `menu.changed` through the `outlet.` prefix, which makes the app refetch the public config.

- [ ] **Step 7: The token never reaches a log**

In `api/logs.py`:

1. In the module docstring, replace the sentence `No line may contain a table token: /q/<token> is the permanent secret of a table.` with `No line may contain a table token (/q/<token> is the permanent secret of a table) or a bill's share token (/api/v1/shared-bills/<token> opens a bill without signing in).`
2. Replace the `_QR_PATH` line and the two comment lines above it with:

```python
# Applied to text before it is JSON-encoded. A path is logged percent-decoded, so a token can hold
# any character; _safe() below covers the ones this pattern stops at.
_QR_PATH = re.compile(r"(/q/|/shared-bills/)[^\s?#]+")
# Paths whose last segment is a secret: the table token, and the token of a shared bill.
_SECRET_PREFIXES = ("/q/", "/api/v1/shared-bills/")
```

3. Replace the body of `_safe` with:

```python
def _safe(record, text):
    """redact(), and first the exact path of the request a django.request record is about."""
    path = getattr(getattr(record, "request", None), "path", None)
    prefix = next((entry for entry in _SECRET_PREFIXES if isinstance(path, str) and path.startswith(entry)), None)
    if prefix:
        # Django writes the path with unicode_escape applied.
        for form in (path, path.encode("unicode_escape").decode("ascii")):
            text = text.replace(form, f"{prefix}[redacted]")
    return redact(text)
```

The access line already records the URL pattern (`api/v1/shared-bills/<str:token>`), never the path; Sentry events go through `redact` too.

- [ ] **Step 8: Run**

Run: `uv run pytest tests/test_guest_bill.py tests/test_route_isolation.py tests/test_logs.py tests/test_streams.py tests/test_stream_routes.py -q`
Expected: every test passes (`tests/test_guest_bill.py`: 7 passed; the sweep checks 79; the existing log tests still pass with the wider pattern).

Run: `uv run pytest -q`
Expected: every test passes.

Checked while writing this plan: the Python compiles and passes `pyflakes`; every SQL string parses; the guest's visit lookup was run through `EXPLAIN`. **Unverified:** nothing here has run. The PDF assertions depend on Task 12: they look for the invoice number and the word `PAID` in the extracted text.

- [ ] **Step 9: Commit**

```bash
git add api/billing/links.py api/billing/service.py api/billing/views.py api/streams.py api/logs.py \
        dinebridge/urls.py tests/test_guest_bill.py tests/test_route_isolation.py
git commit -m "feat(billing): the guest's estimate and bill, and expiring, revocable links to one bill's PDF"
```

---

### Task 14: The integrity command, the daily report and CI

The database refuses inconsistent bills at commit. This task adds the checks that look back over everything already stored, and the three places they run: by hand and at every deploy (through `ops`), once a day (the `backup` service), and in CI.

| Check | What it covers | Where it runs |
|---|---|---|
| `SELECT * FROM billing_integrity_report()` | C1 to C11 for every bill; S1 number series without gap or duplicate; S2 one bill in force per visit, closed visits paid or attested; S3 bill state and visit state agree; S4 tip shares | the `backup` service after each dump; `db/tests/002_billing_integrity.sql`; the command below |
| `manage.py check_billing_integrity` | the report, plus for every bill its content hash and its figures recomputed by `tax.compute` at its `calc_version` | `ops` at every deploy (Task 21); CI, against the database the test suite wrote |
| `db/tests/002_billing_integrity.sql` | builds a bill by SQL as the owner, proves the guards and the commit-time check, asserts the report is empty | CI, after `db/migrate.py`; by hand after an upgrade |

A problem is logged at critical level with the check's name and the bill's ID. Amounts are written to the terminal of whoever runs the command, never to the log.

**Files:**
- Create: `api/management/commands/check_billing_integrity.py`, `db/tests/002_billing_integrity.sql`, `tests/test_billing_integrity.py`
- Modify: `tests/test_billing_concurrency.py`, `deploy/backup/backup.sh`, `.github/workflows/ci.yml`

- [ ] **Step 1: Write the failing tests**

`tests/test_billing_integrity.py`:

```python
"""`manage.py check_billing_integrity`: sound books pass, anything else exits non-zero and says what."""
import logging

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction

from tests import billing
from tests.factory import set_ctx


def test_sound_books_pass(alpha, capsys):
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    billing.pay(alpha, bill_id)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    call_command("check_billing_integrity")
    assert "1 bill(s) checked, no problems" in capsys.readouterr().out


def test_a_bill_whose_content_does_not_match_its_hash_fails_the_check(alpha, caplog, capsys):
    billing.enable_billing(alpha)
    bill_id = billing.raw_bill(alpha, billing.served_visit(alpha)["visit_id"])   # written by SQL: its hash is not real
    caplog.set_level(logging.CRITICAL)
    with pytest.raises(CommandError) as caught:
        call_command("check_billing_integrity")
    assert "1 billing integrity problem(s) found" in str(caught.value)
    assert f"bill {bill_id}: content hash does not match the stored rows" in caplog.text
    assert "content hash does not match" in capsys.readouterr().err


def test_a_broken_figure_is_reported_by_check_name_and_the_log_carries_no_amount(alpha, caplog, capsys):
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    caplog.set_level(logging.CRITICAL)
    with transaction.atomic():
        billing.raw_payment(alpha, bill_id, billing.BASE["total_paise"] + 1)   # more than the bill: C9
        with pytest.raises(CommandError):
            call_command("check_billing_integrity")
        transaction.set_rollback(True)   # or the commit-time check would fail this test when it ends
    assert f"check C9 failed for bill {bill_id}" in caplog.text
    assert "62801" not in caplog.text and "62801" in capsys.readouterr().err   # figures go to the terminal only
```

In `tests/test_billing_concurrency.py`, add the import `from django.core.management import call_command` below `from django.conf import settings`, and append (it must stay the last test of the file):

```python
def test_after_all_of_this_the_books_of_the_test_database_are_sound(committed):
    """Runs last in this file: every bill committed by the tests above is real, so the report over
    the whole database is empty and every hash and every recomputed figure agrees."""
    name = settings.DATABASES["default"]["NAME"]
    with psycopg.connect(**connection_options(dbname=name)) as owner:
        assert owner.execute("SELECT bill_id, check_name, expected, actual FROM billing_integrity_report()").fetchall() == []
    r = restaurant()
    (visit_id,) = tables_ready_to_bill(r, 1)
    bill_id = service.issue(visit_id, r.owner_id, TOTAL)[0]
    set_ctx(r.tenant_id, r.owner_id)
    assert integrity.problems(service.load_bill(bill_id)) == []
    call_command("check_billing_integrity")   # as the API role it sees this tenant's bills; it must not raise
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_billing_integrity.py -q`
Expected: three failures with `Unknown command: 'check_billing_integrity'`.

- [ ] **Step 3: The command**

`api/management/commands/check_billing_integrity.py`:

```python
"""Check every bill: the SQL integrity report, each bill's content hash, and each bill's figures
recomputed with the arithmetic it was issued with. Runs as the database owner, through `ops`:

    docker compose run --rm ops python manage.py check_billing_integrity

Exit status 0: the books are sound. Anything else: do not ignore it (docs/deployment.md)."""
import logging

from django.core.management.base import BaseCommand, CommandError

from api.billing import integrity, service
from api.db import all_rows

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Verify bills, payments, credit notes, tips and number series; exit non-zero on any problem"

    def handle(self, *args, **options):
        failures = 0
        for row in all_rows("SELECT bill_id, check_name, expected, actual FROM billing_integrity_report()"):
            failures += 1
            # The log line names the check and the bill; the figures go to this terminal only.
            logger.critical("billing integrity: check %s failed for bill %s", row["check_name"], row["bill_id"])
            self.stderr.write(f"{row['check_name']} bill={row['bill_id']} expected={row['expected']} actual={row['actual']}")
        bills = all_rows("SELECT id, invoice_number FROM bill ORDER BY issued_at, id")
        for bill in bills:
            for problem in integrity.problems(service.load_bill(bill["id"])):
                failures += 1
                logger.critical("billing integrity: bill %s: %s", bill["id"], problem)
                self.stderr.write(f"{bill['invoice_number']} bill={bill['id']}: {problem}")
        if failures:
            raise CommandError(f"{failures} billing integrity problem(s) found")
        self.stdout.write(f"billing integrity: {len(bills)} bill(s) checked, no problems")
```

Run through `manage.py` it connects as the owner and sees every tenant. Called from a test it runs on the test's connection, as the API role, and sees the tenant in the context: enough to test it.

- [ ] **Step 4: The SQL check**

`db/tests/002_billing_integrity.sql`:

```sql
-- Billing integrity, run as the owner after db/migrate.py (CI, and by hand after an upgrade):
--   psql -v ON_ERROR_STOP=1 ... -f db/tests/002_billing_integrity.sql
-- It builds one bill by SQL, proves the guards and the commit-time check refuse wrong rows, and
-- asserts that billing_integrity_report() is empty for the whole database. Everything it writes
-- is rolled back.
BEGIN;

DO $$
DECLARE
  v_gstin constant text := '29ABCDE1234F1ZW';
  v_tenant uuid;
  v_brand uuid;
  v_outlet uuid;
  v_tax uuid;
  v_category uuid;
  v_item uuid;
  v_variant uuid;
  v_offering uuid;
  v_table uuid;
  v_visit uuid;
  v_access uuid;
  v_staff uuid;
  v_order uuid;
  v_line uuid;
  v_series uuid;
  v_bill uuid;
BEGIN
  IF gstin_check_char('27AAPFU0939F1Z') <> 'V' OR NOT gstin_valid(v_gstin) OR gstin_valid('29ABCDE1234F1ZX') THEN
    RAISE EXCEPTION 'the GSTIN check character is computed wrongly';
  END IF;
  IF format_document_number('INV', 2026, 1) <> 'INV/2627/000001' THEN
    RAISE EXCEPTION 'document numbers are formatted wrongly';
  END IF;

  INSERT INTO tenant(slug, legal_name) VALUES ('billing-integrity', 'Billing Integrity') RETURNING id INTO v_tenant;
  SELECT id INTO v_tax FROM tax_category WHERE tenant_id = v_tenant AND code = 'GST5';
  IF v_tax IS NULL OR (SELECT count(*) FROM tax_category WHERE tenant_id = v_tenant) <> 2 THEN
    RAISE EXCEPTION 'a new tenant did not get its two tax categories';
  END IF;
  INSERT INTO brand(tenant_id, slug, display_name) VALUES (v_tenant, 'billing', 'Billing Kitchen') RETURNING id INTO v_brand;
  INSERT INTO outlet(tenant_id, brand_id, slug, name) VALUES (v_tenant, v_brand, 'one', 'One') RETURNING id INTO v_outlet;
  IF (SELECT billing_mode FROM outlet_billing_settings WHERE outlet_id = v_outlet) IS DISTINCT FROM 'EXTERNAL' THEN
    RAISE EXCEPTION 'a new outlet did not get billing settings in EXTERNAL mode';
  END IF;
  BEGIN
    UPDATE outlet_billing_settings SET billing_mode = 'DINEBRIDGE', default_tax_category_id = v_tax
     WHERE outlet_id = v_outlet;
    RAISE EXCEPTION 'DINEBRIDGE mode accepted without a legal profile';
  EXCEPTION WHEN check_violation THEN NULL;
  END;
  INSERT INTO outlet_legal_profile(outlet_id, tenant_id, registration_type, legal_name, trade_name, gstin,
                                   fssai_number, address_line1, city, state_code, pincode)
    VALUES (v_outlet, v_tenant, 'REGULAR', 'Billing Integrity Private Limited', 'Billing Kitchen', v_gstin,
            '12345678901234', '12 MG Road', 'Bengaluru', '29', '560001');
  UPDATE outlet_billing_settings SET billing_mode = 'DINEBRIDGE', default_tax_category_id = v_tax
   WHERE outlet_id = v_outlet;

  INSERT INTO menu_category(tenant_id, brand_id, name) VALUES (v_tenant, v_brand, 'Mains') RETURNING id INTO v_category;
  INSERT INTO menu_item(tenant_id, brand_id, category_id, name)
    VALUES (v_tenant, v_brand, v_category, 'Biryani') RETURNING id INTO v_item;
  INSERT INTO item_variant(tenant_id, brand_id, item_id, name)
    VALUES (v_tenant, v_brand, v_item, 'Regular') RETURNING id INTO v_variant;
  INSERT INTO outlet_offering(tenant_id, brand_id, outlet_id, variant_id, price_paise, estimate_max_minutes)
    VALUES (v_tenant, v_brand, v_outlet, v_variant, 29900, 30) RETURNING id INTO v_offering;
  INSERT INTO dining_table(tenant_id, outlet_id, label, qr_token_hash)
    VALUES (v_tenant, v_outlet, 'T1', decode(repeat('b1', 32), 'hex')) RETURNING id INTO v_table;
  INSERT INTO dining_visit(tenant_id, outlet_id, table_id, visit_number, status, checkout_at)
    VALUES (v_tenant, v_outlet, v_table, 1, 'CHECKOUT', now()) RETURNING id INTO v_visit;
  INSERT INTO browser_access(tenant_id, outlet_id, table_id, visit_id, expected_visit_number, token_hash, expires_at)
    VALUES (v_tenant, v_outlet, v_table, v_visit, 1, decode(repeat('b2', 32), 'hex'), now() + interval '12 hours')
    RETURNING id INTO v_access;
  INSERT INTO staff_user(email, password) VALUES ('billing-integrity@example.invalid', '!unusable') RETURNING id INTO v_staff;
  INSERT INTO orders(tenant_id, outlet_id, visit_id, browser_access_id, source, display_ref, idempotency_key,
                     request_hash, subtotal_paise)
    VALUES (v_tenant, v_outlet, v_visit, v_access, 'CUSTOMER', 'T1-1-1', 'billing-integrity-1',
            decode(repeat('b3', 32), 'hex'), 59800) RETURNING id INTO v_order;
  INSERT INTO order_line(tenant_id, outlet_id, order_id, offering_id, item_name_snapshot, variant_name_snapshot,
                         dietary_type_snapshot, base_unit_paise, quantity, queued_qty, served_qty,
                         estimate_min_minutes_snapshot, estimate_max_minutes_snapshot)
    VALUES (v_tenant, v_outlet, v_order, v_offering, 'Biryani', 'Regular', 'UNSPECIFIED', 29900, 2, 0, 2, 0, 30)
    RETURNING id INTO v_line;

  -- A number series moves by exactly one.
  INSERT INTO invoice_series(tenant_id, outlet_id, doc_kind, fy_start_year, issuer_key, prefix)
    VALUES (v_tenant, v_outlet, 'BILL', 2026, v_gstin, 'INV') RETURNING id INTO v_series;
  BEGIN
    UPDATE invoice_series SET next_serial = next_serial + 2 WHERE id = v_series;
    RAISE EXCEPTION 'a number was skipped';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'a number was skipped' THEN RAISE; END IF;
  END;
  UPDATE invoice_series SET next_serial = next_serial + 1 WHERE id = v_series;

  -- 2 x 299.00 at 5%, prices before tax: 598.00 + 14.95 + 14.95 = 627.90, rounded to 628.00.
  INSERT INTO bill(tenant_id, outlet_id, visit_id, sequence_in_visit, table_label, document_type, series_id,
                   serial_no, invoice_number, fy_start_year, issuer_key, issued_at, issued_by_id, business_date,
                   seller_registration_type, seller_legal_name, seller_trade_name, seller_gstin, seller_fssai_number,
                   seller_state_code, uses_utgst, seller_snapshot, prices_include_tax, round_to_rupee, calc_version,
                   template_version, gross_paise, line_discount_paise, bill_discount_paise, net_paise,
                   service_charge_paise, taxable_paise, cgst_paise, sgst_paise, utgst_paise, round_off_paise,
                   total_paise, content_hash)
    VALUES (v_tenant, v_outlet, v_visit, 1, 'T1', 'TAX_INVOICE', v_series, 1, 'INV/2627/000001', 2026, v_gstin, now(),
            v_staff, outlet_business_date(v_outlet, now()), 'REGULAR', 'Billing Integrity Private Limited',
            'Billing Kitchen', v_gstin, '12345678901234', '29', false, '{}'::jsonb, false, true, 1, 1,
            59800, 0, 0, 59800, 0, 59800, 1495, 1495, 0, 10, 62800, decode(repeat('00', 32), 'hex'))
    RETURNING id INTO v_bill;
  INSERT INTO bill_line(tenant_id, outlet_id, bill_id, line_no, order_line_id, item_name, variant_name,
                        tax_category_id, hsn_sac, tax_rate_bp, unit_price_paise, quantity, gross_paise,
                        line_discount_paise, bill_discount_share_paise, net_paise)
    VALUES (v_tenant, v_outlet, v_bill, 1, v_line, 'Biryani', 'Regular', v_tax, '996331', 500, 29900, 2, 59800, 0, 0, 59800);
  INSERT INTO bill_tax_group(bill_id, rate_bp, hsn_sac, tenant_id, outlet_id, base_paise, service_charge_share_paise,
                             taxable_paise, cgst_paise, sgst_paise, utgst_paise)
    VALUES (v_bill, 500, '996331', v_tenant, v_outlet, 59800, 0, 59800, 1495, 1495, 0);
  PERFORM bill_assert_consistent(v_bill);
  SET CONSTRAINTS ALL IMMEDIATE;   -- what a commit would check: the consistent bill passes
  SET CONSTRAINTS ALL DEFERRED;

  -- An issued bill cannot be edited, by the owner either.
  BEGIN
    UPDATE bill SET total_paise = 62700, round_off_paise = -90 WHERE id = v_bill;
    RAISE EXCEPTION 'an issued bill was edited';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'an issued bill was edited' THEN RAISE; END IF;
  END;
  BEGIN
    DELETE FROM bill_line WHERE bill_id = v_bill;
    RAISE EXCEPTION 'a bill line was deleted';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'a bill line was deleted' THEN RAISE; END IF;
  END;
  -- No unit moves under a bill in force.
  BEGIN
    UPDATE order_line SET served_qty = 1, ready_qty = 1 WHERE id = v_line;
    RAISE EXCEPTION 'an order line changed under an issued bill';
  EXCEPTION WHEN check_violation THEN NULL;
  END;
  -- More money than the bill cannot commit.
  BEGIN
    INSERT INTO payment(tenant_id, outlet_id, bill_id, method, amount_paise, received_by_id, business_date,
                        idempotency_key, tender_no)
      VALUES (v_tenant, v_outlet, v_bill, 'CASH', 62801, v_staff, outlet_business_date(v_outlet, now()),
              'billing-integrity-pay', 1);
    SET CONSTRAINTS ALL IMMEDIATE;
    RAISE EXCEPTION 'an overpayment was accepted';
  EXCEPTION WHEN SQLSTATE 'DB001' THEN NULL;
  END;

  IF EXISTS (SELECT 1 FROM billing_integrity_report()) THEN
    RAISE EXCEPTION 'billing_integrity_report() is not empty: run SELECT * FROM billing_integrity_report()';
  END IF;
END $$;

ROLLBACK;
```

- [ ] **Step 5: The daily run**

In `deploy/backup/backup.sh`, in `run_once`, add directly above the line `date -u +%Y-%m-%dT%H:%M:%SZ > "$BACKUP_DIR/LAST_SUCCESS"`:

```bash
  # The books: every bill adds up and every number series is whole (migration 024). Skipped on a
  # database that has not been upgraded yet. The dump above is kept and uploaded either way; a
  # report that is not empty fails the run, so LAST_SUCCESS goes stale and monitoring notices.
  if [[ "$(psql --no-password -XAtc "SELECT to_regprocedure('billing_integrity_report()') IS NOT NULL")" == "t" ]]; then
    local problems
    problems="$(psql --no-password -XAt -v ON_ERROR_STOP=1 -c "SELECT count(*) FROM billing_integrity_report()")"
    if [[ "$problems" != "0" ]]; then
      log "FAILED: billing_integrity_report() returned $problems row(s); run check_billing_integrity through ops"
      return 1
    fi
    log "billing integrity report: empty"
  fi
```

Only the number of rows is logged, never a row. The backup image starts from the `postgres` image, so `psql` is already there, and the service already connects as the owner through the `PG*` variables.

- [ ] **Step 6: CI**

In `.github/workflows/ci.yml`, in the `api` job, add directly below the step `- run: uv run pytest -q`:

```yaml
      - name: Billing integrity of the database the tests wrote
        # The concurrency suites commit real bills to dinebridge_test. manage.py connects as the owner.
        run: POSTGRES_DB=dinebridge_test uv run python manage.py check_billing_integrity
```

and in the step `SQL integrity checks`, add a third line to its `run` block:

```yaml
          psql -v ON_ERROR_STOP=1 -h 127.0.0.1 -U dinebridge -d dinebridge -f db/tests/002_billing_integrity.sql
```

- [ ] **Step 7: Run**

Run: `uv run pytest tests/test_billing_integrity.py tests/test_billing_concurrency.py -q`
Expected: `12 passed` (3 and 9).

Run: `uv run pytest -q`, then the two checks CI will run:

```bash
POSTGRES_DB=dinebridge_test uv run python manage.py check_billing_integrity
uv run python db/migrate.py
docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/tests/002_billing_integrity.sql
bash -n deploy/backup/backup.sh
```

Expected: every test passes; `billing integrity: N bill(s) checked, no problems` with N at least 60 (the bills the concurrency suite committed); the migrations are applied or already applied; the SQL file ends with `ROLLBACK` and no error; the shell check prints nothing. (`manage.py` reads `.env` itself and connects as the owner; `POSTGRES_DB` on the command line points it at the test database.)

Checked while writing this plan: the command compiles; the SQL file parses, including its PL/pgSQL body; the inserts of the SQL file use the same columns as `db/tests/001_integrity.sql` for the existing tables. **Unverified:** none of it has run. In `002_billing_integrity.sql` look first at the two `SET CONSTRAINTS` statements inside the `DO` block: they must be accepted there, and the second one must raise SQLSTATE `DB001`. If the command reports `content hash does not match` for a bill that `service.issue` wrote, see the note at the end of Task 8.

- [ ] **Step 8: Commit**

```bash
git add api/management/commands/check_billing_integrity.py db/tests/002_billing_integrity.sql \
        tests/test_billing_integrity.py tests/test_billing_concurrency.py deploy/backup/backup.sh .github/workflows/ci.yml
git commit -m "feat(billing): integrity command, SQL check and daily report for bills, payments and number series"
```

---

### Task 15: Frontend groundwork: types, two-decimal money, the bill view

Nothing on screen changes yet. The billing screens of Tasks 16 to 19 share four things, and they land first: a money formatter that always shows paise (the menu's `formatMoney` and the portal's `money` round to whole rupees, which is wrong for a tax document), the TypeScript shapes of the billing API, one read-only component that draws an estimate or an issued bill for staff and guests alike, and the address of an API path for links the browser opens itself (a PDF in a new tab). The frontend never computes tax: every figure it shows was computed by `api/billing/tax.py` and arrives as integer paise.

Frontend work starts here, on top of the phase 3 screens (ground rules: `phase3-frontend` is merged into `phase3-service-flow` before `phase4-billing` is created). From this task on every task also ends with `cd frontend && npm run build` green.

**Files:**
- Create: `frontend/src/money.ts`, `frontend/src/billing/types.ts`, `frontend/src/billing/BillView.tsx`, `frontend/src/billing/billing.css`
- Modify: `frontend/src/api.ts`, `frontend/src/types.ts`

- [ ] **Step 1: `frontend/src/money.ts`**

```ts
// Money on billing screens. The API sends integer paise and computes every figure; nothing here
// calculates tax. The menu keeps its own whole-rupee formatter (formatMoney in MenuBrowser.tsx).
const twoDecimals = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2 })

// 257700 -> "₹2,577.00"; -3600 -> "-₹36.00". Always two decimals, Indian digit grouping.
export const rupees = (paise: number) => twoDecimals.format(paise / 100)

// 500 -> "5%"; 250 -> "2.5%"; 1800 -> "18%"
export const percent = (basisPoints: number) => `${Number((basisPoints / 100).toFixed(2))}%`

// What a person typed as rupees ("1,500", "172.5") -> paise, or null when it is not an amount.
// Works on the digits, not on a float: 0.29 * 100 is 28.999999999999996.
export function paiseFrom(text: string): number | null {
  const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(text.replace(/[,\s₹]/g, ''))
  if (!match) return null
  return Number(match[1]) * 100 + Number((match[2] || '').padEnd(2, '0'))
}

// What a person typed as a percentage ("10", "7.5") -> basis points, or null.
export function basisPointsFrom(text: string): number | null {
  const match = /^(\d{1,3})(?:\.(\d{1,2}))?$/.exec(text.trim().replace(/%$/, ''))
  if (!match) return null
  return Number(match[1]) * 100 + Number((match[2] || '').padEnd(2, '0'))
}
```

`paiseFrom` reads the digits and never multiplies a float: `Math.round(Number('0.29') * 100)` happens to be right, `Number('1.005') * 100` is not, and a till must not depend on which.

- [ ] **Step 2: `frontend/src/billing/types.ts`**

The shapes are the ones `docs/api.md` gains in Task 21 and the serializers of Tasks 6 to 13 return. Keep the two in step: a field renamed on one side is a screen that silently shows nothing.

```ts
// Shapes of the billing API (docs/api.md, "Billing"). Amounts are integer paise.
export type RegistrationType = 'REGULAR' | 'COMPOSITION' | 'UNREGISTERED'
export type BillingMode = 'EXTERNAL' | 'DINEBRIDGE'
export type BillTemplate = 'A4' | 'THERMAL_80'
export type AdjustmentKind = 'BILL_DISCOUNT' | 'LINE_DISCOUNT' | 'COMPLIMENTARY' | 'SERVICE_CHARGE'
export type PaymentMethod = 'CASH' | 'CARD_OFFLINE' | 'UPI_OFFLINE' | 'OTHER'
export type Certificate = { label: string; number: string; valid_until?: string }

export type TaxCategory = { id: string; code: string; name: string; rate_bp: number; hsn_sac: string; active: boolean }
export type GstState = { code: string; name: string; uses_utgst: boolean }

export type LegalProfile = {
  outlet_id: string; registration_type: RegistrationType; legal_name: string; trade_name: string
  gstin: string | null; pan: string | null; fssai_number: string
  address_line1: string; address_line2: string; city: string; state_code: string; state_name: string; pincode: string
  phone: string; email: string; certificates: Certificate[]; bill_header: string; bill_footer: string
  bill_logo_asset_id: string | null; serves_alcohol: boolean; version: number; updated_at: string
}
export type LegalProfileInput = Omit<LegalProfile, 'outlet_id' | 'state_name' | 'version' | 'updated_at'> & { expected_version: number | null }
// GET and PUT /staff/outlets/{id}/legal-profile
export type LegalProfileResponse = { outlet_id: string; profile: LegalProfile | null; states: GstState[]; suggested_legal_name: string }

export type BillingSettings = {
  billing_mode: BillingMode; prices_include_tax: boolean; default_tax_category_id: string | null; round_to_rupee: boolean
  service_charge_enabled: boolean; service_charge_bp: number; tip_enabled: boolean; cashier_discount_limit_bp: number
  invoice_prefix: string; credit_note_prefix: string; einvoice_applicable: boolean; default_bill_template: BillTemplate
  share_link_days: number; day_start: string; version: number
}
// GET and PATCH /staff/outlets/{id}/billing-settings
export type BillingSettingsResponse = {
  outlet_id: string; settings: BillingSettings; tax_categories: TaxCategory[]
  missing: ('LEGAL_PROFILE' | 'DEFAULT_TAX_CATEGORY')[]
  next_invoice_number: string | null; next_credit_note_number: string | null
}

export type BillLine = {
  line_no: number; order_line_id: string; item_name: string; variant_name: string; modifiers_text: string
  hsn_sac: string; tax_rate_bp: number; unit_price_paise: number; quantity: number; complimentary_qty: number
  gross_paise: number; line_discount_paise: number; bill_discount_share_paise: number; net_paise: number
}
export type TaxGroup = {
  rate_bp: number; hsn_sac: string; base_paise: number; service_charge_share_paise: number
  taxable_paise: number; cgst_paise: number; sgst_paise: number; utgst_paise: number
}
export type AppliedAdjustment = {
  kind: AdjustmentKind; order_line_id: string | null; method: 'PERCENT' | 'FIXED' | null
  value_bp: number | null; value_paise: number | null; units: number | null; amount_paise: number
}
// What a bill comes to: the estimate before issue, and part of every issued bill.
export type Figures = {
  document_type: 'TAX_INVOICE' | 'BILL_OF_SUPPLY' | 'BILL'; prices_include_tax: boolean; round_to_rupee: boolean; uses_utgst: boolean
  lines: BillLine[]; tax_groups: TaxGroup[]; adjustments: AppliedAdjustment[]
  gross_paise: number; line_discount_paise: number; bill_discount_paise: number; net_paise: number; service_charge_paise: number
  taxable_paise: number; cgst_paise: number; sgst_paise: number; utgst_paise: number; round_off_paise: number; total_paise: number
}
// amount_paise is negative for a reversal or a refund.
export type Payment = {
  id: string; method: PaymentMethod; amount_paise: number; reference: string; received_at: string
  reverses_payment_id: string | null; credit_note_id: string | null; reversed: boolean
}
export type Bill = Figures & {
  id: string; visit_id: string; status: 'ISSUED' | 'PAID' | 'VOID'; invoice_number: string; sequence_in_visit: number
  replaces_invoice_number: string | null; table_label: string; issued_at: string; business_date: string
  seller: {
    registration_type: RegistrationType; legal_name: string; trade_name: string; gstin: string | null; fssai_number: string
    state_code: string; state_name: string; address_line1: string; address_line2: string; city: string; pincode: string
    phone: string; email: string; pan: string | null; certificates: Certificate[]; bill_header: string; bill_footer: string
  }
  buyer: { name: string | null; gstin: string | null; address: string | null }
  paid_paise: number; due_paise: number; paid_at: string | null; voided_at: string | null; void_reason?: string | null
  payments: Payment[]
  credit_note: { id: string; credit_note_number: string; issued_at: string; total_paise: number; reason?: string } | null
}
export type Tip = {
  id: string; amount_paise: number; method: PaymentMethod; recorded_at: string; reverses_tip_id: string | null; reversed: boolean
  shares: { staff_user_id: string; full_name: string; amount_paise: number; basis: 'SERVED_UNITS' | 'MANUAL' }[]
}
export type VisitAdjustment = {
  id: string; kind: AdjustmentKind; order_line_id: string | null; method: 'PERCENT' | 'FIXED' | null
  value_bp: number | null; value_paise: number | null; units: number | null; reason: string
  created_by_id: string; created_by_name: string; created_at: string
}
export type Blocker = 'BILLING_MODE_EXTERNAL' | 'LEGAL_PROFILE_MISSING' | 'TAX_SETTINGS_MISSING' | 'VISIT_NOT_IN_CHECKOUT' | 'OUTSTANDING_UNITS' | 'NO_BILLABLE_UNITS'
// GET /staff/visits/{id}/bill, and the answer of every request that changes a visit's bill before it is issued.
export type VisitBill = {
  visit_id: string; visit_status: 'PENDING' | 'OPEN' | 'CHECKOUT' | 'CLOSED' | 'VOID'; table_label: string; mode: BillingMode
  preview: Figures | null; bill: Bill | null
  adjustments: VisitAdjustment[]; payments: Payment[]; tips: Tip[]
  previous_bills: { id: string; invoice_number: string; total_paise: number; issued_at: string; voided_at: string; void_reason: string }[]
  blockers: Blocker[]; buyer_details_required: boolean
  settings: { service_charge_enabled: boolean; service_charge_bp: number; tip_enabled: boolean; cashier_discount_limit_bp: number; default_bill_template: BillTemplate }
  served_by: { user_id: string; full_name: string; units: number }[]
  staff: { user_id: string; full_name: string }[]
}
// The answer of every request that acts on an issued bill.
export type BillDetail = { bill: Bill; tips: Tip[]; visit_closed: boolean }
export type BillSummary = {
  id: string; visit_id: string; invoice_number: string; status: 'ISSUED' | 'PAID' | 'VOID'; table_label: string
  total_paise: number; paid_paise: number; due_paise: number; issued_at: string; credit_note_number: string | null
}
// GET /api/v1/bill: the guest's own table.
export type GuestBill = {
  mode: BillingMode; table_label: string; visit_status: 'OPEN' | 'CHECKOUT' | 'CLOSED' | null
  estimate: Figures | null; bill: Bill | null
}
// The `billing` part of GET /outlets/{id}/config: all of it is printed on every bill.
export type PublicBilling = {
  mode: BillingMode; prices_include_tax: boolean
  legal: { legal_name: string; trade_name: string; gstin: string | null; fssai_number: string; address: string; certificates: Certificate[] } | null
}

export const METHOD_LABEL: Record<PaymentMethod, string> = { CASH: 'Cash', CARD_OFFLINE: 'Card machine', UPI_OFFLINE: 'UPI', OTHER: 'Other' }
export const DOCUMENT_TITLE: Record<Figures['document_type'], string> = { TAX_INVOICE: 'Tax Invoice', BILL_OF_SUPPLY: 'Bill of Supply', BILL: 'Bill' }
```

- [ ] **Step 3: `frontend/src/billing/BillView.tsx`**

One line per order line (the PDF merges identical lines; the screen does not need to), then the totals in the order of the printed bill. Tax lines appear only on a Tax Invoice: a composition dealer and an unregistered seller show none. Reasons for discounts are never passed to this component, so a guest cannot see one.

```tsx
import { percent, rupees } from '../money'
import { DOCUMENT_TITLE, METHOD_LABEL, type Bill, type Figures } from './types'
import './billing.css'

// A bill as figures: the estimate before issue, or an issued bill with its number and tenders.
// Read-only, and shared by the staff portal and the guest app. Every number comes from the API.
export default function BillView({ figures, bill, estimate = false }: { figures: Figures; bill?: Bill | null; estimate?: boolean }) {
  const lineDiscounts = figures.adjustments.filter(entry => entry.kind === 'LINE_DISCOUNT')
  const stateTax = figures.uses_utgst ? 'UTGST' : 'SGST'
  const showTax = figures.document_type === 'TAX_INVOICE'
  return <div className={`bill-view ${bill?.status === 'VOID' ? 'void' : ''}`} data-testid="bill-view">
    <div className="bill-view-head">
      <strong data-testid="bill-title">{estimate ? 'Estimate' : DOCUMENT_TITLE[figures.document_type]}</strong>
      {bill && <span data-testid="bill-number">{bill.invoice_number}</span>}
      {bill && <span className={`bill-status ${bill.status.toLowerCase()}`} data-testid="bill-status">{bill.status === 'VOID' ? 'Cancelled' : bill.status === 'PAID' ? 'Paid' : 'Issued'}</span>}
    </div>
    {bill?.replaces_invoice_number && <p className="bill-small">Replaces {bill.replaces_invoice_number}</p>}
    {bill && <p className="bill-small">{bill.seller.trade_name} · {new Date(bill.issued_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })} · Table {bill.table_label}</p>}
    {bill?.buyer.name && <p className="bill-small">Billed to {bill.buyer.name}{bill.buyer.gstin ? ` · GSTIN ${bill.buyer.gstin}` : ''}</p>}
    <div className="bill-lines">{figures.lines.map(line => {
      const discount = lineDiscounts.find(entry => entry.order_line_id === line.order_line_id)
      return <div className="bill-line" key={line.order_line_id} data-testid="bill-line">
        <span>{line.quantity} × {line.item_name}{line.variant_name && line.variant_name !== 'Regular' ? ` · ${line.variant_name}` : ''}
          {line.modifiers_text && <small>{line.modifiers_text}</small>}
          {line.complimentary_qty > 0 && <small data-testid="line-complimentary">Complimentary{line.complimentary_qty < line.quantity ? ` × ${line.complimentary_qty}` : ''}</small>}
          {discount && <small>Discount −{rupees(discount.amount_paise)}</small>}
        </span>
        <span>{rupees(line.gross_paise)}</span>
      </div>
    })}</div>
    <dl className="bill-totals">
      <div><dt>Subtotal</dt><dd>{rupees(figures.gross_paise)}</dd></div>
      {figures.line_discount_paise > 0 && <div><dt>Complimentary and item discounts</dt><dd>−{rupees(figures.line_discount_paise)}</dd></div>}
      {figures.bill_discount_paise > 0 && <div data-testid="bill-discount"><dt>Discount</dt><dd>−{rupees(figures.bill_discount_paise)}</dd></div>}
      {figures.service_charge_paise > 0 && <div data-testid="bill-service-charge"><dt>Service charge (voluntary)</dt><dd>{rupees(figures.service_charge_paise)}</dd></div>}
      {showTax && <div><dt>Taxable value</dt><dd>{rupees(figures.taxable_paise)}</dd></div>}
      {showTax && figures.tax_groups.filter(group => group.rate_bp > 0).map(group => <div className="bill-tax" key={`${group.rate_bp}-${group.hsn_sac}`} data-testid="bill-tax-group">
        <dt>CGST @ {percent(group.rate_bp / 2)}<br />{stateTax} @ {percent(group.rate_bp / 2)}</dt>
        <dd>{rupees(group.cgst_paise)}<br />{rupees(group.sgst_paise + group.utgst_paise)}</dd>
      </div>)}
      {figures.round_off_paise !== 0 && <div><dt>Round-off</dt><dd>{figures.round_off_paise > 0 ? '+' : '−'}{rupees(Math.abs(figures.round_off_paise))}</dd></div>}
      <div className="bill-total"><dt>Total</dt><dd data-testid="bill-total">{rupees(figures.total_paise)}</dd></div>
      {bill && bill.status !== 'VOID' && <div><dt>Paid</dt><dd data-testid="bill-paid">{rupees(bill.paid_paise)}</dd></div>}
      {bill?.status === 'ISSUED' && <div className="bill-due"><dt>Due</dt><dd data-testid="bill-due">{rupees(bill.due_paise)}</dd></div>}
    </dl>
    {figures.prices_include_tax && <p className="bill-small">Prices are inclusive of GST.</p>}
    {bill && bill.payments.length > 0 && <ul className="bill-tenders" data-testid="bill-tenders">{bill.payments.map(payment => <li key={payment.id} className={payment.reversed || payment.amount_paise < 0 ? 'struck' : ''}>
      <span>{METHOD_LABEL[payment.method]}{payment.reference ? ` · ${payment.reference}` : ''}{payment.reverses_payment_id ? ' (reversal)' : payment.credit_note_id ? ' (refund)' : ''}</span>
      <span>{rupees(payment.amount_paise)}</span>
    </li>)}</ul>}
    {bill?.credit_note && <p className="bill-small" data-testid="bill-credit-note">Credit note {bill.credit_note.credit_note_number} · {rupees(bill.credit_note.total_paise)}</p>}
  </div>
}
```

- [ ] **Step 4: `frontend/src/billing/billing.css`**

```css
.bill-view{border:1px solid #e3e6dc;border-radius:14px;background:#fffefa;padding:16px;font-variant-numeric:tabular-nums;color:#263b32}
.bill-view.void{opacity:.7}
.bill-view-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:10px;margin-bottom:6px}
.bill-view-head strong{font-size:17px}
.bill-status{margin-left:auto;font-size:11px;font-weight:700;border-radius:100px;padding:3px 10px;background:#f3f1eb;color:#526159}
.bill-status.paid{background:#e2f1e6;color:#236b3c}
.bill-status.issued{background:#fdf0d8;color:#8a5a08}
.bill-status.void{background:#f8e3e1;color:#a2352f}
.bill-small{margin:4px 0;font-size:12px;color:#66736a}
.bill-lines{margin:12px 0;border-top:1px dashed #d8dccf}
.bill-line{display:flex;justify-content:space-between;gap:12px;padding:9px 0;border-bottom:1px dashed #d8dccf;font-size:14px}
.bill-line small{display:block;font-size:12px;color:#7b867d}
.bill-totals{margin:0}
.bill-totals>div{display:flex;justify-content:space-between;gap:12px;padding:4px 0;font-size:14px}
.bill-totals dt,.bill-totals dd{margin:0}
.bill-totals dd{text-align:right;white-space:nowrap}
.bill-totals .bill-tax{color:#526159;font-size:13px}
.bill-totals .bill-total{margin-top:6px;padding-top:10px;border-top:2px solid #263b32;font-size:18px;font-weight:700}
.bill-totals .bill-due{font-weight:700;color:#a2352f}
.bill-tenders{list-style:none;margin:12px 0 0;padding:10px 0 0;border-top:1px dashed #d8dccf}
.bill-tenders li{display:flex;justify-content:space-between;gap:12px;padding:3px 0;font-size:13px}
.bill-tenders li.struck{color:#8d968f;text-decoration:line-through}
```

- [ ] **Step 5: Edit `frontend/src/api.ts`**

1. Find (occurs once):

```ts
import type { Config, Menu, Order, TableView } from './types'
```

Replace with:

```ts
import type { GuestBill } from './billing/types'
import type { Config, Menu, Order, TableView } from './types'
```

2. Find (occurs once):

```ts
export class ApiError extends Error {
```

Replace with:

```ts
// The address of an API path, for links the browser opens itself (a bill's PDF in a new tab).
export const apiUrl = (path: string) => `${base}${path}`

export class ApiError extends Error {
```

3. Find (occurs once):

```ts
  table: () => request<TableView>(`/api/v1/table`),
```

Replace with:

```ts
  table: () => request<TableView>(`/api/v1/table`),
  bill: () => request<GuestBill>(`/api/v1/bill`),
```

- [ ] **Step 6: Edit `frontend/src/types.ts`**

The public config gains `billing` in Task 6. It is optional here because the demo config (`demo.ts`) has none.

1. Find (occurs once):

```ts
export type DietaryType =
```

Replace with:

```ts
import type { PublicBilling } from './billing/types'

export type DietaryType =
```

2. Find (occurs once):

```ts
  visit_gate?: VisitGate
  presentation:
```

Replace with:

```ts
  visit_gate?: VisitGate
  billing?: PublicBilling
  presentation:
```

- [ ] **Step 7: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors. Nothing imports `BillView` yet; it is compiled because `tsconfig.app.json` includes all of `src`.

Checked while writing this plan: the six files above were applied to a copy of the `phase3-frontend` sources and `tsc -b` passed; `rupees(257700)` printed `₹2,577.00`, `rupees(-3600)` `-₹36.00`, `percent(250)` `2.5%`, `paiseFrom('1,500')` `150000`, `paiseFrom('0.29')` `29`, `paiseFrom('1.234')` `null` and `basisPointsFrom('7.5')` `750` under Node 22.

- [ ] **Step 8: Commit**

```bash
git add frontend/src/money.ts frontend/src/billing/types.ts frontend/src/billing/BillView.tsx frontend/src/billing/billing.css frontend/src/api.ts frontend/src/types.ts
git commit -m "feat(frontend): billing types, two-decimal money and a shared bill view"
```

---

### Task 16: Settings: legal profile, tax and billing

Two panels join Settings, below "Ordering" and "Restaurant identity". Settings is offered to owners and managers (`staff/roles.ts`); owners edit, managers read (the forms are disabled and say why), which is what the API enforces: `PUT …/legal-profile` and `PATCH …/billing-settings` are owner-only. The switch **Bill from DineBridge** is its own request, apart from the form, and stays disabled, with the list of what is missing, until the API reports nothing missing.

Decisions the spec left open, made here: the bill logo is not chosen in this form (there is no upload route for a logo that is not a dish photo; the bill prints the outlet's effective brand logo, and `bill_logo_asset_id` is sent back unchanged); "Copy from another outlet" offers the other outlets this person can see and reads that outlet's own `GET …/legal-profile`, so it needs no new route; the service-charge acknowledgement is asked only when the charge is being turned on.

**Files:**
- Create: `frontend/src/staff/gstin.ts`, `frontend/src/staff/LegalProfile.tsx`, `frontend/src/staff/BillingSettings.tsx`, `frontend/src/staff/BillingSetup.tsx`, `frontend/src/staff/billing-setup.css`
- Modify: `frontend/src/StaffApp.tsx`

- [ ] **Step 1: `frontend/src/staff/gstin.ts`**

The same check as `api/billing/gstin.py` (Task 1) and `gstin_valid` (migration 021), so a typing mistake is caught at the keyboard. The API still decides.

```ts
// The GSTIN checks of api/billing/gstin.py, for errors while typing. The API and the database
// repeat them; this proves a number is well formed, not that the registration is active.
const ALPHABET = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'
const SELLER = /^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/

// The 15th character for the first 14: "Luhn mod 36".
export function gstinCheckChar(first14: string): string {
  let total = 0
  for (let position = 1; position <= 14; position += 1) {
    const product = ALPHABET.indexOf(first14[position - 1]) * (position % 2 === 0 ? 2 : 1)
    total += Math.floor(product / 36) + (product % 36)
  }
  return ALPHABET[(36 - (total % 36)) % 36]
}

// What is wrong with a seller's GSTIN, in words for the form; '' when it is fine.
export function gstinProblem(gstin: string, stateCode: string): string {
  if (!SELLER.test(gstin)) return 'A GSTIN has 15 characters: 2 digits, the 10-character PAN, an entity character, Z and a check character.'
  if (gstin[14] !== gstinCheckChar(gstin)) return 'This GSTIN\'s check character does not match. Check it for a typing mistake.'
  if (stateCode && gstin.slice(0, 2) !== stateCode) return 'The first two digits of the GSTIN must be the state code of the outlet\'s address.'
  return ''
}
```

- [ ] **Step 2: `frontend/src/staff/LegalProfile.tsx`**

Registration type comes first and decides whether a GSTIN is asked for. A complete, well-formed GSTIN fills the state (its first two digits) and the PAN (characters 3 to 12). The preview beside the form shows the top of a bill as it will print, in the print order of the spec's section 7.

```tsx
import { useEffect, useState, type FormEvent } from 'react'
import { api } from '../api'
import type { Certificate, LegalProfile, LegalProfileInput, LegalProfileResponse, RegistrationType } from '../billing/types'
import { gstinProblem } from './gstin'
import type { Outlet } from './types'

type Form = Omit<LegalProfileInput, 'expected_version' | 'gstin' | 'pan'> & { gstin: string; pan: string }
const EMPTY: Form = {
  registration_type: 'REGULAR', legal_name: '', trade_name: '', gstin: '', pan: '', fssai_number: '',
  address_line1: '', address_line2: '', city: '', state_code: '', pincode: '', phone: '', email: '',
  certificates: [], bill_header: '', bill_footer: '', bill_logo_asset_id: null, serves_alcohol: false,
}
const REGISTRATION: { value: RegistrationType; label: string; detail: string }[] = [
  { value: 'REGULAR', label: 'Registered under GST (regular)', detail: 'Bills are Tax Invoices with CGST and SGST or UTGST.' },
  { value: 'COMPOSITION', label: 'Composition scheme', detail: 'Bills are Bills of Supply. No tax is shown or collected.' },
  { value: 'UNREGISTERED', label: 'Not registered under GST', detail: 'Bills carry no GSTIN and no tax.' },
]
const formOf = (profile: LegalProfile): Form => ({
  registration_type: profile.registration_type, legal_name: profile.legal_name, trade_name: profile.trade_name,
  gstin: profile.gstin || '', pan: profile.pan || '', fssai_number: profile.fssai_number,
  address_line1: profile.address_line1, address_line2: profile.address_line2, city: profile.city,
  state_code: profile.state_code, pincode: profile.pincode, phone: profile.phone, email: profile.email,
  certificates: profile.certificates, bill_header: profile.bill_header, bill_footer: profile.bill_footer,
  bill_logo_asset_id: profile.bill_logo_asset_id, serves_alcohol: profile.serves_alcohol,
})

// Who the seller is, per outlet. Owners edit; everyone else who may see it reads. Every bill
// carries a frozen copy, so a change here never alters a bill already issued.
export default function LegalProfilePanel({ outlet, outlets, canEdit, onSaved, onNotify }: {
  outlet: Outlet; outlets: Outlet[]; canEdit: boolean; onSaved: () => void; onNotify: (message: string, kind?: 'success' | 'error') => void
}) {
  const [loaded, setLoaded] = useState<LegalProfileResponse | null>(null)
  const [form, setForm] = useState<Form>(EMPTY)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [copyFrom, setCopyFrom] = useState('')

  function show(data: LegalProfileResponse) {
    setLoaded(data)
    setForm(data.profile ? formOf(data.profile) : { ...EMPTY, legal_name: data.suggested_legal_name, trade_name: outlet.brand_name })
  }
  useEffect(() => {
    let live = true
    setLoaded(null); setError(''); setCopyFrom('')
    api.get<LegalProfileResponse>(`/api/v1/staff/outlets/${outlet.id}/legal-profile`)
      .then(data => { if (live) show(data) }).catch(failure => { if (live) setError((failure as Error).message) })
    return () => { live = false }
  }, [outlet.id])

  const set = <K extends keyof Form>(key: K, value: Form[K]) => setForm(current => ({ ...current, [key]: value }))
  const registered = form.registration_type !== 'UNREGISTERED'
  const gstinError = registered && form.gstin ? gstinProblem(form.gstin, form.state_code) : ''
  function typeGstin(text: string) {
    const gstin = text.toUpperCase().replace(/[^0-9A-Z]/g, '').slice(0, 15)
    setForm(current => {
      const next = { ...current, gstin }
      // A complete, well-formed GSTIN says which state and which PAN.
      if (gstin.length === 15 && !gstinProblem(gstin, '')) {
        next.pan = gstin.slice(2, 12)
        if (loaded?.states.some(state => state.code === gstin.slice(0, 2))) next.state_code = gstin.slice(0, 2)
      }
      return next
    })
  }
  const setCertificate = (index: number, change: Partial<Certificate>) => set('certificates', form.certificates.map((entry, at) => at === index ? { ...entry, ...change } : entry))
  async function copy(sourceId: string) {
    setCopyFrom(sourceId)
    if (!sourceId) return
    try {
      const source = await api.get<LegalProfileResponse>(`/api/v1/staff/outlets/${sourceId}/legal-profile`)
      if (!source.profile) { onNotify('That outlet has no legal profile yet.', 'error'); return }
      // A pre-fill only: it is saved as this outlet's own profile, and the logo stays this outlet's.
      setForm({ ...formOf(source.profile), bill_logo_asset_id: form.bill_logo_asset_id })
      onNotify('Copied. Check every field, then save: it becomes this outlet\'s own profile.')
    } catch (failure) { onNotify((failure as Error).message, 'error') }
  }
  async function save(event: FormEvent) {
    event.preventDefault()
    if (gstinError) return
    setBusy(true); setError('')
    const body: LegalProfileInput = {
      ...form, gstin: registered ? form.gstin : null, pan: form.pan || null,
      certificates: form.certificates.filter(entry => entry.label.trim() && entry.number.trim()),
      expected_version: loaded?.profile?.version ?? null,
    }
    try {
      show(await api.put<LegalProfileResponse>(`/api/v1/staff/outlets/${outlet.id}/legal-profile`, body))
      onNotify('Legal profile saved. Bills issued from now on carry it.'); onSaved()
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  const stateName = loaded?.states.find(state => state.code === form.state_code)?.name || ''
  const others = outlets.filter(entry => entry.id !== outlet.id)
  return <section className="staff-panel bs-panel" data-testid="legal-profile">
    <div className="staff-panel-head"><div><span className="staff-kicker">ON EVERY BILL</span><h2>Legal profile</h2></div>{loaded && !loaded.profile && <span className="staff-muted">Not completed</span>}</div>
    {!loaded && !error && <div className="staff-empty compact">Loading…</div>}
    {loaded && <div className="bs-columns">
      <form className="staff-form bs-form" onSubmit={save}><fieldset disabled={!canEdit || busy}>
        {!canEdit && <p className="bs-note">Only an owner can change the legal profile.</p>}
        {canEdit && others.length > 0 && <label>Copy from another outlet<select value={copyFrom} onChange={event => void copy(event.target.value)} data-testid="copy-profile"><option value="">Do not copy</option>{others.map(entry => <option key={entry.id} value={entry.id}>{entry.brand_name} · {entry.name}</option>)}</select></label>}
        <div className="bs-choices" role="radiogroup" aria-label="GST registration">{REGISTRATION.map(option => <label key={option.value} className={form.registration_type === option.value ? 'chosen' : ''}>
          <input type="radio" name="registration-type" value={option.value} checked={form.registration_type === option.value} onChange={() => set('registration_type', option.value)} />
          <span><strong>{option.label}</strong><small>{option.detail}</small></span>
        </label>)}</div>
        {registered && <label>GSTIN<input value={form.gstin} onChange={event => typeGstin(event.target.value)} placeholder="29ABCDE1234F1ZW" required aria-invalid={!!gstinError} data-testid="profile-gstin" />
          {gstinError ? <small className="staff-field-error" data-testid="gstin-error">{gstinError}</small> : <small>Checked for its format and check character only, not whether the registration is active.</small>}</label>}
        <div className="staff-form-pair"><label>Legal name<input value={form.legal_name} onChange={event => set('legal_name', event.target.value)} maxLength={200} required data-testid="profile-legal-name" /></label>
          <label>Trade name (printed largest)<input value={form.trade_name} onChange={event => set('trade_name', event.target.value)} maxLength={200} required data-testid="profile-trade-name" /></label></div>
        <div className="staff-form-pair"><label>PAN{registered ? ' (from the GSTIN)' : ' (optional)'}<input value={form.pan} onChange={event => set('pan', event.target.value.toUpperCase())} maxLength={10} pattern="[A-Z]{5}[0-9]{4}[A-Z]" readOnly={registered} /></label>
          <label>FSSAI licence or registration number<input value={form.fssai_number} onChange={event => set('fssai_number', event.target.value.replace(/\D/g, '').slice(0, 14))} inputMode="numeric" pattern="[0-9]{14}" title="14 digits" required data-testid="profile-fssai" /></label></div>
        <label>Address line 1<input value={form.address_line1} onChange={event => set('address_line1', event.target.value)} maxLength={200} required data-testid="profile-address" /></label>
        <label>Address line 2<input value={form.address_line2} onChange={event => set('address_line2', event.target.value)} maxLength={200} /></label>
        <div className="staff-form-pair"><label>City<input value={form.city} onChange={event => set('city', event.target.value)} maxLength={100} required data-testid="profile-city" /></label>
          <label>PIN code<input value={form.pincode} onChange={event => set('pincode', event.target.value.replace(/\D/g, '').slice(0, 6))} inputMode="numeric" pattern="[1-9][0-9]{5}" title="6 digits" required data-testid="profile-pincode" /></label></div>
        <label>State<select value={form.state_code} onChange={event => set('state_code', event.target.value)} required data-testid="profile-state"><option value="">Choose a state</option>{loaded.states.map(state => <option key={state.code} value={state.code}>{state.code} · {state.name}</option>)}</select></label>
        <div className="staff-form-pair"><label>Phone<input value={form.phone} onChange={event => set('phone', event.target.value)} maxLength={40} /></label>
          <label>Email<input type="email" value={form.email} onChange={event => set('email', event.target.value)} maxLength={254} /></label></div>
        <div className="bs-rows"><strong>Other certificates</strong><small>Printed under the FSSAI number, for example a trade licence. Up to six.</small>
          {form.certificates.map((entry, index) => <div className="bs-row" key={index}><input value={entry.label} onChange={event => setCertificate(index, { label: event.target.value })} placeholder="Label" maxLength={40} aria-label={`Certificate ${index + 1} label`} /><input value={entry.number} onChange={event => setCertificate(index, { number: event.target.value })} placeholder="Number" maxLength={60} aria-label={`Certificate ${index + 1} number`} /><button type="button" className="staff-secondary" onClick={() => set('certificates', form.certificates.filter((_, at) => at !== index))}>Remove</button></div>)}
          {form.certificates.length < 6 && <button type="button" className="staff-secondary" onClick={() => set('certificates', [...form.certificates, { label: '', number: '' }])} data-testid="add-certificate">Add a certificate</button>}</div>
        <label>Line under the header (optional)<input value={form.bill_header} onChange={event => set('bill_header', event.target.value)} maxLength={300} /></label>
        <label>Line at the foot of the bill (optional)<input value={form.bill_footer} onChange={event => set('bill_footer', event.target.value)} maxLength={300} placeholder="Thank you. Visit again." /></label>
        <p className="bs-note">The bill prints this outlet's logo from Settings → Restaurant identity.</p>
        <label className="bs-check"><input type="checkbox" checked={form.serves_alcohol} onChange={event => set('serves_alcohol', event.target.checked)} data-testid="profile-alcohol" /><span>This outlet serves alcohol</span></label>
        {form.serves_alcohol && <p className="bs-warning" data-testid="alcohol-note">DineBridge cannot bill alcohol yet: it is outside GST and taxed by the state. Keep billing drinks on your existing system, and do not list them as dishes guests can order here.</p>}
        {error && <div className="staff-alert error" role="alert">{error}</div>}
        {canEdit && <button className="staff-primary" disabled={busy || !!gstinError} data-testid="save-profile">{busy ? 'Saving…' : 'Save legal profile'}</button>}
      </fieldset></form>
      <aside className="bs-preview" aria-label="How the top of a bill will look" data-testid="profile-preview">
        <span className="staff-kicker">TOP OF EVERY BILL</span>
        {form.registration_type === 'COMPOSITION' && <small>composition taxable person, not eligible to collect tax on supplies</small>}
        <strong>{form.trade_name || 'Trade name'}</strong>
        {form.legal_name && form.legal_name !== form.trade_name && <span>{form.legal_name}</span>}
        <span>{[form.address_line1, form.address_line2, form.city].filter(Boolean).join(', ') || 'Address'}</span>
        <span>{[stateName, form.pincode].filter(Boolean).join(' ')}</span>
        {(form.phone || form.email) && <span>{[form.phone, form.email].filter(Boolean).join(' · ')}</span>}
        {registered ? <span>GSTIN: {form.gstin || '—'}</span> : form.pan && <span>PAN: {form.pan}</span>}
        <span>FSSAI Lic. No. {form.fssai_number || '—'}</span>
        {form.certificates.filter(entry => entry.label && entry.number).map((entry, index) => <span key={index}>{entry.label}: {entry.number}</span>)}
        {form.bill_header && <em>{form.bill_header}</em>}
        <b>{form.registration_type === 'REGULAR' ? 'Tax Invoice' : form.registration_type === 'COMPOSITION' ? 'Bill of Supply' : 'Bill'}</b>
      </aside>
    </div>}
    {!loaded && error && <div className="staff-alert error" role="alert">{error}</div>}
  </section>
}
```

- [ ] **Step 3: `frontend/src/staff/BillingSettings.tsx`**

Percentages are typed as percent and sent as basis points (`basisPointsFrom`). The service-charge notice is the legal position of the spec's section 3, and saving with the charge newly switched on sends `acknowledge_service_charge_notice: true`, which the API requires (422 `SERVICE_CHARGE_NOTICE` without it).

```tsx
import { useEffect, useState, type FormEvent } from 'react'
import { api } from '../api'
import type { BillingSettings, BillingSettingsResponse, BillTemplate, TaxCategory } from '../billing/types'
import { basisPointsFrom, percent } from '../money'

const MISSING: Record<BillingSettingsResponse['missing'][number], string> = {
  LEGAL_PROFILE: 'Complete and save the legal profile',
  DEFAULT_TAX_CATEGORY: 'Choose and save the default tax category',
}
// The two categories every restaurant starts with, in plain words.
const categoryLabel = (category: TaxCategory) =>
  category.code === 'GST5' ? 'Most restaurants: 5%'
    : category.code === 'GST18' ? 'Restaurant inside a hotel classed as specified premises: 18%'
      : `${category.name} (${percent(category.rate_bp)})`
const plain = (basisPoints: number) => String(basisPoints / 100)

// Tax and billing rules of one outlet, and the switch that makes DineBridge the outlet's billing
// system. Owners edit; managers read. The switch is its own request, apart from the form.
export default function BillingSettingsPanel({ outletId, canEdit, reloadKey, onChanged, onNotify }: {
  outletId: string; canEdit: boolean; reloadKey: number; onChanged: () => void; onNotify: (message: string, kind?: 'success' | 'error') => void
}) {
  const [loaded, setLoaded] = useState<BillingSettingsResponse | null>(null)
  const [form, setForm] = useState<BillingSettings | null>(null)
  const [serviceCharge, setServiceCharge] = useState('')
  const [cashierLimit, setCashierLimit] = useState('')
  const [acknowledged, setAcknowledged] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  function show(data: BillingSettingsResponse) {
    setLoaded(data); setForm(data.settings); setAcknowledged(false)
    setServiceCharge(data.settings.service_charge_bp ? plain(data.settings.service_charge_bp) : '')
    setCashierLimit(plain(data.settings.cashier_discount_limit_bp))
  }
  useEffect(() => {
    let live = true
    setError('')
    api.get<BillingSettingsResponse>(`/api/v1/staff/outlets/${outletId}/billing-settings`)
      .then(data => { if (live) show(data) }).catch(failure => { if (live) setError((failure as Error).message) })
    return () => { live = false }
  }, [outletId, reloadKey])

  if (!loaded || !form) return <section className="staff-panel bs-panel" data-testid="billing-settings"><div className="staff-panel-head"><div><span className="staff-kicker">GST AND BILLS</span><h2>Tax and billing</h2></div></div>{error ? <div className="staff-alert error" role="alert">{error}</div> : <div className="staff-empty compact">Loading…</div>}</section>

  const set = <K extends keyof BillingSettings>(key: K, value: BillingSettings[K]) => setForm(current => current && ({ ...current, [key]: value }))
  const saved = loaded.settings
  const dinebridge = saved.billing_mode === 'DINEBRIDGE'
  // Turning the charge on needs the tick; leaving it on, or off, does not.
  const turningOn = form.service_charge_enabled && !saved.service_charge_enabled
  const serviceChargeBp = basisPointsFrom(serviceCharge)
  const cashierLimitBp = basisPointsFrom(cashierLimit)
  const invalid = (form.service_charge_enabled && (!serviceChargeBp || serviceChargeBp > 2000)) || cashierLimitBp === null || cashierLimitBp > 10000
    || (turningOn && !acknowledged) || form.invoice_prefix === form.credit_note_prefix

  async function patch(body: Record<string, unknown>, success: string) {
    setBusy(true); setError('')
    try {
      show(await api.patch<BillingSettingsResponse>(`/api/v1/staff/outlets/${outletId}/billing-settings`, { ...body, expected_version: saved.version }))
      onNotify(success); onChanged()
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }
  function save(event: FormEvent) {
    event.preventDefault()
    if (invalid || !form) return
    const { billing_mode: _mode, version: _version, ...fields } = form
    void patch({
      ...fields, service_charge_bp: form.service_charge_enabled ? serviceChargeBp : saved.service_charge_bp, cashier_discount_limit_bp: cashierLimitBp,
      ...(turningOn ? { acknowledge_service_charge_notice: true } : {}),
    }, 'Tax and billing settings saved.')
  }
  function switchMode() {
    if (dinebridge) {
      if (window.confirm('Go back to billing on your own system? Staff will enter the external bill reference again. Bills already issued stay as they are.')) void patch({ billing_mode: 'EXTERNAL' }, 'This outlet bills on its own system again.')
    } else if (window.confirm('Bill from DineBridge? From now on DineBridge issues this outlet\'s GST bills, and the external-bill form disappears from the Tables screen.')) {
      void patch({ billing_mode: 'DINEBRIDGE' }, 'DineBridge now issues this outlet\'s bills.')
    }
  }

  return <section className="staff-panel bs-panel" data-testid="billing-settings">
    <div className="staff-panel-head"><div><span className="staff-kicker">GST AND BILLS</span><h2>Tax and billing</h2></div></div>
    <div className="setting-row"><span><strong>Bill from DineBridge</strong><small>{dinebridge ? 'DineBridge issues this outlet\'s bills and numbers them.' : 'Off: staff close a table with the reference of a bill made on your own system.'}</small></span>
      <div className="setting-actions"><button type="button" className={`staff-setting-toggle ${dinebridge ? 'on' : ''}`} role="switch" aria-checked={dinebridge} aria-label="Bill from DineBridge" disabled={!canEdit || busy || (!dinebridge && loaded.missing.length > 0)} onClick={switchMode} data-testid="billing-mode-switch"><span /></button></div></div>
    {!dinebridge && loaded.missing.length > 0 && <ul className="bs-missing" data-testid="billing-missing">{loaded.missing.map(code => <li key={code}>{MISSING[code]}</li>)}</ul>}
    <form className="staff-form bs-form" onSubmit={save}><fieldset disabled={!canEdit || busy}>
      {!canEdit && <p className="bs-note">Only an owner can change these settings.</p>}
      <label>Default tax category<select value={form.default_tax_category_id || ''} onChange={event => set('default_tax_category_id', event.target.value || null)} data-testid="default-tax-category"><option value="">Choose one</option>{loaded.tax_categories.filter(category => category.active || category.id === form.default_tax_category_id).map(category => <option key={category.id} value={category.id}>{categoryLabel(category)}</option>)}</select>
        <small>Applies to every dish that has no category of its own. A restaurant on its own cannot choose 18%.</small></label>
      <label className="bs-check"><input type="checkbox" checked={form.prices_include_tax} onChange={event => set('prices_include_tax', event.target.checked)} data-testid="prices-include-tax" /><span>Menu prices include GST<small>Off: GST is added to the bill. Guests are told which on the menu.</small></span></label>
      <label className="bs-check"><input type="checkbox" checked={form.round_to_rupee} onChange={event => set('round_to_rupee', event.target.checked)} /><span>Round the bill total to the rupee<small>The difference is shown as a round-off line. Tax amounts stay in paise.</small></span></label>
      <label className="bs-check"><input type="checkbox" checked={form.service_charge_enabled} onChange={event => set('service_charge_enabled', event.target.checked)} data-testid="service-charge-enabled" /><span>Allow a voluntary service charge</span></label>
      {form.service_charge_enabled && <div className="bs-notice" data-testid="service-charge-notice">
        <p>The Central Consumer Protection Authority's guidelines of 4 July 2022 forbid adding a service charge automatically or by default, collecting it under another name, or making it a condition of service. The Delhi High Court upheld them on 28 March 2025.</p>
        <p>In DineBridge a service charge is never on a bill by default. A team member adds it to a table only after the guest has agreed, it is always labelled “Service charge (voluntary)”, and it is removed if the guest objects.</p>
        <label>Service charge (%)<input value={serviceCharge} onChange={event => setServiceCharge(event.target.value)} inputMode="decimal" placeholder="10" required aria-invalid={!serviceChargeBp || serviceChargeBp > 2000} data-testid="service-charge-percent" /><small>At most 20%.</small></label>
        {turningOn && <label className="bs-check"><input type="checkbox" checked={acknowledged} onChange={event => setAcknowledged(event.target.checked)} data-testid="service-charge-ack" /><span>I have read this and will charge it only when a guest agrees</span></label>}
      </div>}
      <label className="bs-check"><input type="checkbox" checked={form.tip_enabled} onChange={event => set('tip_enabled', event.target.checked)} /><span>Record tips<small>A tip is the guest's gift to the team: never on the bill, never taxed.</small></span></label>
      <label>Largest discount a cashier may give without a manager (%)<input value={cashierLimit} onChange={event => setCashierLimit(event.target.value)} inputMode="decimal" aria-invalid={cashierLimitBp === null || cashierLimitBp > 10000} data-testid="cashier-limit" /><small>0: only owners and managers give discounts.</small></label>
      <div className="staff-form-pair"><label>Bill number prefix<input value={form.invoice_prefix} onChange={event => set('invoice_prefix', event.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 4))} required data-testid="invoice-prefix" /><small data-testid="next-invoice-number">{form.invoice_prefix !== saved.invoice_prefix ? 'A new prefix starts a new series at 000001.' : loaded.next_invoice_number ? `Next bill: ${loaded.next_invoice_number}` : 'Numbers start when the legal profile is saved.'}</small></label>
        <label>Credit note prefix<input value={form.credit_note_prefix} onChange={event => set('credit_note_prefix', event.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 4))} required aria-invalid={form.invoice_prefix === form.credit_note_prefix} /><small>{form.invoice_prefix === form.credit_note_prefix ? 'Must differ from the bill prefix.' : loaded.next_credit_note_number ? `Next credit note: ${loaded.next_credit_note_number}` : ''}</small></label></div>
      <div className="staff-form-pair"><label>Print bills as<select value={form.default_bill_template} onChange={event => set('default_bill_template', event.target.value as BillTemplate)}><option value="THERMAL_80">80 mm receipt</option><option value="A4">A4 page</option></select></label>
        <label>Business day starts at<input type="time" value={form.day_start.slice(0, 5)} onChange={event => set('day_start', event.target.value)} required /><small>Open past midnight? Choose a time when you are closed.</small></label></div>
      <label>Shared bill links work for (days)<input type="number" min="1" max="90" value={form.share_link_days} onChange={event => set('share_link_days', Number(event.target.value))} required /></label>
      <label className="bs-check"><input type="checkbox" checked={form.einvoice_applicable} onChange={event => set('einvoice_applicable', event.target.checked)} /><span>This business must issue e-invoices to registered buyers<small>DineBridge then refuses bills that carry a buyer's GSTIN: those must come from your e-invoicing system.</small></span></label>
      {error && <div className="staff-alert error" role="alert">{error}</div>}
      {canEdit && <button className="staff-primary" disabled={busy || invalid} data-testid="save-billing-settings">{busy ? 'Saving…' : 'Save tax and billing'}</button>}
    </fieldset></form>
    {!canEdit && error && <div className="staff-alert error" role="alert">{error}</div>}
  </section>
}
```

- [ ] **Step 4: `frontend/src/staff/BillingSetup.tsx`**

```tsx
import { useState } from 'react'
import BillingSettingsPanel from './BillingSettings'
import LegalProfilePanel from './LegalProfile'
import type { Outlet } from './types'
import './billing-setup.css'

// The two billing panels of Settings. Saving the legal profile changes what the other panel may
// offer (the switch, the next number), so it reloads.
export default function BillingSetup({ outlet, outlets, onChanged, onNotify }: {
  outlet: Outlet; outlets: Outlet[]; onChanged: () => void; onNotify: (message: string, kind?: 'success' | 'error') => void
}) {
  const [reloadKey, setReloadKey] = useState(0)
  const canEdit = outlet.roles.includes('OWNER')
  return <>
    <LegalProfilePanel key={`profile-${outlet.id}`} outlet={outlet} outlets={outlets} canEdit={canEdit} onNotify={onNotify} onSaved={() => { setReloadKey(value => value + 1); onChanged() }} />
    <BillingSettingsPanel key={`settings-${outlet.id}`} outletId={outlet.id} canEdit={canEdit} reloadKey={reloadKey} onChanged={onChanged} onNotify={onNotify} />
  </>
}
```

- [ ] **Step 5: `frontend/src/staff/billing-setup.css`**

```css
.bs-panel{grid-column:1/-1}
.bs-columns{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(220px,1fr);gap:22px;align-items:start}
.bs-form fieldset{border:0;margin:0;padding:0;min-width:0;display:grid;gap:14px}
.bs-form label small,.bs-check small,.bs-rows small{display:block;margin-top:4px;font-size:12px;font-weight:400;color:#66736a}
.bs-note{margin:0;font-size:13px;color:#66736a}
.bs-warning,.bs-notice{margin:0;padding:12px 14px;border-radius:12px;background:#fdf3e1;border:1px solid #f0d9a8;font-size:13px;line-height:1.5;color:#5d4a1c}
.bs-notice{display:grid;gap:10px}
.bs-notice p{margin:0}
.bs-choices{display:grid;gap:8px}
/* .bs-panel in front: staff.css is imported after this file and styles every label of a staff form. */
.bs-panel .bs-choices label,.bs-panel label.bs-check{display:flex;align-items:flex-start;gap:10px;min-height:44px;margin:0;cursor:pointer}
.bs-panel .bs-choices label{padding:10px 12px;border:1px solid #e3e6dc;border-radius:12px}
.bs-panel .bs-choices label.chosen{border-color:#263b32;background:#f3f6ef}
.bs-panel .bs-form label{margin:0}
.bs-choices input,.bs-check input{width:20px;height:20px;margin-top:2px;flex:none}
.bs-choices small{display:block;font-size:12px;color:#66736a}
.bs-rows{display:grid;gap:8px}
.bs-row{display:grid;grid-template-columns:1fr 1fr auto;gap:8px}
.bs-missing{margin:0 0 14px;padding:10px 14px 10px 30px;border-radius:12px;background:#f3f1eb;font-size:13px;color:#526159}
.bs-preview{display:grid;gap:3px;justify-items:center;text-align:center;padding:18px 14px;border:1px dashed #c9cfc0;border-radius:12px;background:#fff;font-size:12px;color:#3c4a41;position:sticky;top:16px}
.bs-preview strong{font-size:17px}
.bs-preview b{margin-top:8px;font-size:13px;letter-spacing:.08em;text-transform:uppercase}
.bs-preview .staff-kicker{margin-bottom:8px}
@media(max-width:820px){.bs-columns{grid-template-columns:1fr}.bs-preview{position:static}.bs-row{grid-template-columns:1fr}}
```

- [ ] **Step 6: Edit `frontend/src/StaffApp.tsx`**

1. Find (occurs once):

```tsx
import FloorView from './staff/FloorView'
```

Replace with:

```tsx
import BillingSetup from './staff/BillingSetup'
import FloorView from './staff/FloorView'
```

2. Find (occurs once):

```tsx
<button className="staff-primary" disabled={busy}>Save branding</button></form></section></div> :
```

Replace with:

```tsx
<button className="staff-primary" disabled={busy}>Save branding</button></form></section><BillingSetup outlet={outlet} outlets={outlets} onChanged={() => void refresh(outletId, true)} onNotify={(message, kind) => kind === 'error' ? setError(message) : setNotice(message)} /></div> :
```

The second edit puts the two panels inside the settings grid, after "Restaurant identity"; `.bs-panel` spans both columns. `onChanged` refetches the portal's snapshots, the public config among them, which is how the Tables screen learns in Task 18 that the outlet's billing mode changed.

- [ ] **Step 7: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors.

Checked while writing this plan: both anchors occur exactly once in the `phase3-frontend` `StaffApp.tsx` after Task 15, and `tsc -b` passed with the five new files. `gstinCheckChar('27AAPFU0939F1Z')` printed `V` (the published sample), `gstinCheckChar('29ABCDE1234F1Z')` `W`, and `gstinProblem` named the check character for `29ABCDE1234F1ZX` and the state for `29ABCDE1234F1ZW` with state `27`. **Unverified:** the panels have not been rendered against an API (the routes are Task 6); the first proof is the first test of `08-billing.spec.ts` (Task 20).

- [ ] **Step 8: Manual checks**

As an owner, Settings shows "Legal profile" and "Tax and billing" under the two existing panels. Typing a GSTIN with a wrong last character shows the check-character message and disables Save; the right one fills State and PAN. Choosing "Not registered under GST" hides the GSTIN and the preview shows "Bill" instead of "Tax Invoice"; "Composition scheme" puts the composition sentence first in the preview. Ticking "This outlet serves alcohol" shows the instruction. "Bill from DineBridge" is greyed out with the list of what is missing until the profile and the default tax category are saved. Ticking "Allow a voluntary service charge" shows the notice, and Save stays disabled until a percentage is entered and the acknowledgement is ticked. As a manager both forms are read-only and say that only an owner can change them. At 390 px wide the preview moves below the form and nothing scrolls sideways.

- [ ] **Step 9: Commit**

```bash
git add frontend/src/staff/gstin.ts frontend/src/staff/LegalProfile.tsx frontend/src/staff/BillingSettings.tsx frontend/src/staff/BillingSetup.tsx frontend/src/staff/billing-setup.css frontend/src/StaffApp.tsx
git commit -m "feat(staff): legal profile and tax and billing settings; the switch to bill from DineBridge"
```

---

### Task 17: Tax category in the menu editor

The dish form gains "Tax category". Almost every dish stays on "Outlet default", and the form says why an explicit choice is rarely right: menu items belong to the brand, so a category chosen here applies at every outlet of the brand, including one inside a hotel that is taxed at 18%. The categories and the outlet's default arrive with the catalogue (`tax_categories`, `default_tax_category_id`, Task 6), so the first option can name the default rate.

A new dish is created by `POST …/quick-items`, which takes no tax category; when one was chosen the form sets it with a `PATCH` of the new item straight afterwards.

**Files:**
- Modify: `frontend/src/MenuStudio.tsx`, `frontend/src/menu-studio.css`, `frontend/src/StaffApp.tsx`

- [ ] **Step 1: Edit `frontend/src/MenuStudio.tsx`**

1. Find (occurs once):

```tsx
import { api } from './api'
```

Replace with:

```tsx
import { api } from './api'
import type { TaxCategory } from './billing/types'
import { percent } from './money'
```

2. Find (occurs once):

```tsx
  primary_image_url: string | null
}
```

Replace with:

```tsx
  primary_image_url: string | null; tax_category_id: string | null
}
```

3. Find (occurs once):

```tsx
export default function MenuStudio({ outlet, catalogue, onChanged, onNotify }: { outlet: Outlet; catalogue: CatalogueRow[];
```

Replace with:

```tsx
export default function MenuStudio({ outlet, catalogue, taxCategories, defaultTaxCategoryId, onChanged, onNotify }: { outlet: Outlet; catalogue: CatalogueRow[]; taxCategories: TaxCategory[]; defaultTaxCategoryId: string | null;
```

4. Find (occurs once):

```tsx
  const [itemDiet, setItemDiet] = useState('VEGETARIAN')
```

Replace with:

```tsx
  const [itemDiet, setItemDiet] = useState('VEGETARIAN')
  // '' is "outlet default": the dish has no tax category of its own.
  const [itemTax, setItemTax] = useState('')
```

5. Find (occurs once):

```tsx
setItemDiet('VEGETARIAN'); setItemPrice('');
```

Replace with:

```tsx
setItemDiet('VEGETARIAN'); setItemTax(''); setItemPrice('');
```

6. Find (occurs once):

```tsx
setItemDiet(row.dietary_type || 'UNSPECIFIED');
```

Replace with:

```tsx
setItemDiet(row.dietary_type || 'UNSPECIFIED'); setItemTax(row.tax_category_id || '');
```

7. Find (occurs once):

```tsx
description: itemDescription.trim(), dietary_type: itemDiet })
```

Replace with:

```tsx
description: itemDescription.trim(), dietary_type: itemDiet, tax_category_id: itemTax || null })
```

8. Find (occurs once):

```tsx
id = created.item.id; setEditingItemId(id)
```

Replace with:

```tsx
id = created.item.id; setEditingItemId(id)
        // quick-items creates the dish on the outlet default; an explicit category is set on the item.
        if (itemTax) await api.patch(`/api/v1/staff/items/${id}`, { tax_category_id: itemTax })
```

9. Find (occurs once):

```tsx
<div className="menu-dialog-grid three"><label><span>Dietary type
```

Replace with:

```tsx
<label className="menu-tax-field"><span>Tax category</span><select value={itemTax} onChange={event => setItemTax(event.target.value)} data-testid="item-tax-category"><option value="">{defaultTax ? `Outlet default (${percent(defaultTax.rate_bp)})` : 'Outlet default'}</option>{taxCategories.filter(category => category.active || category.id === itemTax).map(category => <option key={category.id} value={category.id}>{category.name} ({percent(category.rate_bp)})</option>)}</select><small>Leave on “Outlet default” unless this dish is taxed differently. A category chosen here applies at every outlet of the brand.</small></label><div className="menu-dialog-grid three"><label><span>Dietary type
```

10. Find (occurs once):

```tsx
  const primaryOffering = editedRows.find(row => row.offering_id) || editedRows.find(row => row.variant_id)
```

Replace with:

```tsx
  const primaryOffering = editedRows.find(row => row.offering_id) || editedRows.find(row => row.variant_id)
  const defaultTax = taxCategories.find(category => category.id === defaultTaxCategoryId)
```

- [ ] **Step 2: Edit `frontend/src/menu-studio.css`**

1. Append at the end of the file:

```css
.menu-dialog-form .menu-tax-field small{font-size:12px;font-weight:400;line-height:1.4;color:#66736a}
```

- [ ] **Step 3: Edit `frontend/src/StaffApp.tsx`**

1. Find (occurs once):

```tsx
import type { Config, Order } from './types'
```

Replace with:

```tsx
import type { Config, Order } from './types'
import type { TaxCategory } from './billing/types'
```

2. Find (occurs once):

```tsx
  const [catalogue, setCatalogue] = useState<CatalogueRow[]>([])
```

Replace with:

```tsx
  const [catalogue, setCatalogue] = useState<CatalogueRow[]>([])
  const [taxCategories, setTaxCategories] = useState<TaxCategory[]>([])
  const [defaultTaxCategoryId, setDefaultTaxCategoryId] = useState<string | null>(null)
```

3. Find (occurs once):

```tsx
const data = await api.get<{ items: CatalogueRow[] }>(`/api/v1/staff/outlets/${id}/catalogue`)
        setCatalogue(data.items)
```

Replace with:

```tsx
const data = await api.get<{ items: CatalogueRow[]; tax_categories: TaxCategory[]; default_tax_category_id: string | null }>(`/api/v1/staff/outlets/${id}/catalogue`)
        setCatalogue(data.items); setTaxCategories(data.tax_categories); setDefaultTaxCategoryId(data.default_tax_category_id)
```

4. Find (occurs once):

```tsx
<MenuStudio key={outletId} outlet={outlet} catalogue={catalogue}
```

Replace with:

```tsx
<MenuStudio key={outletId} outlet={outlet} catalogue={catalogue} taxCategories={taxCategories} defaultTaxCategoryId={defaultTaxCategoryId}
```

- [ ] **Step 4: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors. `Property 'taxCategories' is missing` means the last edit of Step 3 was skipped.

Checked while writing this plan: every anchor of Steps 1 and 3 occurs exactly once in the files as they stand after Task 16, and `tsc -b` passed. **Unverified:** the select has not been used against an API.

- [ ] **Step 5: Manual checks**

Menu → edit a dish: "Tax category" shows "Outlet default (5%)" (the outlet's saved default; "Outlet default" alone before one is chosen in Settings), then the active categories with their rates. Choose "Restaurant service 18% (specified premises)", save, reopen the dish: it is still selected, and `GET /api/v1/staff/outlets/<id>/catalogue` shows the item's `tax_category_id`. Set it back to "Outlet default": the item's `tax_category_id` is `null` again. Add a new dish with an explicit category: the dish is created and carries the category.

- [ ] **Step 6: Commit**

```bash
git add frontend/src/MenuStudio.tsx frontend/src/menu-studio.css frontend/src/StaffApp.tsx
git commit -m "feat(menu): a dish can name its tax category; the outlet default stays the norm"
```

---

### Task 18: The visit panel: estimate, issue, payment, the day's bills

The cashier's Tables screen is where a visit becomes a bill. Which flow a table gets follows the outlet's billing mode in the public config (`config.billing.mode`, refetched with every refresh of the portal): in `EXTERNAL` mode the panel is exactly what it was, external-bill form included; in `DINEBRIDGE` mode `VisitBill` takes its place and the form is gone.

`VisitBill` shows one thing, the answer of `GET /staff/visits/{id}/bill`, and refetches it on every refresh of the portal (`tick`), so a bill issued or paid at another till appears here through the event stream:

| What the answer says | Shown | Actions |
|---|---|---|
| Visit `OPEN`, no bill | The estimate, labelled "Estimate", and the visit's adjustments | Discount, complimentary or service charge; Start checkout |
| Visit `CHECKOUT`, no bill | The estimate, what blocks an issue, the adjustments | Adjustments; "Bill in a company name" (buyer details, required from ₹50,000); **Issue bill** with `expected_total_paise`; Back to ordering; "Close without a bill" for a manager when nothing is billable |
| Bill `ISSUED` | The bill, its number, paid and due | **Take payment**; Print (80 mm), Download (A4); Share; Add tip; Cancel bill (manager, reason); Reverse a tender (manager) |
| Bill `PAID` (from the Bills list: the table has closed) | The bill, its tenders, tips | Print, Download, Share; Add tip; Credit note (manager); Reverse a tender with its replacement (manager) |
| Earlier `VOID` bills | "Previous bills" with the reason | Download |

Who may do what is decided by the API (Tasks 7 to 10); the screen only hides what would be refused: `canBill` is owner, manager or cashier, `canManage` is owner or manager, and a cashier is offered the service charge and, when the outlet allows it, a percentage off the bill up to the limit. Every request goes through `act` (Task 13 of phase 3), which refetches the snapshots whether the request worked or not: after a 409 `BILL_CHANGED` or `OVERPAYMENT` the panel shows what is true now and the person tries again.

Every request that records money (payment, reversal, tip, credit note) carries an `Idempotency-Key` made when its sheet opens (`useState(() => crypto.randomUUID())`), so pressing the button twice, or a retry after a lost answer, records it once.

**Files:**
- Create: `frontend/src/staff/PaymentSheet.tsx`, `frontend/src/staff/BillDialogs.tsx`, `frontend/src/staff/VisitBill.tsx`, `frontend/src/staff/BillsList.tsx`, `frontend/src/staff/visit-bill.css`
- Modify: `frontend/src/StaffApp.tsx`

- [ ] **Step 1: `frontend/src/staff/PaymentSheet.tsx`**

One tender, pre-filled with what is due, or several. "Cash received" exists only to show the change: what is sent is the amount applied to the bill, never the note handed over. The confirm button reads "Record ₹2,577.00 and close table" when the tenders settle the bill, and "Record ₹1,500.00" for a part payment. A tip travels with the cash tender when there is one, otherwise with the first tender.

```tsx
import { useState, type FormEvent } from 'react'
import StaffModal from '../StaffModal'
import { METHOD_LABEL, type Bill, type PaymentMethod, type VisitBill } from '../billing/types'
import { paiseFrom, rupees } from '../money'

type Tender = { method: PaymentMethod; amount: string; reference: string }
export type PaymentBody = {
  tenders: { method: PaymentMethod; amount_paise: number; reference: string }[]
  tip?: { amount_paise: number; tender_no: number; staff_user_id?: string }
}
const METHODS: PaymentMethod[] = ['CASH', 'UPI_OFFLINE', 'CARD_OFFLINE', 'OTHER']
const plain = (paise: number) => (paise / 100).toFixed(2)

// Take payment for an issued bill: one tender or several. Only what is applied to the bill is
// sent; money above it is change (shown, never stored) or a tip (its own row, never on the bill).
export default function PaymentSheet({ bill, tipEnabled, servedBy, staff, busy, onClose, onSubmit }: {
  bill: Bill; tipEnabled: boolean; servedBy: VisitBill['served_by']; staff: VisitBill['staff']; busy: boolean
  onClose: () => void; onSubmit: (body: PaymentBody, idempotencyKey: string) => void
}) {
  // One key for this sheet: a retry of the same sheet can never record the money twice.
  const [key] = useState(() => crypto.randomUUID())
  const [tenders, setTenders] = useState<Tender[]>([{ method: 'CASH', amount: plain(bill.due_paise), reference: '' }])
  const [received, setReceived] = useState('')
  const [tip, setTip] = useState('')
  const [tipFor, setTipFor] = useState('')

  const amounts = tenders.map(tender => paiseFrom(tender.amount))
  const sum = amounts.reduce<number>((total, amount) => total + (amount || 0), 0)
  const left = bill.due_paise - sum
  const tipPaise = tip.trim() ? paiseFrom(tip) : 0
  const cashIndex = tenders.findIndex(tender => tender.method === 'CASH')
  const receivedPaise = received.trim() ? paiseFrom(received) : null
  const change = cashIndex >= 0 && receivedPaise !== null ? receivedPaise - (amounts[cashIndex] || 0) - (tipPaise || 0) : null
  const problem = amounts.some(amount => !amount) ? 'Enter an amount for every method.'
    : tenders.some(tender => tender.method === 'OTHER' && !tender.reference.trim()) ? 'Say what the other method is.'
      : left < 0 ? `That is ${rupees(-left)} more than is due. Money above the bill is change or a tip.`
        : tipPaise === null ? 'Enter the tip as an amount.'
          : change !== null && change < 0 ? 'The cash received is less than the cash amount.' : ''
  const change_ = (index: number, patch: Partial<Tender>) => setTenders(current => current.map((tender, at) => at === index ? { ...tender, ...patch } : tender))

  function submit(event: FormEvent) {
    event.preventDefault()
    if (problem) return
    onSubmit({
      tenders: tenders.map((tender, index) => ({ method: tender.method, amount_paise: amounts[index]!, reference: tender.reference.trim() })),
      ...(tipPaise ? { tip: { amount_paise: tipPaise, tender_no: Math.max(cashIndex, 0) + 1, ...(tipFor ? { staff_user_id: tipFor } : {}) } } : {}),
    }, key)
  }

  return <StaffModal title={`Take payment · ${bill.invoice_number}`} onClose={onClose} wide>
    <form className="staff-dialog-form vb-pay" onSubmit={submit} data-testid="payment-sheet">
      <div className="vb-due"><span>Due</span><strong data-testid="payment-due">{rupees(bill.due_paise)}</strong></div>
      {tenders.map((tender, index) => <div className="vb-tender" key={index} data-testid="tender-row">
        <label><span>Method</span><select value={tender.method} onChange={event => change_(index, { method: event.target.value as PaymentMethod })} data-testid="tender-method">{METHODS.map(method => <option key={method} value={method}>{METHOD_LABEL[method]}</option>)}</select></label>
        <label><span>Amount (₹)</span><input value={tender.amount} onChange={event => change_(index, { amount: event.target.value })} inputMode="decimal" required aria-invalid={!amounts[index]} data-testid="tender-amount" /></label>
        <label><span>{tender.method === 'OTHER' ? 'Which method' : tender.method === 'CASH' ? 'Note (optional)' : 'Reference (optional)'}</span><input value={tender.reference} onChange={event => change_(index, { reference: event.target.value })} maxLength={100} data-testid="tender-reference" /></label>
        {tenders.length > 1 && <button type="button" className="staff-secondary" onClick={() => setTenders(current => current.filter((_, at) => at !== index))} aria-label={`Remove method ${index + 1}`}>Remove</button>}
      </div>)}
      <button type="button" className="staff-secondary vb-action" disabled={left <= 0} onClick={() => setTenders(current => [...current, { method: 'UPI_OFFLINE', amount: plain(Math.max(left, 0)), reference: '' }])} data-testid="add-tender">Add another method</button>
      {left > 0 && <p className="vb-hint" data-testid="payment-left">{rupees(left)} will still be due after this.</p>}
      {cashIndex >= 0 && <label><span>Cash received (₹, optional)</span><input value={received} onChange={event => setReceived(event.target.value)} inputMode="decimal" data-testid="cash-received" />
        {change !== null && change >= 0 && <small className="vb-change" data-testid="cash-change">Change to give back: {rupees(change)}</small>}</label>}
      {tipEnabled && <div className="vb-tip"><label><span>Tip (₹, optional)</span><input value={tip} onChange={event => setTip(event.target.value)} inputMode="decimal" data-testid="tip-amount" /><small>A gift to the team. It is not part of the bill and is not taxed.</small></label>
        <label><span>Tip is for</span><select value={tipFor} onChange={event => setTipFor(event.target.value)} data-testid="tip-for"><option value="">Served staff (automatic){servedBy.length ? `: ${servedBy.map(person => person.full_name.split(' ')[0]).join(', ')}` : ''}</option>{staff.map(person => <option key={person.user_id} value={person.user_id}>{person.full_name}</option>)}</select></label></div>}
      {problem && <small className="staff-field-error" role="alert" data-testid="payment-problem">{problem}</small>}
      <div className="staff-modal-actions"><button type="button" className="staff-secondary vb-action" onClick={onClose}>Cancel</button>
        <button className="staff-primary vb-action" disabled={busy || !!problem} data-testid="confirm-payment">{left === 0 ? `Record ${rupees(sum)} and close table` : `Record ${rupees(sum)}`}</button></div>
    </form>
  </StaffModal>
}
```

- [ ] **Step 2: `frontend/src/staff/BillDialogs.tsx`**

The small dialogs of the panel: add an adjustment, cancel a bill, reverse a tender, credit note, tip, share. A reason is asked wherever the API requires one (3 characters or more).

```tsx
import { useState, type FormEvent, type ReactNode } from 'react'
import { QRCodeSVG } from 'qrcode.react'
import StaffModal from '../StaffModal'
import { METHOD_LABEL, type AdjustmentKind, type Bill, type BillLine, type Payment, type PaymentMethod, type VisitBill } from '../billing/types'
import { basisPointsFrom, paiseFrom, percent, rupees } from '../money'

const METHODS: PaymentMethod[] = ['CASH', 'UPI_OFFLINE', 'CARD_OFFLINE', 'OTHER']
export const KIND_LABEL: Record<AdjustmentKind, string> = {
  BILL_DISCOUNT: 'Discount on the bill', LINE_DISCOUNT: 'Discount on one item', COMPLIMENTARY: 'Complimentary item', SERVICE_CHARGE: 'Service charge (voluntary)',
}

function Dialog({ title, testId, submitLabel, busy, disabled, onClose, onSubmit, children }: {
  title: string; testId: string; submitLabel: string; busy: boolean; disabled?: boolean; onClose: () => void; onSubmit: () => void; children: ReactNode
}) {
  return <StaffModal title={title} onClose={onClose}>
    <form className="staff-dialog-form" data-testid={testId} onSubmit={(event: FormEvent) => { event.preventDefault(); if (!disabled) onSubmit() }}>
      {children}
      <div className="staff-modal-actions"><button type="button" className="staff-secondary vb-action" onClick={onClose}>Cancel</button><button className="staff-primary vb-action" disabled={busy || disabled} data-testid={`${testId}-submit`}>{submitLabel}</button></div>
    </form>
  </StaffModal>
}

// Which adjustments this person may add: everything for owners and managers; for a cashier the
// service charge, and a percentage off the bill up to the outlet's limit.
export function kindsFor(canManage: boolean, settings: VisitBill['settings'], active: AdjustmentKind[]): AdjustmentKind[] {
  const kinds: AdjustmentKind[] = []
  if (settings.service_charge_enabled && !active.includes('SERVICE_CHARGE')) kinds.push('SERVICE_CHARGE')
  if ((canManage || settings.cashier_discount_limit_bp > 0) && !active.includes('BILL_DISCOUNT')) kinds.push('BILL_DISCOUNT')
  if (canManage) kinds.push('LINE_DISCOUNT', 'COMPLIMENTARY')
  return kinds
}

export function AdjustmentDialog({ kinds, lines, canManage, settings, busy, onClose, onSubmit }: {
  kinds: AdjustmentKind[]; lines: BillLine[]; canManage: boolean; settings: VisitBill['settings']; busy: boolean
  onClose: () => void; onSubmit: (body: Record<string, unknown>) => void
}) {
  const [kind, setKind] = useState<AdjustmentKind>(kinds[0])
  const [lineId, setLineId] = useState(lines[0]?.order_line_id || '')
  const [method, setMethod] = useState<'PERCENT' | 'FIXED'>('PERCENT')
  const [value, setValue] = useState('')
  const [units, setUnits] = useState('1')
  const [reason, setReason] = useState('')
  const discount = kind === 'BILL_DISCOUNT' || kind === 'LINE_DISCOUNT'
  const onLine = kind === 'LINE_DISCOUNT' || kind === 'COMPLIMENTARY'
  const line = lines.find(entry => entry.order_line_id === lineId)
  const basisPoints = method === 'PERCENT' ? basisPointsFrom(value) : null
  const paise = method === 'FIXED' ? paiseFrom(value) : null
  const overLimit = !canManage && kind === 'BILL_DISCOUNT' && (basisPoints || 0) > settings.cashier_discount_limit_bp
  const invalid = (discount && (method === 'PERCENT' ? !basisPoints || basisPoints > 10000 : !paise)) || overLimit
    || (onLine && !line) || (kind === 'COMPLIMENTARY' && (!Number.isInteger(Number(units)) || Number(units) < 1 || Number(units) > (line?.quantity || 0)))
    || (kind !== 'SERVICE_CHARGE' && reason.trim().length < 3)
  const body = () => kind === 'SERVICE_CHARGE' ? { kind }
    : kind === 'COMPLIMENTARY' ? { kind, order_line_id: lineId, units: Number(units), reason: reason.trim() }
      : { kind, ...(onLine ? { order_line_id: lineId } : {}), method, ...(method === 'PERCENT' ? { value_bp: basisPoints } : { value_paise: paise }), reason: reason.trim() }
  return <Dialog title="Change the bill" testId="adjustment-dialog" submitLabel="Add" busy={busy} disabled={invalid} onClose={onClose} onSubmit={() => onSubmit(body())}>
    <label><span>What</span><select value={kind} onChange={event => setKind(event.target.value as AdjustmentKind)} data-testid="adjustment-kind">{kinds.map(option => <option key={option} value={option}>{KIND_LABEL[option]}</option>)}</select></label>
    {kind === 'SERVICE_CHARGE' && <p className="vb-hint" data-testid="service-charge-agreed">Add {percent(settings.service_charge_bp)} only if the guest has agreed to it. It is printed as “Service charge (voluntary)” and can be removed.</p>}
    {onLine && <label><span>Item</span><select value={lineId} onChange={event => setLineId(event.target.value)} data-testid="adjustment-line">{lines.map(entry => <option key={entry.order_line_id} value={entry.order_line_id}>{entry.quantity} × {entry.item_name} · {rupees(entry.gross_paise)}</option>)}</select></label>}
    {discount && <div className="staff-form-pair"><label><span>As</span><select value={method} onChange={event => { setMethod(event.target.value as 'PERCENT' | 'FIXED'); setValue('') }} disabled={!canManage} data-testid="adjustment-method"><option value="PERCENT">Percent</option><option value="FIXED">Amount (₹)</option></select></label>
      <label><span>{method === 'PERCENT' ? 'Percent off' : 'Amount off (₹)'}</span><input value={value} onChange={event => setValue(event.target.value)} inputMode="decimal" required autoFocus data-testid="adjustment-value" /></label></div>}
    {overLimit && <small className="staff-field-error">A cashier may give up to {percent(settings.cashier_discount_limit_bp)}. Ask a manager for more.</small>}
    {kind === 'COMPLIMENTARY' && <label><span>Units on the house</span><input type="number" min="1" max={line?.quantity || 1} value={units} onChange={event => setUnits(event.target.value)} required data-testid="adjustment-units" /></label>}
    {kind !== 'SERVICE_CHARGE' && <label><span>Reason (kept on record, not shown to the guest)</span><input value={reason} onChange={event => setReason(event.target.value)} minLength={3} maxLength={200} required data-testid="adjustment-reason" /></label>}
  </Dialog>
}

// Cancel an issued bill before payment. The number stays used; the next bill takes the next one.
export function VoidDialog({ bill, busy, onClose, onSubmit }: { bill: Bill; busy: boolean; onClose: () => void; onSubmit: (reason: string) => void }) {
  const [reason, setReason] = useState('')
  return <Dialog title={`Cancel bill ${bill.invoice_number}`} testId="void-dialog" submitLabel="Cancel this bill" busy={busy} disabled={reason.trim().length < 3} onClose={onClose} onSubmit={() => onSubmit(reason.trim())}>
    <p className="vb-hint">The bill stays on record as cancelled and keeps its number. You can then change the order or its discounts and issue a new bill.</p>
    <label><span>Reason</span><input value={reason} onChange={event => setReason(event.target.value)} maxLength={300} required autoFocus data-testid="void-reason" /></label>
  </Dialog>
}

// Take back a tender recorded by mistake. On a paid bill the money must be re-recorded in the
// same step, so the bill never stops being paid.
export function ReverseDialog({ bill, payment, busy, onClose, onSubmit }: {
  bill: Bill; payment: Payment; busy: boolean; onClose: () => void; onSubmit: (body: Record<string, unknown>, idempotencyKey: string) => void
}) {
  const [key] = useState(() => crypto.randomUUID())
  const [reason, setReason] = useState('')
  const [method, setMethod] = useState<PaymentMethod>(payment.method === 'CASH' ? 'UPI_OFFLINE' : 'CASH')
  const [reference, setReference] = useState('')
  const paid = bill.status === 'PAID'
  return <Dialog title={`Reverse ${METHOD_LABEL[payment.method]} ${rupees(payment.amount_paise)}`} testId="reverse-dialog" submitLabel="Reverse" busy={busy}
    disabled={reason.trim().length < 3 || (paid && method === 'OTHER' && !reference.trim())} onClose={onClose}
    onSubmit={() => onSubmit({ reason: reason.trim(), ...(paid ? { replacement: { method, reference: reference.trim() } } : {}) }, key)}>
    <label><span>Reason</span><input value={reason} onChange={event => setReason(event.target.value)} maxLength={300} required autoFocus data-testid="reverse-reason" /></label>
    {paid && <><p className="vb-hint">This bill is paid, so say how the {rupees(payment.amount_paise)} was really paid.</p>
      <div className="staff-form-pair"><label><span>Paid by</span><select value={method} onChange={event => setMethod(event.target.value as PaymentMethod)} data-testid="replacement-method">{METHODS.map(option => <option key={option} value={option}>{METHOD_LABEL[option]}</option>)}</select></label>
        <label><span>{method === 'OTHER' ? 'Which method' : 'Reference (optional)'}</span><input value={reference} onChange={event => setReference(event.target.value)} maxLength={100} /></label></div></>}
  </Dialog>
}

// After payment the only correction is a full credit note: the whole bill is reversed and refunded.
export function CreditNoteDialog({ bill, busy, onClose, onSubmit }: {
  bill: Bill; busy: boolean; onClose: () => void; onSubmit: (body: Record<string, unknown>, idempotencyKey: string) => void
}) {
  const [key] = useState(() => crypto.randomUUID())
  const [reason, setReason] = useState('')
  const [method, setMethod] = useState<PaymentMethod>('CASH')
  const [reference, setReference] = useState('')
  return <Dialog title={`Credit note for ${bill.invoice_number}`} testId="credit-note-dialog" submitLabel={`Refund ${rupees(bill.total_paise)}`} busy={busy}
    disabled={reason.trim().length < 3 || (method === 'OTHER' && !reference.trim())} onClose={onClose}
    onSubmit={() => onSubmit({ reason: reason.trim(), refunds: bill.total_paise > 0 ? [{ method, amount_paise: bill.total_paise, reference: reference.trim() }] : [] }, key)}>
    <p className="vb-hint">A credit note reverses the whole bill and gets its own number. The table stays closed. Refund the guest {rupees(bill.total_paise)} first.</p>
    <label><span>Reason</span><input value={reason} onChange={event => setReason(event.target.value)} maxLength={300} required autoFocus data-testid="credit-note-reason" /></label>
    <div className="staff-form-pair"><label><span>Refunded by</span><select value={method} onChange={event => setMethod(event.target.value as PaymentMethod)} data-testid="refund-method">{METHODS.map(option => <option key={option} value={option}>{METHOD_LABEL[option]}</option>)}</select></label>
      <label><span>{method === 'OTHER' ? 'Which method' : 'Reference (optional)'}</span><input value={reference} onChange={event => setReference(event.target.value)} maxLength={100} /></label></div>
  </Dialog>
}

export function TipDialog({ servedBy, staff, busy, onClose, onSubmit }: {
  servedBy: VisitBill['served_by']; staff: VisitBill['staff']; busy: boolean; onClose: () => void; onSubmit: (body: Record<string, unknown>, idempotencyKey: string) => void
}) {
  const [key] = useState(() => crypto.randomUUID())
  const [amount, setAmount] = useState('')
  const [method, setMethod] = useState<PaymentMethod>('CASH')
  const [tipFor, setTipFor] = useState('')
  const paise = paiseFrom(amount)
  return <Dialog title="Record a tip" testId="tip-dialog" submitLabel="Record tip" busy={busy} disabled={!paise} onClose={onClose}
    onSubmit={() => onSubmit({ amount_paise: paise, method, ...(tipFor ? { staff_user_id: tipFor } : {}) }, key)}>
    <p className="vb-hint">A tip is the guest's gift to the team. It is not part of the bill and is not taxed.</p>
    <div className="staff-form-pair"><label><span>Amount (₹)</span><input value={amount} onChange={event => setAmount(event.target.value)} inputMode="decimal" required autoFocus data-testid="tip-dialog-amount" /></label>
      <label><span>Given by</span><select value={method} onChange={event => setMethod(event.target.value as PaymentMethod)}>{METHODS.filter(option => option !== 'OTHER').map(option => <option key={option} value={option}>{METHOD_LABEL[option]}</option>)}</select></label></div>
    <label><span>Tip is for</span><select value={tipFor} onChange={event => setTipFor(event.target.value)}><option value="">Served staff (automatic){servedBy.length ? `: ${servedBy.map(person => person.full_name.split(' ')[0]).join(', ')}` : ''}</option>{staff.map(person => <option key={person.user_id} value={person.user_id}>{person.full_name}</option>)}</select></label>
  </Dialog>
}

// A link that opens this one bill's PDF without signing in, as a QR code and as text to copy.
export function ShareDialog({ link, onClose, onRevoke }: { link: { url: string; expires_at: string }; onClose: () => void; onRevoke: () => void }) {
  const [copied, setCopied] = useState(false)
  async function copy() {
    try { await navigator.clipboard.writeText(link.url); setCopied(true) } catch { setCopied(false) }
  }
  return <StaffModal title="Share this bill" onClose={onClose}>
    <div className="staff-dialog-form vb-share" data-testid="share-dialog">
      <QRCodeSVG value={link.url} size={200} level="M" includeMargin />
      <label><span>Link to the PDF</span><input value={link.url} readOnly onFocus={event => event.target.select()} data-testid="share-url" /></label>
      <p className="vb-hint">Anyone with this link can open the bill until {new Date(link.expires_at).toLocaleDateString([], { dateStyle: 'medium' })}. Treat it like the bill itself.</p>
      <div className="staff-modal-actions"><button type="button" className="staff-secondary vb-action" onClick={onRevoke} data-testid="revoke-links">Stop every link to this bill</button><button type="button" className="staff-primary vb-action" onClick={() => void copy()} data-testid="copy-link">{copied ? 'Copied' : 'Copy link'}</button></div>
    </div>
  </StaffModal>
}
```

- [ ] **Step 3: `frontend/src/staff/VisitBill.tsx`**

```tsx
import { useEffect, useState } from 'react'
import { CreditCard, Download, Printer, Share2 } from 'lucide-react'
import { api, apiUrl } from '../api'
import BillView from '../billing/BillView'
import { METHOD_LABEL, type BillDetail, type BillTemplate, type Blocker, type Payment, type VisitAdjustment, type VisitBill as VisitBillData } from '../billing/types'
import { percent, rupees } from '../money'
import { AdjustmentDialog, CreditNoteDialog, KIND_LABEL, ReverseDialog, ShareDialog, TipDialog, VoidDialog, kindsFor } from './BillDialogs'
import PaymentSheet from './PaymentSheet'
import type { Act, StaffUser } from './types'
import './visit-bill.css'

const BLOCKER: Record<Blocker, string> = {
  BILLING_MODE_EXTERNAL: 'This outlet bills on its own system.',
  LEGAL_PROFILE_MISSING: 'The owner has not completed the legal profile in Settings.',
  TAX_SETTINGS_MISSING: 'The owner has not chosen a default tax category in Settings.',
  VISIT_NOT_IN_CHECKOUT: 'Start checkout to issue the bill.',
  OUTSTANDING_UNITS: 'Something is still in the kitchen or at the pass: serve or cancel every item first.',
  NO_BILLABLE_UNITS: 'Nothing on this table is billable.',
}
type Open = null | { kind: 'adjust' } | { kind: 'pay' } | { kind: 'void' } | { kind: 'credit' } | { kind: 'tip' }
  | { kind: 'reverse'; payment: Payment } | { kind: 'share'; link: { url: string; expires_at: string } }

const valueOf = (entry: VisitAdjustment) => entry.kind === 'COMPLIMENTARY' ? `${entry.units} on the house`
  : entry.value_bp != null ? percent(entry.value_bp) : rupees(entry.value_paise || 0)
export const pdfUrl = (billId: string, template: BillTemplate) => apiUrl(`/api/v1/staff/bills/${billId}/pdf?template=${template}`)

// The bill of one visit, from running estimate to paid bill. Everything shown comes from
// GET /staff/visits/{id}/bill, refetched on every `tick` (each refresh of the portal, so also on
// every stream event); every figure is the server's.
export default function VisitBill({ visitId, me, canBill, canManage, tick, busy, act, onChanged, onClosed }: {
  visitId: string; me: StaffUser; canBill: boolean; canManage: boolean; tick: number; busy: boolean; act: Act
  onChanged?: () => void; onClosed?: () => void
}) {
  const [data, setData] = useState<VisitBillData | null>(null)
  const [error, setError] = useState('')
  const [open, setOpen] = useState<Open>(null)
  const [buyerOpen, setBuyerOpen] = useState(false)
  const [buyer, setBuyer] = useState({ name: '', gstin: '', address: '' })

  useEffect(() => {
    let live = true
    api.get<VisitBillData>(`/api/v1/staff/visits/${visitId}/bill`).then(next => {
      if (!live) return
      setData(next); setError('')
      // Paid, perhaps at another till: the table is free again.
      if (onClosed && (next.visit_status === 'CLOSED' || next.visit_status === 'VOID')) onClosed()
    }).catch(failure => { if (live) setError((failure as Error).message) })
    return () => { live = false }
  }, [visitId, tick])
  useEffect(() => { setOpen(null); setBuyerOpen(false); setBuyer({ name: '', gstin: '', address: '' }) }, [visitId])

  if (error && !data) return <div className="staff-alert error" role="alert">{error}</div>
  if (!data) return <div className="staff-empty compact">Loading the bill…</div>

  // One request, then the fresh snapshots whether it worked or not: a 409 (the bill changed, or
  // someone else was paid first) must leave the screen showing what is true now.
  async function run<T>(work: () => Promise<T>, success: string) {
    const result = await act(work, success)
    if (result !== null) { setOpen(null); onChanged?.() }
    return result
  }
  const visit = `/api/v1/staff/visits/${visitId}`
  const { bill, preview } = data
  const ordering = data.visit_status === 'OPEN' || data.visit_status === 'CHECKOUT'
  const blockers = data.blockers.filter(code => !(code === 'VISIT_NOT_IN_CHECKOUT' && data.visit_status === 'OPEN'))
  const kinds = kindsFor(canManage, data.settings, data.adjustments.filter(entry => !entry.order_line_id).map(entry => entry.kind))
  const buyerMissing = data.buyer_details_required && (!buyer.name.trim() || !buyer.address.trim())
  const lineName = (id: string | null) => preview?.lines.find(line => line.order_line_id === id)?.item_name

  function issue() {
    if (!preview) return
    void run(() => api.post<VisitBillData>(`${visit}/bill`, {
      expected_total_paise: preview.total_paise,
      ...(buyer.name.trim() ? { buyer_name: buyer.name.trim() } : {}), ...(buyer.gstin.trim() ? { buyer_gstin: buyer.gstin.trim().toUpperCase() } : {}),
      ...(buyer.address.trim() ? { buyer_address: buyer.address.trim() } : {}),
    }), 'Bill issued.')
  }
  async function share() {
    if (!bill) return
    const link = await act(() => api.post<{ url: string; expires_at: string }>(`/api/v1/staff/bills/${bill.id}/share-links`, {}))
    if (link) setOpen({ kind: 'share', link })
  }

  return <div className="vb" data-testid="visit-bill" data-state={bill ? bill.status : data.visit_status}>
    {error && <div className="staff-alert error" role="alert">{error}</div>}
    {!bill && <>
      {preview ? <BillView figures={preview} estimate /> : <div className="staff-empty compact" data-testid="no-estimate">{blockers.length ? BLOCKER[blockers[0]] : 'Nothing to bill yet.'}</div>}
      {preview && <p className="vb-hint">An estimate until the bill is issued: it follows the order and the changes below.</p>}
      {data.adjustments.length > 0 && <ul className="vb-adjustments" data-testid="adjustments">{data.adjustments.map(entry => <li key={entry.id} data-testid="adjustment-row">
        <span><strong>{KIND_LABEL[entry.kind]}{entry.order_line_id ? ` · ${lineName(entry.order_line_id) || 'item'}` : ''} · {valueOf(entry)}</strong><small>{entry.created_by_name}{entry.reason ? ` · ${entry.reason}` : ''}</small></span>
        {ordering && canBill && (canManage || entry.created_by_id === me.id) && <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={() => void run(() => api.delete<VisitBillData>(`/api/v1/staff/adjustments/${entry.id}`), 'Removed.')} data-testid="remove-adjustment">Remove</button>}
      </li>)}</ul>}
      {preview && blockers.length > 0 && data.visit_status === 'CHECKOUT' && <ul className="vb-blockers" data-testid="blockers">{blockers.map(code => <li key={code}>{BLOCKER[code]}</li>)}</ul>}
      {canBill && ordering && <div className="vb-actions">
        {preview && kinds.length > 0 && <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={() => setOpen({ kind: 'adjust' })} data-testid="add-adjustment">Discount, complimentary or service charge</button>}
        {data.visit_status === 'OPEN' && <button type="button" className="staff-primary vb-action" disabled={busy} onClick={() => void run(() => api.post(`${visit}/checkout`, {}), 'Checkout started.')} data-testid="start-checkout"><CreditCard size={17} /> Start checkout</button>}
        {data.visit_status === 'CHECKOUT' && <>
          <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={() => void run(() => api.post(`${visit}/cancel-checkout`, {}), 'Ordering resumed.')} data-testid="back-to-ordering">Back to ordering</button>
          <button type="button" className="staff-secondary vb-action" onClick={() => setBuyerOpen(!buyerOpen)} aria-expanded={buyerOpen || data.buyer_details_required} data-testid="buyer-toggle">Bill in a company name</button>
          {blockers.includes('NO_BILLABLE_UNITS') && canManage
            ? <button type="button" className="staff-primary vb-action" disabled={busy} onClick={() => { if (window.confirm('Close this table without a bill? Everything on it was cancelled.')) void run(() => api.post(`${visit}/close-empty`, {}), 'Table closed without a bill.') }} data-testid="close-empty">Close without a bill</button>
            : <button type="button" className="staff-primary vb-action" disabled={busy || !preview || blockers.length > 0 || buyerMissing} onClick={issue} data-testid="issue-bill">Issue bill{preview ? ` · ${rupees(preview.total_paise)}` : ''}</button>}
        </>}
      </div>}
      {data.visit_status === 'CHECKOUT' && (buyerOpen || data.buyer_details_required) && <div className="staff-dialog-form vb-buyer" data-testid="buyer-details">
        {data.buyer_details_required && <p className="vb-hint">This bill is ₹50,000 or more before tax: the buyer's name and address are required.</p>}
        <label><span>Buyer's name</span><input value={buyer.name} onChange={event => setBuyer({ ...buyer, name: event.target.value })} maxLength={200} data-testid="buyer-name" /></label>
        <label><span>Buyer's GSTIN (optional)</span><input value={buyer.gstin} onChange={event => setBuyer({ ...buyer, gstin: event.target.value.toUpperCase() })} maxLength={15} data-testid="buyer-gstin" /></label>
        <label><span>Buyer's address</span><input value={buyer.address} onChange={event => setBuyer({ ...buyer, address: event.target.value })} maxLength={500} data-testid="buyer-address" /></label>
      </div>}
    </>}
    {bill && <>
      <BillView figures={bill} bill={bill} />
      <div className="vb-actions">
        {bill.status === 'ISSUED' && canBill && <button type="button" className="staff-primary vb-action" disabled={busy} onClick={() => setOpen({ kind: 'pay' })} data-testid="take-payment"><CreditCard size={17} /> Take payment · {rupees(bill.due_paise)}</button>}
        <a className="staff-secondary vb-action" href={pdfUrl(bill.id, 'THERMAL_80')} target="_blank" rel="noreferrer" data-testid="print-bill"><Printer size={16} /> Print (80 mm)</a>
        <a className="staff-secondary vb-action" href={pdfUrl(bill.id, 'A4')} target="_blank" rel="noreferrer" data-testid="download-bill"><Download size={16} /> Download (A4)</a>
        {canBill && <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={() => void share()} data-testid="share-bill"><Share2 size={16} /> Share</button>}
        {canBill && data.settings.tip_enabled && <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={() => setOpen({ kind: 'tip' })} data-testid="add-tip">Add tip</button>}
        {bill.status === 'ISSUED' && canManage && <button type="button" className="staff-secondary vb-action danger" disabled={busy} onClick={() => setOpen({ kind: 'void' })} data-testid="void-bill">Cancel bill</button>}
        {bill.status === 'PAID' && canManage && !bill.credit_note && <button type="button" className="staff-secondary vb-action danger" disabled={busy} onClick={() => setOpen({ kind: 'credit' })} data-testid="credit-note">Credit note</button>}
      </div>
      {canManage && !bill.credit_note && bill.payments.some(payment => payment.amount_paise > 0 && !payment.reversed) && <ul className="vb-adjustments" data-testid="tenders">{bill.payments.filter(payment => payment.amount_paise > 0 && !payment.reversed).map(payment => <li key={payment.id}>
        <span><strong>{METHOD_LABEL[payment.method]} · {rupees(payment.amount_paise)}</strong><small>{payment.reference || new Date(payment.received_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</small></span>
        <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={() => setOpen({ kind: 'reverse', payment })} data-testid="reverse-payment">Reverse</button>
      </li>)}</ul>}
      {data.tips.filter(tip => tip.amount_paise > 0 && !tip.reversed).map(tip => <p className="vb-hint" key={tip.id} data-testid="tip-row">Tip {rupees(tip.amount_paise)} ({METHOD_LABEL[tip.method]}): {tip.shares.map(share => `${share.full_name.split(' ')[0]} ${rupees(share.amount_paise)}`).join(', ')}</p>)}
    </>}
    {data.previous_bills.length > 0 && <div className="vb-previous" data-testid="previous-bills"><span className="staff-kicker">PREVIOUS BILLS</span>{data.previous_bills.map(previous => <p key={previous.id}>
      <span><strong>{previous.invoice_number}</strong> · cancelled · {rupees(previous.total_paise)}<small>{previous.void_reason}</small></span>
      <a href={pdfUrl(previous.id, 'A4')} target="_blank" rel="noreferrer">Download</a>
    </p>)}</div>}

    {open?.kind === 'adjust' && preview && <AdjustmentDialog kinds={kinds} lines={preview.lines} canManage={canManage} settings={data.settings} busy={busy} onClose={() => setOpen(null)}
      onSubmit={body => void run(() => api.post<VisitBillData>(`${visit}/adjustments`, body), 'Bill updated.')} />}
    {open?.kind === 'pay' && bill && <PaymentSheet bill={bill} tipEnabled={data.settings.tip_enabled} servedBy={data.served_by} staff={data.staff} busy={busy} onClose={() => setOpen(null)}
      onSubmit={(body, key) => void run(() => api.post<BillDetail>(`/api/v1/staff/bills/${bill.id}/payments`, body, key), 'Payment recorded.')} />}
    {open?.kind === 'void' && bill && <VoidDialog bill={bill} busy={busy} onClose={() => setOpen(null)}
      onSubmit={reason => void run(() => api.post<BillDetail>(`/api/v1/staff/bills/${bill.id}/void`, { reason }), 'Bill cancelled. Issue a new one when the table is ready.')} />}
    {open?.kind === 'reverse' && bill && <ReverseDialog bill={bill} payment={open.payment} busy={busy} onClose={() => setOpen(null)}
      onSubmit={(body, key) => void run(() => api.post<BillDetail>(`/api/v1/staff/payments/${open.payment.id}/reverse`, body, key), 'Payment reversed.')} />}
    {open?.kind === 'credit' && bill && <CreditNoteDialog bill={bill} busy={busy} onClose={() => setOpen(null)}
      onSubmit={(body, key) => void run(() => api.post<BillDetail>(`/api/v1/staff/bills/${bill.id}/credit-note`, body, key), 'Credit note issued.')} />}
    {open?.kind === 'tip' && bill && <TipDialog servedBy={data.served_by} staff={data.staff} busy={busy} onClose={() => setOpen(null)}
      onSubmit={(body, key) => void run(() => api.post<BillDetail>(`/api/v1/staff/bills/${bill.id}/tips`, body, key), 'Tip recorded.')} />}
    {open?.kind === 'share' && bill && <ShareDialog link={open.link} onClose={() => setOpen(null)}
      onRevoke={() => void run(() => api.delete(`/api/v1/staff/bills/${bill.id}/share-links`), 'Every link to this bill has stopped working.')} />}
  </div>
}
```

The PDF buttons are plain links to `GET /staff/bills/{id}/pdf` (Task 12) that open in a new tab: the staff session cookie goes with a top-level navigation, and the browser's own PDF viewer prints the 80 mm page on the receipt printer.

- [ ] **Step 4: `frontend/src/staff/BillsList.tsx`**

```tsx
import { useEffect, useState } from 'react'
import { api } from '../api'
import type { BillSummary } from '../billing/types'
import { rupees } from '../money'
import StaffModal from '../StaffModal'
import VisitBill from './VisitBill'
import type { Act, StaffUser } from './types'

const STATUS: Record<BillSummary['status'], string> = { ISSUED: 'Issued', PAID: 'Paid', VOID: 'Cancelled' }

// The business day's bills by number, for work after a table has closed: reprint, share, add a
// tip, correct a tender, issue a credit note. Opening a row shows the visit's bill panel.
export default function BillsList({ outletId, me, canBill, canManage, tick, busy, act }: {
  outletId: string; me: StaffUser; canBill: boolean; canManage: boolean; tick: number; busy: boolean; act: Act
}) {
  const [date, setDate] = useState('')  // '' is today's business date, which the server knows
  const [day, setDay] = useState<{ business_date: string; bills: BillSummary[] } | null>(null)
  const [error, setError] = useState('')
  const [openVisit, setOpenVisit] = useState<BillSummary | null>(null)
  useEffect(() => {
    let live = true
    api.get<{ business_date: string; bills: BillSummary[] }>(`/api/v1/staff/outlets/${outletId}/bills${date ? `?date=${date}` : ''}`)
      .then(next => { if (live) { setDay(next); setError('') } }).catch(failure => { if (live) setError((failure as Error).message) })
    return () => { live = false }
  }, [outletId, date, tick])
  useEffect(() => { setOpenVisit(null); setDate('') }, [outletId])

  return <section className="staff-panel" data-testid="bills-list">
    <div className="staff-panel-head"><div><span className="staff-kicker">TODAY'S BILLS</span><h2>Bills</h2></div>
      <label className="vb-date">Business day<input type="date" value={date || day?.business_date || ''} onChange={event => setDate(event.target.value)} /></label></div>
    {error && <div className="staff-alert error" role="alert">{error}</div>}
    {day?.bills.length ? day.bills.map(bill => <button type="button" className="request-row vb-bill-row" key={bill.id} onClick={() => setOpenVisit(bill)} data-testid="bill-row">
      <span className="queue-table">{bill.table_label}</span>
      <span><strong>{bill.invoice_number}</strong><small>{new Date(bill.issued_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}{bill.credit_note_number ? ` · credit note ${bill.credit_note_number}` : ''}</small></span>
      <span className={`bill-status ${bill.status.toLowerCase()}`}>{STATUS[bill.status]}</span>
      <b>{rupees(bill.total_paise)}{bill.status === 'ISSUED' && bill.due_paise > 0 ? ` · ${rupees(bill.due_paise)} due` : ''}</b>
    </button>) : <div className="staff-empty compact">No bills on this day.</div>}
    {openVisit && <StaffModal title={`Bill ${openVisit.invoice_number} · ${openVisit.table_label}`} onClose={() => setOpenVisit(null)} wide>
      <VisitBill visitId={openVisit.visit_id} me={me} canBill={canBill} canManage={canManage} tick={tick} busy={busy} act={act} />
    </StaffModal>}
  </section>
}
```

- [ ] **Step 5: `frontend/src/staff/visit-bill.css`**

```css
/* .vb in front of the shared button classes: staff.css is imported after this file. */
.vb{display:grid;gap:14px;padding-top:18px}
.vb .vb-action,.staff-dialog-form .vb-action,.vb-pay .vb-action{min-height:46px;width:auto;margin-top:0;display:inline-flex;align-items:center;justify-content:center;gap:8px;text-decoration:none}
.vb .vb-action.danger{color:#a2352f;border-color:#eccbc8}
.vb-actions{display:flex;flex-wrap:wrap;gap:10px}
.vb-actions .staff-primary{margin-left:auto}
.vb-hint{margin:0;font-size:12px;line-height:1.5;color:#66736a}
.vb-adjustments,.vb-blockers{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.vb-adjustments li{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 12px;border:1px solid #e3e6dc;border-radius:12px}
.vb-adjustments strong,.vb-adjustments small,.vb-previous small{display:block}
.vb-adjustments strong{font-size:13px}
.vb-adjustments small,.vb-previous small{font-size:11px;color:#7b867d}
.vb-blockers li{padding:10px 12px;border-radius:12px;background:#fdf3e1;border:1px solid #f0d9a8;font-size:13px;color:#5d4a1c}
.vb-buyer{display:grid;gap:10px;padding:14px;border:1px solid #e3e6dc;border-radius:12px}
.vb-previous{display:grid;gap:8px;padding-top:12px;border-top:1px solid #edf0e9}
.vb-previous p{display:flex;justify-content:space-between;gap:12px;margin:0;font-size:13px}
.vb-pay{display:grid;gap:12px}
.vb-due{display:flex;justify-content:space-between;align-items:baseline;padding:12px 14px;border-radius:12px;background:#f3f6ef}
.vb-due strong{font-size:24px;font-variant-numeric:tabular-nums}
.vb-tender{display:grid;grid-template-columns:1fr 1fr 1.4fr auto;gap:8px;align-items:end}
.vb-tip{display:grid;grid-template-columns:1fr 1.4fr;gap:8px}
.vb-change{display:block;margin-top:6px;font-size:14px;font-weight:700;color:#236b3c}
.vb-share{display:grid;gap:12px;justify-items:center}
.vb-share label{width:100%}
.vb-date{display:flex;align-items:center;gap:8px;font-size:12px;color:#66736a}
.vb-date input{height:44px;border:1px solid #dce2d8;border-radius:9px;padding:0 10px}
.vb-bill-row{min-height:56px;cursor:pointer}
.vb-bill-row b{margin-left:auto;font-size:13px;font-variant-numeric:tabular-nums}
@media(max-width:600px){.vb-tender,.vb-tip{grid-template-columns:1fr 1fr}.vb-actions>*{flex:1 1 100%}.vb-actions .staff-primary{margin-left:0;order:-1}}
```

- [ ] **Step 6: Edit `frontend/src/StaffApp.tsx`**

1. Find (occurs once):

```tsx
import BillingSetup from './staff/BillingSetup'
```

Replace with:

```tsx
import BillingSetup from './staff/BillingSetup'
import BillsList from './staff/BillsList'
```

2. Find (occurs once):

```tsx
import TableSheet from './staff/TableSheet'
```

Replace with:

```tsx
import TableSheet from './staff/TableSheet'
import VisitBill from './staff/VisitBill'
```

3. Find (occurs once):

```tsx
  const [billMethod, setBillMethod] = useState('')
```

Replace with:

```tsx
  const [billMethod, setBillMethod] = useState('')
  // Counts the refreshes: the bill panels refetch on each, so also on every stream event.
  const [tick, setTick] = useState(0)
```

4. Find (occurs once):

```tsx
      setTables(tableData.tables); setQueue(
```

Replace with:

```tsx
      setTick(value => value + 1)
      setTables(tableData.tables); setQueue(
```

5. Find (occurs once):

```tsx
  const sheetTable = tables.find(table => table.id === sheetTableId)
```

Replace with:

```tsx
  // Who bills this outlet: DineBridge (the bill panel) or the restaurant's own system (the external-bill form).
  const billsHere = config?.billing?.mode === 'DINEBRIDGE'
  const sheetTable = tables.find(table => table.id === sheetTableId)
```

6. Find (occurs once):

```tsx
{canBill && <div className="billing-actions">
```

Replace with:

```tsx
{billsHere ? <VisitBill key={detail.visit_id} visitId={detail.visit_id} me={user} canBill={canBill} canManage={canManage} tick={tick} busy={busy} act={act} onChanged={() => void reloadDetail()} onClosed={() => { setDetail(null); setSelectedTable(null) }} /> : canBill && <div className="billing-actions">
```

7. Find (occurs once):

```tsx
          <section className="staff-panel"><div className="staff-panel-head"><div><span className="staff-kicker">GUEST CARE</span>
```

Replace with:

```tsx
          {billsHere && canBill && <BillsList outletId={outletId} me={user} canBill={canBill} canManage={canManage} tick={tick} busy={busy} act={act} />}
          <section className="staff-panel"><div className="staff-panel-head"><div><span className="staff-kicker">GUEST CARE</span>
```

Edit 6 is the only change to the old panel: `{canBill && <div className="billing-actions">…</div>}` becomes `{billsHere ? <VisitBill … /> : canBill && <div className="billing-actions">…</div>}`; the closing `</div>}` further along the line is untouched. `onClosed` is called when the panel finds its visit closed (paid here or at another till): the table panel closes, as it does after "Confirm completed bill" today.

- [ ] **Step 7: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors.

Checked while writing this plan: the seven anchors occur exactly once in `StaffApp.tsx` as it stands after Task 17, and `tsc -b` passed with the five new files. **Unverified:** nothing here has run against an API; `08-billing.spec.ts` (Task 20) is the first proof of the estimate, the issue, the split payment, the cancel and reissue, and the adjustments.

- [ ] **Step 8: Manual checks**

With the outlet in `EXTERNAL` mode the Tables screen is unchanged, external-bill form included. Switch the outlet on (Task 16): open a table with a served order. The panel shows "Estimate" with CGST and SGST lines and a total with two decimals; "Start checkout", then "Issue bill · ₹…" shows the number `INV/…/000001`. "Take payment" opens with the due amount in cash; change the amount to less and "… will still be due after this" appears and the button no longer says "and close table"; enter more than is due and the sheet refuses it. Pay in full: the panel closes, the table is "Available", and the bill is in "Bills" as Paid. Open it there: Print opens the 80 mm PDF, Download the A4 one, Share shows a QR code and a link. As a cashier there is no "Cancel bill", no "Credit note" and no "Reverse". With something still in the kitchen "Issue bill" is disabled and the panel says why.

- [ ] **Step 9: Commit**

```bash
git add frontend/src/staff/PaymentSheet.tsx frontend/src/staff/BillDialogs.tsx frontend/src/staff/VisitBill.tsx frontend/src/staff/BillsList.tsx frontend/src/staff/visit-bill.css frontend/src/StaffApp.tsx
git commit -m "feat(staff): estimate, issue, split payment and the day's bills on the Tables screen"
```

---

### Task 19: The guest app: view bill

Where DineBridge issues the outlet's bills (`billing.mode === 'DINEBRIDGE'` in the public config), the guest's "Our table" page gains **View bill** in place of the running subtotal and the sentence about taxes: the estimate for the whole table with "Final bill is issued by the restaurant" until a bill is issued, then the bill with its number, tax lines, paid and due, and "Download PDF". There is no pay button; phase 5 adds one to the issued bill. In `EXTERNAL` mode the page is exactly what phase 3 left.

- The bill is refetched with the table snapshot (`GET /api/v1/bill` next to `GET /api/v1/table`), so every event of the guest stream that is not a menu change refreshes it: `bill.issued`, `bill.voided`, `bill.paid` and `visit.adjustments_changed` (added to the stream's allow-list in Task 13) need no code of their own here.
- A guest keeps the paid bill after the table has closed. `GET /api/v1/bill` is allowed for an access that has ended, so when `/api/v1/table` answers 401 the app asks for the bill once and keeps showing it; after a reload, when `/api/v1/access` is refused, it asks once more.
- "Ask for the bill" opens "Our table" and says "You can view your bill here".
- The basket's note becomes "GST extra as applicable" or "Prices include GST"; a line in the footer names the seller: legal name, GSTIN and FSSAI number, all of which are printed on every bill anyway.

**Files:**
- Create: `frontend/src/GuestBillSection.tsx`
- Modify: `frontend/src/MenuBrowser.tsx`, `frontend/src/TableOrders.tsx`, `frontend/src/guest-table.css`, `frontend/src/App.tsx`

- [ ] **Step 1: `frontend/src/GuestBillSection.tsx`**

```tsx
import { useState } from 'react'
import { ChevronDown, Download } from 'lucide-react'
import { apiUrl } from './api'
import BillView from './billing/BillView'
import type { GuestBill } from './billing/types'
import { rupees } from './money'

// "View bill" on the guest's "Our table" page: the estimate for the whole table while the visit
// runs, the issued bill with its number and PDF afterwards. There is no pay button: the guest
// pays the restaurant, and this page shows what was recorded.
export default function GuestBillSection({ data }: { data: GuestBill | null }) {
  const [opened, setOpened] = useState(false)
  if (!data || data.mode !== 'DINEBRIDGE') return null
  const figures = data.bill || data.estimate
  if (!figures) return null
  // An issued bill is what the guest came to see: it is open without a tap.
  const open = opened || !!data.bill
  return <section className="guest-bill" id="guest-bill" data-testid="guest-bill">
    <button type="button" className="guest-bill-toggle" aria-expanded={open} onClick={() => setOpened(!opened)} disabled={!!data.bill} data-testid="view-bill">
      <span>{data.bill ? 'Your bill' : 'View bill'}</span><strong>{rupees(figures.total_paise)}</strong>{!data.bill && <ChevronDown size={18} />}
    </button>
    {open && <>
      {data.bill ? <BillView figures={data.bill} bill={data.bill} /> : <BillView figures={figures} estimate />}
      {!data.bill && <p className="bill-note" data-testid="estimate-note">Final bill is issued by the restaurant.</p>}
      {data.bill && <a className="secondary-button guest-bill-download" href={apiUrl('/api/v1/bill/pdf')} target="_blank" rel="noreferrer" data-testid="guest-download-bill"><Download size={17} /> Download PDF</a>}
    </>}
  </section>
}
```

- [ ] **Step 2: Edit `frontend/src/MenuBrowser.tsx`**

`CartSheet` is also used by staff order entry (`staff/StaffOrder.tsx`), which passes no note and keeps the old sentence.

1. Find (occurs once):

```tsx
busy, error, hasAccess, demoMode, submitLabel }: { cart: CartLine[];
```

Replace with:

```tsx
busy, error, hasAccess, demoMode, submitLabel, taxNote }: { cart: CartLine[];
```

2. Find (occurs once):

```tsx
demoMode: boolean; submitLabel?: string }) {
```

Replace with:

```tsx
demoMode: boolean; submitLabel?: string; taxNote?: string }) {
```

3. Find (occurs once):

```tsx
<p className="bill-note">Taxes and any service charges are handled by the restaurant at billing.</p>
```

Replace with:

```tsx
<p className="bill-note" data-testid="cart-tax-note">{taxNote || 'Taxes and any service charges are handled by the restaurant at billing.'}</p>
```

- [ ] **Step 3: Edit `frontend/src/TableOrders.tsx`**

1. Find (occurs once):

```tsx
import { formatMoney } from './MenuBrowser'
```

Replace with:

```tsx
import GuestBillSection from './GuestBillSection'
import type { GuestBill } from './billing/types'
import { formatMoney } from './MenuBrowser'
```

2. Find (occurs once):

```tsx
export default function TableOrders({ view, currency, loading, error, message, canCall, onBack, onCall, onBill }: {
  view: TableView | null; currency: string;
```

Replace with:

```tsx
export default function TableOrders({ view, bill, currency, loading, error, message, canCall, onBack, onCall, onBill }: {
  view: TableView | null; bill: GuestBill | null; currency: string;
```

3. Find (occurs once):

```tsx
  const firstLoad = loading && !view
```

Replace with:

```tsx
  const firstLoad = loading && !view
  // DineBridge issues this outlet's bills: the estimate, then the bill, replace the subtotal and the tax note.
  const billsHere = bill?.mode === 'DINEBRIDGE'
```

4. Find (occurs once):

```tsx
    {!orders.length && !firstLoad && <div className="orders-empty">
```

Replace with:

```tsx
    {!orders.length && !firstLoad && !bill?.bill && <div className="orders-empty">
```

5. Find (occurs once):

```tsx
    {!!orders.length && <div className="order-total table-total" data-testid="table-subtotal">
```

Replace with:

```tsx
    {!!orders.length && !billsHere && <div className="order-total table-total" data-testid="table-subtotal">
```

6. Find (occurs once):

```tsx
    {!!orders.length && <p className="bill-note">Taxes and any service charges are handled by the restaurant at billing.</p>}
```

Replace with:

```tsx
    {!!orders.length && !billsHere && <p className="bill-note">Taxes and any service charges are handled by the restaurant at billing.</p>}
    <GuestBillSection data={bill} />
```

- [ ] **Step 4: Edit `frontend/src/guest-table.css`**

1. Append at the end of the file:

```css
.guest-bill{margin-top:18px;display:grid;gap:12px}
.guest-bill-toggle{display:flex;align-items:center;gap:10px;width:100%;min-height:52px;padding:0 16px;border:1px solid #e3e6dc;border-radius:14px;background:#fffefa;color:#263b32;font-size:15px;font-weight:700}
.guest-bill-toggle strong{margin-left:auto;font-variant-numeric:tabular-nums}
.guest-bill-toggle:disabled{opacity:1}
.guest-bill-download{display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:48px;text-decoration:none}
.footer-legal{display:block;margin-top:6px;font-size:11px;line-height:1.5;opacity:.8}
```

- [ ] **Step 5: Edit `frontend/src/App.tsx`**

1. Find (occurs once):

```tsx
import type { CartLine, Config, Menu, MenuItem, TableView, Variant } from './types'
```

Replace with:

```tsx
import type { CartLine, Config, Menu, MenuItem, TableView, Variant } from './types'
import type { GuestBill } from './billing/types'
```

2. Find (occurs once):

```tsx
  const [calling, setCalling] = useState(false)
```

Replace with:

```tsx
  // The table's estimate or bill, where DineBridge issues the outlet's bills (GET /api/v1/bill).
  const [guestBill, setGuestBill] = useState<GuestBill | null>(null)
  const billsHere = config?.billing?.mode === 'DINEBRIDGE'
  // A ref as well: polls and stream events run from older renders.
  const billsHereNow = useRef(false)
  billsHereNow.current = billsHere
  const [calling, setCalling] = useState(false)
```

3. Find (occurs once):

```tsx
setHasAccess(true); setTableLabel(access.table_label) } }).catch(() => {})
```

Replace with:

```tsx
setHasAccess(true); setTableLabel(access.table_label) } }).catch(() => {
      // No access any more, perhaps because the bill was paid: the paid bill can still be read.
      api.bill().then(found => { if (live && found.bill) setGuestBill(found) }).catch(() => {})
    })
```

4. Find (occurs once):

```tsx
  }, [hasAccess, streamLive, visitId])
```

Replace with:

```tsx
  }, [hasAccess, streamLive, visitId, billsHere])
```

5. Find (occurs once):

```tsx
      setTableLabel(view.table_label); setTableView(view); setOrderError('')
```

Replace with:

```tsx
      setTableLabel(view.table_label); setTableView(view); setOrderError('')
      if (billsHereNow.current) api.bill().then(found => { if (request === tableRequest.current) setGuestBill(found) }).catch(() => {})
```

6. Find (occurs once):

```tsx
          : 'This visit has ended. Scan the table code again to order.')
        setHasAccess(false); setTableView(null)
```

Replace with:

```tsx
          : billsHereNow.current ? 'This visit has ended. Your bill is under “Our table”. Scan the table code again to order.'
            : 'This visit has ended. Scan the table code again to order.')
        setHasAccess(false); setTableView(null)
        // Reading the bill is still allowed with an access that has ended: asked once, here.
        if (billsHereNow.current) api.bill().then(setGuestBill).catch(() => setGuestBill(null))
```

7. Find (occurs once):

```tsx
      if (kind === 'BILL') setServiceMessage('We have let the team know you are ready for the bill.')
```

Replace with:

```tsx
      if (kind === 'BILL') setServiceMessage(billsHereNow.current ? 'We have let the team know you are ready for the bill. You can view your bill here.' : 'We have let the team know you are ready for the bill.')
      if (kind === 'BILL' && billsHereNow.current) setActiveTab('orders')
```

8. Find (occurs once):

```tsx
<TableOrders view={tableView} currency={currency}
```

Replace with:

```tsx
<TableOrders view={tableView} bill={guestBill} currency={currency}
```

9. Find (occurs once):

```tsx
<small>Powered by DineBridge</small></footer>
```

Replace with:

```tsx
<small>Powered by DineBridge{config.billing?.legal && <span className="footer-legal" data-testid="legal-footer">{config.billing.legal.legal_name}{config.billing.legal.gstin ? ` · GSTIN ${config.billing.legal.gstin}` : ''} · FSSAI Lic. No. {config.billing.legal.fssai_number}</span>}</small></footer>
```

10. Find (occurs once):

```tsx
busy={submitBusy || calling} error={submitError} hasAccess={hasAccess} demoMode={demo} />}
```

Replace with:

```tsx
busy={submitBusy || calling} error={submitError} hasAccess={hasAccess} demoMode={demo} taxNote={billsHere ? (config.billing?.prices_include_tax ? 'Prices include GST' : 'GST extra as applicable') : undefined} />}
```

- [ ] **Step 6: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors.

Checked while writing this plan: every anchor of Steps 2, 3 and 5 occurs exactly once in the files as they stand after Task 18; `tsc -b`, the gateway type-check and `vite build` passed with Tasks 15 to 19 applied. **Unverified:** the page has not run against an API; `09-guest-bill.spec.ts` (Task 20) is the first proof, including the bill that stays after the access has ended.

- [ ] **Step 7: Manual checks**

With the outlet in `EXTERNAL` mode: "Our table" still shows "Table subtotal" and the sentence about taxes; the basket shows the same sentence; the footer has no legal line. Switch the outlet on: the footer shows the legal name, GSTIN and FSSAI number; the basket says "GST extra as applicable" (or "Prices include GST" after the owner ticks it). Order from a phone: "Our table" shows "View bill" with the total, and a tap opens the estimate with tax lines and "Final bill is issued by the restaurant". Add a discount at the till: the estimate changes within seconds, and no reason is shown. Issue the bill: the phone shows the number and "Download PDF", which opens the PDF. Pay it: the phone says the visit has ended and still shows the bill as Paid. Scan another table: no bill there.

- [ ] **Step 8: Commit**

```bash
git add frontend/src/GuestBillSection.tsx frontend/src/MenuBrowser.tsx frontend/src/TableOrders.tsx frontend/src/guest-table.css frontend/src/App.tsx
git commit -m "feat(guest): view the table's estimate and bill; GST note and seller details on the menu"
```

---

### Task 20: Browser tests for billing

Two spec files join the Playwright suite of phase 3 (`frontend/e2e/`), which is run by hand before a pull request and is not part of CI (`frontend/e2e/README.md`, "Why not in CI"). They cover what the API suites cannot see: that an owner can switch an outlet on through Settings, that a cashier gets from estimate to closed table with a split payment, that cancelled and reissued bills take consecutive numbers on screen, and that a guest sees their own table's bill, keeps it after paying, and never sees another table's.

Each file seeds its own restaurant, like every other spec. Unlike the others, the tests inside each file run in order and build on one another, because bill numbers are consecutive per outlet and that is part of what is checked; run these files whole. Setup that is not the subject of a test goes through the API with four new helpers.

The amounts are the seed's prices with 5% GST added: Paneer Tikka ₹320.00 (one: 320.00 + 8.00 + 8.00 = ₹336.00; two: ₹672.00), Veg Biryani ₹280.00 (₹294.00; with 10% off, 252.00 + 6.30 + 6.30 = 264.60, rounded to ₹265.00; with a 10% service charge on top, 277.20 + 6.93 + 6.93 = 291.06, rounded to ₹291.00).

**Files:**
- Create: `frontend/e2e/specs/08-billing.spec.ts`, `frontend/e2e/specs/09-guest-bill.spec.ts`
- Modify: `frontend/e2e/support/world.ts`, `frontend/e2e/README.md`

- [ ] **Step 1: Edit `frontend/e2e/support/world.ts`**

1. Find (occurs once):

```ts
// Open a staff view from whichever navigation is on screen
```

Replace with:

```ts
// The seller every billing spec uses. The GSTIN is well formed (state 29, a valid check character) and belongs to nobody.
export const SELLER = { gstin: '29ABCDE1234F1ZW', fssai: '12345678901234' }

// Make DineBridge the outlet's billing system without the screens (08-billing does it through
// them once): a legal profile, the 5% category as the default, then the switch. `owner` is an owner's page.
export async function enableBilling(owner: Page, tenant: Tenant, settings: Record<string, unknown> = {}) {
  const base = `/api/v1/staff/outlets/${tenant.outlet_id}`
  const profile = await call(owner, 'PUT', `${base}/legal-profile`, {
    registration_type: 'REGULAR', legal_name: 'E2E Foods Private Limited', trade_name: 'E2E Kitchen', gstin: SELLER.gstin, pan: 'ABCDE1234F',
    fssai_number: SELLER.fssai, address_line1: '12 MG Road', address_line2: '', city: 'Bengaluru', state_code: '29', pincode: '560001',
    phone: '', email: '', certificates: [], bill_header: '', bill_footer: '', bill_logo_asset_id: null, serves_alcohol: false, expected_version: null,
  })
  expect(profile.status(), 'legal profile').toBe(200)
  const current = await (await owner.request.get(`${base}/billing-settings`)).json()
  const gst5 = current.tax_categories.find((category: { code: string }) => category.code === 'GST5').id
  const switched = await call(owner, 'PATCH', `${base}/billing-settings`, { default_tax_category_id: gst5, billing_mode: 'DINEBRIDGE', ...settings, expected_version: current.settings.version })
  expect(switched.status(), 'billing switched on').toBe(200)
}

// Kitchen and floor in one go: every unit of the order made, then carried to the table, as `staff`
// (an owner's or manager's page). A bill can be issued only when nothing is left to serve.
export async function serveEverything(staff: Page, order: { id: string; visit_id: string }) {
  await makeReady(staff, order)
  const detail = await (await staff.request.get(`/api/v1/staff/visits/${order.visit_id}/orders`)).json()
  const lines = detail.orders.flatMap((entry: { lines: { id: string; ready_qty: number; revision: number }[] }) => entry.lines)
  for (const line of lines) {
    if (!line.ready_qty) continue
    expect((await call(staff, 'PATCH', `/api/v1/staff/lines/${line.id}/progress`, { to_state: 'SERVED', quantity: line.ready_qty, expected_revision: line.revision })).status(), 'served').toBe(200)
  }
}

// Start checkout and issue the visit's bill for exactly what the estimate says. Returns the bill.
export async function billByApi(staff: Page, visitId: string): Promise<{ id: string; invoice_number: string; total_paise: number; due_paise: number }> {
  expect((await call(staff, 'POST', `/api/v1/staff/visits/${visitId}/checkout`)).status(), 'checkout').toBe(200)
  const estimate = await (await staff.request.get(`/api/v1/staff/visits/${visitId}/bill`)).json()
  const issued = await call(staff, 'POST', `/api/v1/staff/visits/${visitId}/bill`, { expected_total_paise: estimate.preview.total_paise })
  expect(issued.status(), 'bill issued').toBe(201)
  return (await issued.json()).bill
}

// Pay what is due on a bill in cash; the table closes with it.
export async function payByApi(staff: Page, bill: { id: string; due_paise: number }) {
  const paid = await call(staff, 'POST', `/api/v1/staff/bills/${bill.id}/payments`, { tenders: [{ method: 'CASH', amount_paise: bill.due_paise }] }, { 'Idempotency-Key': randomUUID() })
  expect(paid.status(), 'payment').toBe(201)
}

// Open a staff view from whichever navigation is on screen
```

The anchor is the comment above `openView`; the helpers go in front of it and the comment is kept. `randomUUID`, `call`, `makeReady` and `expect` are already imported or defined in the file.

- [ ] **Step 2: `frontend/e2e/specs/08-billing.spec.ts`**

```ts
import { expect, test, type Page } from '@playwright/test'
import { PHONE, SELLER, billByApi, call, expectNoSidewaysScroll, expectTapTarget, guestPage, openView, orderByApi, problems, seedTenant, serveEverything, staffPage, type Tenant } from '../support/world'

// DineBridge as the outlet's billing system, through the screens: the owner switches it on, a
// cashier bills and is paid, a manager cancels a bill, and the estimate follows discounts.
// The tests run in order and share one restaurant: its bill numbers are part of what is checked.
let tenant: Tenant
let owner: Page
let manager: Page
let cashier: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  owner = await staffPage(browser, tenant, 'owner')
  manager = await staffPage(browser, tenant, 'manager')
  cashier = await staffPage(browser, tenant, 'cashier')
})
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

const config = async () => (await owner.request.get(`/api/v1/outlets/${tenant.outlet_id}/config`)).json()
// The Tables screen's panel for one table, on `page`.
async function openTable(page: Page, label: string) {
  await openView(page, 'Tables')
  await page.locator('.table-card', { hasText: label }).locator('.table-card-main').click()
  return page.getByTestId('visit-bill')
}
// A served order at a table, ready to be billed.
async function servedTable(browser: Parameters<typeof guestPage>[0], label: string, dish: string, quantity: number) {
  const guest = await guestPage(browser, tenant, label)
  const order = await orderByApi(guest, tenant, { dish, quantity })
  await serveEverything(manager, order)
  return order as { id: string; visit_id: string }
}

test('the owner completes the legal profile, chooses the tax rate and switches billing on', async () => {
  await openView(owner, 'Settings')
  const toggle = owner.getByTestId('billing-mode-switch')
  await expect(toggle).toBeDisabled()                                   // nothing is billed before the seller is known
  await expect(owner.getByTestId('billing-missing')).toContainText('legal profile')

  const profile = owner.getByTestId('legal-profile')
  await profile.getByTestId('profile-gstin').fill('29ABCDE1234F1ZX')    // one character off
  await expect(profile.getByTestId('gstin-error')).toContainText('check character')
  await profile.getByTestId('profile-gstin').fill(SELLER.gstin)
  await expect(profile.getByTestId('gstin-error')).toHaveCount(0)
  await expect(profile.getByTestId('profile-state')).toHaveValue('29')  // filled from the GSTIN
  await profile.getByTestId('profile-legal-name').fill('E2E Foods Private Limited')
  await profile.getByTestId('profile-fssai').fill(SELLER.fssai)
  await profile.getByTestId('profile-address').fill('12 MG Road')
  await profile.getByTestId('profile-city').fill('Bengaluru')
  await profile.getByTestId('profile-pincode').fill('560001')
  await expect(owner.getByTestId('profile-preview')).toContainText(`GSTIN: ${SELLER.gstin}`)
  await expect(owner.getByTestId('profile-preview')).toContainText('Tax Invoice')
  await profile.getByTestId('save-profile').click()
  await expect(owner.locator('.staff-toast.success')).toContainText('Legal profile saved')

  const settings = owner.getByTestId('billing-settings')
  await expect(owner.getByTestId('billing-missing')).not.toContainText('legal profile')
  await settings.getByTestId('default-tax-category').selectOption({ label: 'Most restaurants: 5%' })
  await settings.getByTestId('save-billing-settings').click()
  await expect(owner.getByTestId('billing-missing')).toHaveCount(0)
  await expect(settings.getByTestId('next-invoice-number')).toHaveText(/Next bill: INV\/\d{4}\/000001/)
  expect((await config()).billing.mode).toBe('EXTERNAL')
  owner.once('dialog', dialog => void dialog.accept())                  // "the external-bill form disappears"
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-checked', 'true')
  expect((await config()).billing).toMatchObject({ mode: 'DINEBRIDGE', prices_include_tax: false, legal: { gstin: SELLER.gstin, fssai_number: SELLER.fssai } })
})

test('a cashier sees the estimate, issues bill 000001, takes UPI and cash, and the table closes', async ({ browser }) => {
  await servedTable(browser, 'T1', 'Paneer Tikka', 2)                   // 2 x 320.00 + 2.5% + 2.5% = 672.00
  const panel = await openTable(cashier, 'T1')
  await expect(panel.getByTestId('bill-title')).toHaveText('Estimate')
  await expect(panel.getByTestId('bill-total')).toHaveText('₹672.00')
  await expect(panel.getByTestId('bill-tax-group')).toContainText('CGST @ 2.5%')
  await expect(cashier.locator('.billing-form')).toHaveCount(0)         // the external-bill form is gone
  await panel.getByTestId('start-checkout').click()
  await panel.getByTestId('issue-bill').click()
  await expect(panel.getByTestId('bill-number')).toHaveText(/^INV\/\d{4}\/000001$/)
  await expect(panel.getByTestId('bill-title')).toHaveText('Tax Invoice')
  await expect(panel.getByTestId('bill-due')).toHaveText('₹672.00')

  await panel.getByTestId('take-payment').click()
  const sheet = cashier.getByTestId('payment-sheet')
  await expect(sheet.getByTestId('payment-due')).toHaveText('₹672.00')
  const first = sheet.getByTestId('tender-row').nth(0)
  await first.getByTestId('tender-method').selectOption('UPI_OFFLINE')
  await first.getByTestId('tender-amount').fill('500')
  await first.getByTestId('tender-reference').fill('UPI 4471')
  await sheet.getByTestId('add-tender').click()
  const second = sheet.getByTestId('tender-row').nth(1)
  await expect(second.getByTestId('tender-amount')).toHaveValue('172.00')   // what is left, already filled in
  await second.getByTestId('tender-method').selectOption('CASH')
  await sheet.getByTestId('cash-received').fill('200')
  await expect(sheet.getByTestId('cash-change')).toHaveText('Change to give back: ₹28.00')
  await expect(sheet.getByTestId('confirm-payment')).toHaveText('Record ₹672.00 and close table')
  const paid = cashier.waitForResponse(response => response.url().endsWith('/payments') && response.request().method() === 'POST')
  await sheet.getByTestId('confirm-payment').click()
  expect((await paid).status()).toBe(201)

  await expect(cashier.getByTestId('visit-bill')).toHaveCount(0)        // the table closed with the payment
  await expect(cashier.locator('.table-card', { hasText: 'T1' }).locator('.table-status')).toHaveText('Available')
  const row = cashier.getByTestId('bill-row').filter({ hasText: '000001' })
  await expect(row).toContainText('Paid')
  await expect(row).toContainText('₹672.00')
  await row.click()                                                     // the paid bill, for a reprint
  await expect(cashier.getByTestId('bill-tenders')).toContainText('UPI · UPI 4471')
  await expect(cashier.getByTestId('print-bill')).toHaveAttribute('href', /\/pdf\?template=THERMAL_80$/)
  await cashier.getByRole('button', { name: 'Close dialog' }).click()
})

test('a manager cancels an issued bill and the cashier issues the next number', async ({ browser }) => {
  const order = await servedTable(browser, 'T2', 'Paneer Tikka', 1)
  const issued = await billByApi(manager, order.visit_id)
  expect(issued.invoice_number).toMatch(/000002$/)
  const panel = await openTable(manager, 'T2')
  await expect(panel.getByTestId('bill-number')).toHaveText(issued.invoice_number)
  await panel.getByTestId('void-bill').click()
  await manager.getByTestId('void-reason').fill('Guest asked for separate drinks')
  await manager.getByTestId('void-dialog-submit').click()
  await expect(panel.getByTestId('bill-title')).toHaveText('Estimate')  // back to an estimate, still in checkout
  await expect(panel.getByTestId('previous-bills')).toContainText(`${issued.invoice_number} · cancelled`)

  const till = await openTable(cashier, 'T2')
  await expect(till.getByTestId('void-bill')).toHaveCount(0)            // a cashier cannot cancel a bill
  await till.getByTestId('issue-bill').click()
  await expect(till.getByTestId('bill-number')).toHaveText(/000003$/)   // consecutive: the cancelled number is not reused
  await expect(cashier.getByTestId('bill-row').filter({ hasText: '000002' })).toContainText('Cancelled')
})

test('a discount and a voluntary service charge change the estimate, and can be taken off again', async ({ browser }) => {
  const base = `/api/v1/staff/outlets/${tenant.outlet_id}/billing-settings`
  const current = await (await owner.request.get(base)).json()
  expect((await call(owner, 'PATCH', base, { service_charge_enabled: true, service_charge_bp: 1000, acknowledge_service_charge_notice: true, expected_version: current.settings.version })).status()).toBe(200)
  await servedTable(browser, 'T3', 'Veg Biryani', 1)                    // 280.00
  const panel = await openTable(manager, 'T3')
  await expect(panel.getByTestId('bill-total')).toHaveText('₹294.00')

  await panel.getByTestId('add-adjustment').click()
  const dialog = manager.getByTestId('adjustment-dialog')
  await dialog.getByTestId('adjustment-kind').selectOption('BILL_DISCOUNT')
  await dialog.getByTestId('adjustment-value').fill('10')
  await dialog.getByTestId('adjustment-reason').fill('Regular guest')
  await manager.getByTestId('adjustment-dialog-submit').click()
  await expect(panel.getByTestId('bill-discount')).toContainText('₹28.00')
  await expect(panel.getByTestId('bill-total')).toHaveText('₹265.00')   // 252.00 + 6.30 + 6.30 = 264.60, rounded

  await panel.getByTestId('add-adjustment').click()
  await dialog.getByTestId('adjustment-kind').selectOption('SERVICE_CHARGE')
  await expect(dialog.getByTestId('service-charge-agreed')).toContainText('only if the guest has agreed')
  await manager.getByTestId('adjustment-dialog-submit').click()
  await expect(panel.getByTestId('bill-service-charge')).toContainText('₹25.20')
  await expect(panel.getByTestId('bill-total')).toHaveText('₹291.00')   // 277.20 + 6.93 + 6.93 = 291.06, rounded

  await panel.getByTestId('adjustment-row').filter({ hasText: 'Service charge' }).getByTestId('remove-adjustment').click()
  await expect(panel.getByTestId('bill-service-charge')).toHaveCount(0)
  await expect(panel.getByTestId('bill-total')).toHaveText('₹265.00')
})

test('the bill panel fits a phone: thumb-sized actions and no sideways scroll', async () => {
  await cashier.setViewportSize(PHONE)
  const panel = await openTable(cashier, 'T3')
  await expectTapTarget(panel.getByTestId('start-checkout'))
  await expectTapTarget(panel.getByTestId('add-adjustment'))            // for a cashier: the service charge only
  await expectNoSidewaysScroll(cashier)
  await panel.getByTestId('start-checkout').click()
  await expectTapTarget(panel.getByTestId('issue-bill'))
  await panel.getByTestId('issue-bill').click()
  await expectTapTarget(panel.getByTestId('take-payment'))
  await panel.getByTestId('take-payment').click()
  await expectTapTarget(cashier.getByTestId('confirm-payment'))
  await expectNoSidewaysScroll(cashier)
})
```

- [ ] **Step 3: `frontend/e2e/specs/09-guest-bill.spec.ts`**

```ts
import { expect, test, type Page } from '@playwright/test'
import { SELLER, billByApi, enableBilling, guestPage, orderByApi, payByApi, problems, seedTenant, serveEverything, staffPage, type Tenant } from '../support/world'

// What a guest sees of the bill: the tax note and the seller on the menu, the estimate while the
// visit runs, the issued bill with its PDF, and the paid bill after the table has closed. Never
// another table's. The tests run in order: the second issues the bill the third pays.
let tenant: Tenant
let manager: Page
let guest: Page
let bill: { id: string; invoice_number: string; due_paise: number }
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  await enableBilling(await staffPage(browser, tenant, 'owner'), tenant)
  manager = await staffPage(browser, tenant, 'manager')
})
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

const ourTable = (page: Page) => page.locator('.mobile-nav button', { hasText: 'Our table' }).click()

test('the menu names the seller and says that GST is extra', async ({ browser }) => {
  const page = await guestPage(browser, tenant, 'T1')
  await expect(page.getByTestId('legal-footer')).toContainText('E2E Foods Private Limited')
  await expect(page.getByTestId('legal-footer')).toContainText(`GSTIN ${SELLER.gstin}`)
  await expect(page.getByTestId('legal-footer')).toContainText(`FSSAI Lic. No. ${SELLER.fssai}`)
  await page.locator('.dish-card', { hasText: 'Paneer Tikka' }).locator('.dish-bottom button').click()
  await page.locator('.item-sheet .sheet-action .primary-button').click()
  await page.locator('.floating-cart button').click()
  await expect(page.getByTestId('cart-tax-note')).toHaveText('GST extra as applicable')
})

test('a guest sees the estimate, then the issued bill and its PDF; another table sees neither', async ({ browser }) => {
  guest = await guestPage(browser, tenant, 'T2')
  const other = await guestPage(browser, tenant, 'T3')
  const order = await orderByApi(guest, tenant, { dish: 'Paneer Tikka', quantity: 1 })   // 320.00 + 8.00 + 8.00
  await ourTable(guest)
  await expect(guest.getByTestId('view-bill')).toContainText('₹336.00', { timeout: 20_000 })   // a table without a visit is polled every 15 s
  await expect(guest.getByTestId('table-subtotal')).toHaveCount(0)      // replaced by the estimate
  await guest.getByTestId('view-bill').click()
  await expect(guest.getByTestId('bill-title')).toHaveText('Estimate')
  await expect(guest.getByTestId('estimate-note')).toHaveText('Final bill is issued by the restaurant.')

  await serveEverything(manager, order)
  bill = await billByApi(manager, order.visit_id)
  await expect(guest.getByTestId('bill-number')).toHaveText(bill.invoice_number)   // pushed by the stream
  await expect(guest.getByTestId('bill-title')).toHaveText('Tax Invoice')
  await expect(guest.getByTestId('bill-due')).toHaveText('₹336.00')
  const href = await guest.getByTestId('guest-download-bill').getAttribute('href')
  const pdf = await guest.request.get(href!)
  expect(pdf.status()).toBe(200)
  expect(pdf.headers()['content-type']).toContain('application/pdf')
  expect((await pdf.body()).subarray(0, 5).toString()).toBe('%PDF-')

  await ourTable(other)
  await expect(other.getByTestId('guest-bill')).toHaveCount(0)
  expect(await (await other.request.get('/api/v1/bill')).json()).toMatchObject({ estimate: null, bill: null })
  expect((await other.request.get('/api/v1/bill/pdf')).status()).toBe(404)
})

test('the paid bill stays on the phone after the table has closed, also after a reload', async () => {
  await payByApi(manager, bill)
  await expect(guest.getByTestId('access-ended')).toContainText('Your bill is under', { timeout: 20_000 })
  await expect(guest.getByTestId('bill-status')).toHaveText('Paid')
  await expect(guest.getByTestId('bill-paid')).toHaveText('₹336.00')
  await guest.reload()
  await guest.waitForSelector('.dish-card')
  await ourTable(guest)
  await expect(guest.getByTestId('bill-number')).toHaveText(bill.invoice_number)
  await expect(guest.getByTestId('bill-status')).toHaveText('Paid')
})
```

- [ ] **Step 4: Edit `frontend/e2e/README.md`**

1. Find (occurs once):

```markdown
Run one file with `npx playwright test specs/03-waiter.spec.ts`, and watch it with `--headed`.
```

Replace with:

```markdown
Run one file with `npx playwright test specs/03-waiter.spec.ts`, and watch it with `--headed`.

`08-billing` and `09-guest-bill` issue bills and download one as a PDF. The PDF is rendered by
WeasyPrint inside the API container, so step 1 must build the image of this branch (`--build`, as
above): an image from before phase 4 lacks the system libraries and the fonts, and the download
answers 500. With the API outside Compose, install them first (`docs/deployment.md`, "Bill PDFs").
```

2. Find (occurs once):

```markdown
- Setup that is not the subject of a test goes through the API (`orderByApi`, `makeReady`,
  `goOnDuty`, `setGate` in `support/world.ts`);
```

Replace with:

```markdown
- Setup that is not the subject of a test goes through the API (`orderByApi`, `makeReady`,
  `goOnDuty`, `setGate`, `enableBilling`, `serveEverything`, `billByApi`, `payByApi` in `support/world.ts`);
```

3. Find (occurs once):

```markdown
- Every spec fails on a page error or a 5xx response from any page it opened.
```

Replace with:

```markdown
- Every spec fails on a page error or a 5xx response from any page it opened.
- The billing specs run their tests in order and share one restaurant, because consecutive bill
  numbers (`000001`, `000002`, ...) are part of what they check. Run those files whole.
```

- [ ] **Step 5: Type-check**

Run: `cd frontend/e2e && npx tsc --noEmit -p .`
Expected: no output. (Checked while writing this plan against Playwright 1.65.1, with the helpers and both specs in a copy of `frontend/e2e`.)

- [ ] **Step 6: Run the suite**

The stack must run this branch's image: the PDF download in `09-guest-bill` is rendered by WeasyPrint inside the API container (Task 12), and an image built before phase 4 answers it with 500.

```bash
docker compose up -d --build db redis api worker
docker compose run --rm ops python db/migrate.py
cd frontend && npm run dev          # in another terminal
cd frontend/e2e && npx playwright test specs/08-billing.spec.ts specs/09-guest-bill.spec.ts
```

Expected: `8 passed`.

Run: `cd frontend/e2e && npm test`
Expected: `36 passed` (the 28 of phase 3 and these 8).

**Unverified:** neither file has been run: the routes and the screens did not exist while this plan was written. Read a first failure as information about the test or the code and fix whichever is wrong; do not weaken an assertion. Things most likely to need a look: the status codes the helpers expect of the new routes (`PUT …/legal-profile` 200, `POST …/bill` 201, `POST …/payments` 201), the toast text after saving the legal profile, and how long the guest's phone takes to learn of a visit that another request started (the estimate assertion allows 20 seconds, because a table without a visit is polled every 15).

- [ ] **Step 7: Commit**

```bash
git add frontend/e2e/support/world.ts frontend/e2e/specs/08-billing.spec.ts frontend/e2e/specs/09-guest-bill.spec.ts frontend/e2e/README.md
git commit -m "test(e2e): billing through the screens: switch on, bill, split payment, cancel and reissue, the guest's bill"
```

---

### Task 21: Documentation and the upgrade procedure

**Files:**
- Create: `docs/compliance.md`
- Modify: `README.md`, `docs/api.md`, `docs/schema.md`, `docs/deployment.md`, `.claude/napkin.md`

- [ ] **Step 1: `docs/api.md`**

In the "Customer and public routes" table, add after the `/api/v1/table` row:

```markdown
| GET | `/api/v1/bill` | The table's bill for the visit this phone scanned into: `{mode, table_label, visit_status, estimate, bill}`. Before a bill is issued, `estimate` (the `Figures` below, for the whole table); afterwards `bill`. Still answers after the visit has closed, until the access cookie expires. Never a void bill, a reason, a tip or a staff ID. In `EXTERNAL` mode both are null. |
| GET | `/api/v1/bill/pdf?template=A4\|THERMAL_80` | The issued bill as a PDF. 404 `BILL_NOT_FOUND` while there is only an estimate. 10 a minute per phone. |
| GET | `/api/v1/shared-bills/{token}?template=` | One bill's PDF for whoever holds a link created by staff. No cookie. Unknown, expired and revoked tokens are the same 404. `Cache-Control: private, no-store`, `Referrer-Policy: no-referrer`. 30 a minute per client address. The token is never logged. |
```

In the row for `GET /api/v1/outlets/{outlet_id}/config`, append: "Also `billing`: `{mode, prices_include_tax, legal}`, where `legal` is null until the outlet has a legal profile and otherwise `{legal_name, trade_name, gstin, fssai_number, address, certificates}` (all of it is printed on every bill)."

In the "Staff routes" table, replace the row for `POST /api/v1/staff/visits/{visit_id}/complete-billing` with:

```markdown
| POST | `/api/v1/staff/visits/{visit_id}/complete-billing` | Outlets in `EXTERNAL` billing mode only: attest to the external POS bill and close exactly once. 409 `BILLING_MODE_DINEBRIDGE` for an outlet that bills from DineBridge. |
```

and extend two rows: `…/cancel-checkout` answers 409 `BILL_ISSUED` while the visit has an issued bill; `…/lines/{line_id}/undo` (and every other move of a unit) answers 409 `BILL_ISSUED` while the visit has a bill in force. The catalogue row gains "each item row has `tax_category_id`; the response also has `tax_categories` and `default_tax_category_id`", and the `PATCH /api/v1/staff/items/{item_id}` row gains "`tax_category_id` (a category of the tenant, or null for the outlet default)".

Add a section before "Event streams":

````markdown
## Billing

An outlet bills in one of two modes (`outlet_billing_settings.billing_mode`). `EXTERNAL`, the default: the restaurant's own POS issues the bill and staff attest to it with `complete-billing`. `DINEBRIDGE`: this system issues the GST bill, records the payments and closes the table when the bill is paid. An owner switches an outlet over in Settings once its legal profile and default tax category exist.

Roles below: ALL is every staff role of the outlet; TILL is owner, manager, cashier; MGR is owner, manager. Every route that writes a payment, a reversal, a tip or a credit note needs an `Idempotency-Key` header (8 to 200 characters); a retry with the same key answers 200 and writes nothing.

| Method | Path | Who | Purpose |
|---|---|---|---|
| GET, PUT | `/api/v1/staff/outlets/{outlet_id}/legal-profile` | GET: TILL. PUT: owner | The seller on the outlet's bills. PUT replaces the whole profile; `expected_version` must be the version the form was loaded with (null when there is none yet), else 409 `REVISION_CONFLICT`. 422 `INVALID_GSTIN` names what is wrong (check character, state, PAN). Answers `{profile, states, suggested_legal_name}`. |
| GET, PATCH | `/api/v1/staff/outlets/{outlet_id}/billing-settings` | GET: ALL. PATCH: owner | `{settings, tax_categories, missing, next_invoice_number, next_credit_note_number}`. PATCH takes any settings fields and `expected_version`. Switching `billing_mode`: 409 `LEGAL_PROFILE_MISSING`, 422 `INVALID_TAX_CATEGORY` (no default), 409 `VISITS_IN_CHECKOUT` (to `DINEBRIDGE` while a table is in checkout), 409 `BILLS_OUTSTANDING` (to `EXTERNAL` while a bill is issued). `service_charge_enabled: true` needs `acknowledge_service_charge_notice: true` (422 `SERVICE_CHARGE_NOTICE`). 409 `PREFIX_IN_USE` when another outlet with the same GSTIN uses the prefix. |
| POST | `/api/v1/staff/outlets/{outlet_id}/tax-categories` | owner, tenant-wide | `{code, name, rate_bp, hsn_sac}`: `rate_bp` is the total GST rate in basis points and must be even. |
| PATCH | `/api/v1/staff/tax-categories/{tax_category_id}` | owner, tenant-wide | `{name?, active?}`. Rate, code and HSN/SAC never change: create a new category. 409 `CATEGORY_IN_USE` when retiring an outlet's default. |
| GET | `/api/v1/staff/visits/{visit_id}/bill` | ALL | `{visit_status, mode, preview, bill, adjustments, payments, tips, previous_bills, blockers, buyer_details_required, settings, served_by, staff}`. `preview` is the estimate while no bill is in force; `blockers` lists what stops an issue (`BILLING_MODE_EXTERNAL`, `LEGAL_PROFILE_MISSING`, `TAX_SETTINGS_MISSING`, `VISIT_NOT_IN_CHECKOUT`, `OUTSTANDING_UNITS`, `NO_BILLABLE_UNITS`). |
| POST | `/api/v1/staff/visits/{visit_id}/bill` | TILL | `{expected_total_paise, buyer_name?, buyer_gstin?, buyer_address?}`. 201 with the snapshot above; 200 if the visit already has an issued bill (nothing is written). 409 `BILL_CHANGED` with `details.preview` when the total is no longer the one confirmed; 409 `VISIT_NOT_READY`, `NO_BILLABLE_UNITS`, `BILLING_MODE_EXTERNAL`, `EINVOICE_REQUIRED`, `SERIES_EXHAUSTED`; 422 `BUYER_DETAILS_REQUIRED` at a taxable value of ₹50,000 or more. |
| POST | `/api/v1/staff/visits/{visit_id}/adjustments` | TILL, narrowed by kind | `{kind, order_line_id?, method?, value_bp?, value_paise?, units?, reason?}`. `SERVICE_CHARGE` (TILL; the outlet's rate; "guest agreed"); `BILL_DISCOUNT` (MGR; a cashier only `PERCENT` up to `cashier_discount_limit_bp`); `LINE_DISCOUNT`, `COMPLIMENTARY` (MGR). One active adjustment per kind and target (409 `ADJUSTMENT_EXISTS`); 409 `BILL_ISSUED` while a bill is in force. |
| DELETE | `/api/v1/staff/adjustments/{adjustment_id}` | TILL: a manager, or whoever added it | Removes it. |
| POST | `/api/v1/staff/visits/{visit_id}/close-empty` | MGR | Closes a visit in checkout that has no billable unit, without a bill. 409 `VISIT_HAS_ORDERS`. |
| GET | `/api/v1/staff/outlets/{outlet_id}/bills?date=&status=` | TILL | The bills of one business day (today's by default). |
| GET | `/api/v1/staff/bills/{bill_id}` | ALL | `{bill, tips, visit_closed}`: what every route below also answers with. |
| GET | `/api/v1/staff/bills/{bill_id}/pdf?template=` | ALL | The bill as a PDF (A4 or the 80 mm roll; default: the outlet's). 120 a minute per person. |
| POST | `/api/v1/staff/bills/{bill_id}/payments` | TILL | `{tenders: [{method, amount_paise, reference?}], tip?: {amount_paise, tender_no?, staff_user_id?}}`. Methods `CASH`, `CARD_OFFLINE`, `UPI_OFFLINE`, `OTHER` (with its name in `reference`). 409 `OVERPAYMENT` with `details.due_paise`. The request that brings the payments to the total sets the bill `PAID` and closes the visit. |
| POST | `/api/v1/staff/payments/{payment_id}/reverse` | MGR | `{reason, replacement?: {method, reference?}}`. On a paid bill the replacement is required (409 `REPLACEMENT_REQUIRED`). 409 `ALREADY_REVERSED`. |
| POST | `/api/v1/staff/bills/{bill_id}/tips` | TILL | `{amount_paise, method, staff_user_id?}`: a tip by itself, on the bill's business day (409 `TIP_WINDOW_CLOSED`, `TIPS_DISABLED`). Shared by who served unless one person is named. |
| POST | `/api/v1/staff/bills/{bill_id}/void` | MGR | `{reason}`. Only an issued bill with zero net payments (409 `PAYMENTS_RECORDED`, `BILL_NOT_ISSUED`). The number stays used. |
| POST | `/api/v1/staff/bills/{bill_id}/credit-note` | MGR | `{reason, refunds: [{method, amount_paise, reference?}]}`: reverses a paid bill in full; the refunds must add up to its total (422 `REFUND_MISMATCH`). 409 `BILL_NOT_PAID`, `ALREADY_CREDITED`. |
| POST, DELETE | `/api/v1/staff/bills/{bill_id}/share-links` | TILL | POST: 201 `{url, expires_at}`; the URL is shown once. DELETE: revokes every live link of the bill. |

`Figures` (a preview and every bill): `document_type`, `prices_include_tax`, `round_to_rupee`, `uses_utgst`, `lines`, `tax_groups`, `adjustments`, and the amounts `gross_paise`, `line_discount_paise`, `bill_discount_paise`, `net_paise`, `service_charge_paise`, `taxable_paise`, `cgst_paise`, `sgst_paise`, `utgst_paise`, `round_off_paise`, `total_paise`. Every amount is integer paise, computed by `api/billing/tax.py`; clients never compute tax. A `Bill` adds `id`, `status` (`ISSUED`, `PAID`, `VOID`), `invoice_number`, `sequence_in_visit`, `replaces_invoice_number`, `issued_at`, `business_date`, `seller`, `buyer`, `paid_paise`, `due_paise`, `payments` and `credit_note`.

Events (payloads carry IDs and amounts, never names or reasons): `outlet.legal_profile_updated`, `outlet.billing_settings_updated`, `visit.adjustments_changed`, `bill.issued`, `bill.voided`, `payment.recorded`, `payment.reversed`, `bill.paid`, `tip.recorded`, `credit_note.issued`, and the existing `visit.closed`. Guests receive `bill.issued`, `bill.voided`, `bill.paid`, `visit.adjustments_changed` and `visit.closed` as type and ID only, and refetch `/api/v1/bill`.
````

In the "Rate limits" table, add:

```markdown
| Writes to the legal profile, billing settings and tax categories | 30 per hour | Staff user |
| Billing writes: issue, void, payments, reversals, tips, credit notes, share links, close-empty | 120 per minute | Staff user |
| Staff bill PDF downloads | 120 per minute | Staff user |
| Guest bill PDF downloads | 10 per minute | Guest access |
| Shared bill links (`/api/v1/shared-bills/{token}`) | 30 per minute | Client address |
```

- [ ] **Step 2: `docs/schema.md`**

In the first paragraph, change the table count: this phase adds 15 tables (`gst_state`, `tax_category`, `outlet_legal_profile`, `outlet_billing_settings`, `invoice_series`, `visit_adjustment`, `bill`, `bill_line`, `bill_tax_group`, `bill_adjustment`, `credit_note`, `payment`, `tip`, `tip_share`, `bill_share_link`). Run `docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT count(*) FROM pg_tables WHERE schemaname = '"'"'public'"'"'"'` after migrating and write the number it prints.

In "Visits, orders, and billing", replace the sentence "The existing POS remains authoritative for payment and invoices." with "It is written only by outlets in `EXTERNAL` billing mode; see Billing below."

Add a section before "Audit and event delivery":

```markdown
## Billing

`gst_state` is reference data (state codes and which territories charge UTGST). `tax_category` is tenant-level: a GST rate in basis points with its HSN/SAC; rate, code and HSN/SAC never change. `outlet_legal_profile` says who the seller is; `outlet_billing_settings` holds the billing mode, the default tax category, pricing and rounding, the service-charge and tip switches, number prefixes and the business-day start. Nothing is inherited between outlets.

While a visit is open there is no bill row: `visit_adjustment` holds its discounts, complimentary units and the voluntary service charge, and the estimate is computed on request. Issuing writes `bill` (figures, the seller and the settings frozen at that moment, a content hash), `bill_line` (one per order line with billable units), `bill_tax_group` (one per rate and HSN/SAC: taxable value and each half of the tax) and `bill_adjustment`, all in one transaction. `invoice_series` gives consecutive numbers per outlet, document kind, financial year, issuer and prefix. `payment` is insert-only: a reversal or a refund is a negative row. `credit_note` reverses a paid bill in full. `tip` and `tip_share` are kept apart from bills on purpose: a tip is not revenue. `bill_share_link` stores the hash of a token that opens one bill's PDF.

Enforced by the database, for every role including the owner: an issued bill changes only its state, `ISSUED → PAID` or `ISSUED → VOID` (`bill_state`); bill lines, tax groups, adjustments, payments, credit notes and tips are never updated or deleted, and bill children are written only in the transaction that inserts their bill; a series moves by exactly one and a document takes only the number just allocated; a bill is issued only for a visit in checkout; while a visit has a bill in force no order line of it changes and it stays in checkout; a visit with billable units closes only with a paid bill or a `closure_record`. At commit, deferred constraint triggers run `bill_assert_consistent`: lines, adjustments, tax groups, payments and the credit note of a bill add up (checks C1 to C11), or the transaction fails with SQLSTATE `DB001`. `billing_integrity_report()` runs the same checks over every bill, plus the number series (S1 to S4).

The API role may `INSERT` into the bill tables and `UPDATE` only: `bill (status, paid_at, voided_at, voided_by_id, void_reason)`, `invoice_series (next_serial)`, `visit_adjustment (removed_at, removed_by_id)`, `bill_share_link (revoked_at)`, `tax_category (name, active, updated_at)`. Row-level security: reading a bill needs the tenant; writing any bill table needs a signed-in member of the tenant; `invoice_series`, `tip`, `tip_share` and `bill_share_link` are staff-only for reading too; `gst_state` is readable by everyone.

Reporting (phase 6) reads `business_date` on `bill`, `payment`, `tip` and `credit_note` (the outlet's local date moved back by `day_start`, computed once at insert) through `bill_outlet_date_idx`, `payment_outlet_date_idx`, `credit_note_outlet_date_idx` and `tip_outlet_date_idx`; tax by rate and SAC is `bill` joined to `bill_tax_group`; item sales are `bill_line` joined to `order_line`.
```

In "Tenant isolation (row-level security)", add `gst_state` to the tables without a `tenant_id` and the sentence "The billing tables' privileges and policies are described under Billing."

- [ ] **Step 3: `docs/deployment.md`**

Add a section after "Backups and restore":

```markdown
## Bill PDFs

Bills are rendered on demand by WeasyPrint from the rows stored at issue; no PDF is stored. WeasyPrint needs Pango and HarfBuzz at run time. The application image installs them (`libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fontconfig`, one apt layer, about 55 MB; measure with `docker image ls dinebridge-app`), and the fonts are bundled in the repository under `api/billing/fonts/` (Noto, SIL Open Font License), so rendering never depends on fonts installed on the server.

- `api`, `worker` and `ops` share one image tag: after pulling this release run `docker compose build` once, then recreate the services.
- Check an image: `docker compose run --rm ops python -m api.billing.render_check` prints the size of an A4 and an 80 mm sample and exits non-zero if a library or a font is missing.
- With the API outside Compose (a developer laptop): `brew install pango` on macOS; if Python then still cannot find it, start with `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib`. On Debian or Ubuntu install the four packages above. Without them the API starts and every route works except the three PDF routes.
- Bill logos are read from the media store with `GetObject`, which the documented bucket policy already allows.

Once a day, after its dump, the `backup` service runs `SELECT count(*) FROM billing_integrity_report()` and treats anything but 0 as a failed run (`LAST_SUCCESS` is not updated). Rebuild its image after upgrading: `docker compose build backup`.
```

Add a section after "Known limitations of the phase 2 release" (or after the phase 3 sections if they follow it):

````markdown
## Upgrading an existing deployment to the phase 4 release

Nothing changes for staff or guests until an owner switches an outlet to "Bill from DineBridge": every outlet starts in `EXTERNAL` mode and the external-bill form works as before. Commands are for the single-server deployment; locally drop `sudo` and the two file options.

```sh
# 1. A backup first, as before every release.
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm backup once
# 2. The new image (it gains the PDF libraries), for api, worker and ops alike; and the backup image.
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build backup
# 3. Migrations 021 to 024, as the owner, through ops. They add tables, one nullable column on
#    menu_item, and triggers on order_line and dining_visit (each gives up after 5 s rather than
#    queue behind a long transaction: run it again if it reports a lock timeout).
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/migrate.py
# 4. The new code.
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d api worker backup
# 5. Proof that this image renders bills, and that the books are sound (no bills yet: "0 bill(s) checked").
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python -m api.billing.render_check
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python manage.py check_billing_integrity
```

Then deploy the frontend. The old code keeps working against the migrated database (it ignores the new tables), so steps 3 and 4 need no downtime, and the code can be rolled back as long as no outlet has switched to `DINEBRIDGE`. After an outlet has issued its first bill, do not roll the code back: the old `complete-billing` knows nothing of bills.

Per outlet, by its owner, in Settings: complete the legal profile (GSTIN, FSSAI number, address); choose the default tax category (5% for most restaurants, 18% inside a hotel classed as specified premises) and whether menu prices include GST; preview a bill on a live table and check it with the outlet's accountant (`docs/compliance.md`); then switch on "Bill from DineBridge". The switch is refused while any table of the outlet is in checkout.

Run `check_billing_integrity` (step 5's second command) after every later deploy, and whenever the daily backup reports a billing problem. If it fails: do not edit billing rows by hand (the triggers refuse it, on purpose); keep the output and find the cause first. `db/rollback/024_disable_billing_consistency.sql` switches off the commit-time checks only, for the case that a false positive stops bills from being issued.

## Known limitations of the phase 4 release

- Offline payments only (cash, card machine, UPI seen by the cashier). Online payment, refunds through a gateway and sending the bill by email or WhatsApp are phase 5.
- One bill per visit. Guests who share the cost use split tenders; bills per guest are not supported.
- Alcohol cannot be billed (it is outside GST). An outlet that serves it keeps billing drinks on its existing system.
- Full credit notes only; no partial refunds, no debit notes.
- No e-invoicing (IRN), no GSTR export files, no dynamic QR code. An outlet with `einvoice_applicable` set cannot issue a bill to a buyer with a GSTIN.
- The thermal bill is a PDF printed from the browser's print dialog; there is no direct printer or cash-drawer control.
- Tips are recorded and attributed; paying them out is a report of phase 6.
- The browser tests are not part of CI (as in phase 3); the PDF is checked in CI by text extraction and by rendering inside the built image, not by eye.
````

- [ ] **Step 4: `docs/compliance.md`**

```markdown
# Billing compliance: what is assumed, and what a chartered accountant must confirm

This is not legal advice. DineBridge issues GST bills for dine-in restaurant service in India. The design (`docs/superpowers/specs/2026-11-30-phase4-billing-design.md`, section 12) lists the rules it relies on with their sources, checked on 2026-11-29; several rest on reproductions of the rules, not on the official text. Before an outlet's first real bill, its chartered accountant reviews a sample Tax Invoice (and a Bill of Supply if the outlet is on composition) and answers the questions below. Each has a default that the software uses until told otherwise.

| # | Question for the accountant | What the software does today | Where it lives |
|---|---|---|---|
| 1 | Is any particular required by Rule 46, Rule 49 or Rule 53(1A) missing from the bill layout | Prints the fields of the design's section 7 | `api/billing/templates/billing/v1/` |
| 2 | Is a signature needed on a printed bill; is "computer-generated document, no signature required" acceptable | Prints that line; no signature block | the same template |
| 3 | May the invoice total be rounded to the rupee while the tax lines stay in paise (s.170) | Yes; per outlet `round_to_rupee` can be switched off | `api/billing/tax.py`, step 8 |
| 4 | May Tax Invoices, Bills of Supply and Bills share one number series per outlet; is a bill voided before payment reported as a cancelled number, without a credit note | Yes to both | `invoice_series`, `service.void_bill` |
| 5 | Is a voluntary tip passed to staff outside the value of supply, also when paid by card with the bill | Yes: tips are never taxed and never on the bill | `tip`, `tip_share` |
| 6 | Is a voluntary service charge taxed at the rate of the food | Yes: it is spread over the rate groups | `tax.py`, step 4 |
| 7 | Are complimentary items shown at nil value with no GST | Yes | `tax.py`, step 2a |
| 8 | Is everything served for consumption in the restaurant, packaged water and soft drinks included, taxed at the restaurant-service rate under SAC 996331 | Yes: one default category per outlet; a dish may name another | `tax_category`, `menu_item.tax_category_id` |
| 9 | For an outlet in a hotel: is it "specified premises" this year (18%), and how is a yearly change handled | The owner chooses `GST18`; changing the default on 1 April changes bills from then on | `outlet_billing_settings.default_tax_category_id` |
| 10 | Are the state codes and the territories that charge UTGST (04, 26, 31, 35, 38) right | The seed of migration 021 | `gst_state` |
| 11 | May a composition restaurant serve alcohol; which states have the ₹75 lakh limit | Not enforced | (nothing) |
| 12 | For composition and unregistered sellers, what is the right document for a refund after payment | "Refund Note", from the credit-note series | `credit_note`, the template |
| 13 | How many HSN/SAC digits are required on consumer bills at the outlet's turnover | Six, always | `tax_category.hsn_sac` |
| 14 | How are credit notes to unregistered guests, and the time limit of s.34, reported | Recorded with date and bill reference; reporting is the accountant's | `credit_note` |

Also assumed, and to be raised with the accountant if they apply to the outlet:

- **Service charge.** The CCPA guidelines of 4 July 2022, upheld by the Delhi High Court on 28 March 2025 (appeals pending), forbid adding a service charge by default. The software never adds one by default: it is off per outlet, the owner must acknowledge a notice to switch it on, and even then a member of staff adds it to one bill at a time ("guest agreed"). Its printed name is fixed: "Service charge (voluntary)".
- **E-invoicing.** Mandatory for invoices to registered buyers above the turnover threshold; DineBridge does not issue e-invoices. Set `einvoice_applicable` for such an entity: bills to a buyer with a GSTIN are then refused.
- **Alcohol.** Outside GST; not billable here.
- **Buyer details.** Required from a taxable value of ₹50,000; the issue is refused without the buyer's name and address.
- **Records.** Nothing in this system deletes billing data; books must be kept for 72 months after the annual return's due date.

Record the accountant's answers, the date and the sample documents they saw next to the outlet's onboarding notes. A "no" to any default is a change request before that outlet goes live, not a setting.
```

- [ ] **Step 5: `README.md`**

Under "Staff portal", add a paragraph:

```markdown
**Billing.** An outlet can bill from DineBridge instead of an external POS: an owner completes the outlet's legal profile and tax settings under Settings and switches "Bill from DineBridge" on. Cashiers then issue the GST bill from the table's panel, record cash, card and UPI payments (the table closes when the bill is paid), and print or share the PDF. Bill PDFs need Pango on the machine that runs the API (`brew install pango` on macOS; the Docker image has it): see `docs/deployment.md`, "Bill PDFs", and `docs/compliance.md` for what an accountant must confirm first.
```

- [ ] **Step 6: `.claude/napkin.md`**

The "Domain Behavior Guardrails" category is at its limit of ten, so two pairs are merged to make room. Merge item 8 into item 3, and item 10 into item 9, then add the two new items and renumber:

```markdown
3. **[2026-11-29] Money is integer paise; ledgers are append-only, for the app role and the owner**
   Do instead: store `*_paise bigint`; only INSERT into `audit_event`, `domain_event`, `line_progress_event`, `closure_record` and the bill tables from API code; never UPDATE or DELETE them; schema fixes go in a migration.
```

```markdown
8. **[2026-11-30] Events are signals, snapshots are the truth; a stream needs `Accept: text/event-stream`**
   Do instead: after a state change call `append_event` and let clients refetch; keep `streams.guest_frame` an allow-list (id and type only). In tests open stream routes with the `sse()` helper of `tests/test_stream_routes.py` (the test client sends no `Accept` header and hides 406s), drive generators with `async_to_sync`, and close an unread stream with its `close(response)` helper.
9. **[2026-12-02] An issued bill is never edited; corrections are new rows**
   Do instead: void and reissue before payment, a credit note after; compute every figure with `api/billing/tax.py::compute` (integers only) and nowhere else; after any billing change run `uv run pytest tests/test_tax.py tests/test_billing_schema.py` and `manage.py check_billing_integrity`.
10. **[2026-12-02] Deferred billing checks fire at commit, and a test never commits**
   Do instead: call `billing.flush_constraints()` (tests/billing.py) where a test should see what a commit would; put a deliberately wrong row inside `with pytest.raises(DatabaseError), transaction.atomic():` so it is rolled back, or the test fails at teardown.
```

In "Shell & Command Reliability", add:

```markdown
6. **[2026-12-02] Bill PDFs need Pango; the three Compose services share one image**
   Do instead: `brew install pango` (then `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib` if it is still not found) before `tests/test_bill_document.py`; after a dependency or Dockerfile change run `docker compose build` once and check with `docker compose run --rm ops python -m api.billing.render_check`.
```

- [ ] **Step 7: Commit**

```bash
git add README.md docs/api.md docs/schema.md docs/deployment.md docs/compliance.md .claude/napkin.md
git commit -m "docs: billing routes, schema, PDF dependencies, the phase 4 upgrade procedure and the accountant's checklist"
```

---

### Task 22: Final verification

No new code. This task proves the phase against the spec's "Done when", on a freshly built stack and in a real browser, and collects what goes into the pull request.

- [ ] **Step 1: Automated suites, from a clean state**

```bash
uv run pytest -q
for i in 1 2 3 4 5; do uv run pytest tests/test_billing_concurrency.py -q || break; done
set -a; . ./.env; set +a; TEST_REDIS_URL=redis://127.0.0.1:$REDIS_PORT/15 uv run pytest -q
POSTGRES_DB=dinebridge_test uv run python manage.py check_billing_integrity
uv run python db/migrate.py
docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/tests/001_integrity.sql
docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/tests/002_billing_integrity.sql
cd frontend && npm run build
```

Expected: every test passes in both pytest runs; the concurrency file passes five times; the integrity command prints `no problems` for the bills the suites committed; the four migrations are applied or already applied; both SQL files end without error; the frontend builds. Never use port 6379 here, and never print `.env`.

- [ ] **Step 2: The image, and the browser suite on a freshly built stack**

```bash
docker compose build
docker image ls dinebridge-app
docker compose up -d db redis api worker
docker compose run --rm ops python db/migrate.py
docker compose run --rm ops python -m api.billing.render_check
docker compose run --rm ops python manage.py check_billing_integrity
(cd frontend && npm run dev) &
cd frontend/e2e && npm ci && npm test
```

Expected: the image builds with the Pango layer (write its size into the pull request, next to the size before); `render_check` prints the sizes of an A4 and an 80 mm sample; the integrity command exits 0; the browser suite prints `36 passed` (28 from phase 3, 8 new). Run `npm test` a second time straight away: it must pass again.

- [ ] **Step 3: Check each "Done when" item of the spec**

| Spec criterion | Evidence |
|---|---|
| An owner completes a legal profile with a real GSTIN, switches the outlet on, and a cashier issues `INV/2627/000001`, takes ₹1,500 by UPI and the rest in cash, and the table closes | `08-billing.spec.ts`; `test_the_owner_writes_the_legal_profile_and_only_the_till_reads_it`, `test_billing_from_dinebridge_stays_off_until_the_profile_and_the_default_category_exist`, `test_a_cashier_issues_the_bill_and_it_is_stored_complete`, `test_a_split_payment_settles_the_bill_and_closes_the_table_once`; manual check 2 below |
| The guest at that table sees the same bill on their phone and downloads a PDF whose totals match examples A to F to the paisa for the corresponding inputs | `09-guest-bill.spec.ts`; `test_a_guest_sees_the_estimate_then_the_bill_and_still_after_the_table_has_closed`; the six example tests of `tests/test_tax.py` (the PDF prints the stored figures: `tests/test_bill_document.py`) |
| A manager voids an issued bill, the cashier reissues it, and the two numbers are consecutive with the first marked cancelled | `test_a_manager_voids_an_unpaid_bill_and_the_reissue_takes_the_next_number`; `test_a_void_bill_is_marked_cancelled_and_says_nothing_about_payment`; `08-billing.spec.ts` |
| Fifty concurrent issues produce fifty consecutive numbers | `test_fifty_bills_issued_at_once_take_fifty_consecutive_numbers`, five runs in Step 1 |
| As the app role, no statement can change an amount on an issued bill, and a hand-made inconsistent bill cannot commit | `test_an_issued_bill_cannot_be_altered_by_any_statement_of_the_api_role`, `test_the_api_role_may_insert_into_the_billing_ledgers_and_nothing_more`, `test_a_hand_made_inconsistent_bill_cannot_commit`; for the owner role `test_the_owner_role_cannot_edit_the_books_either_and_the_report_finds_what_a_disabled_trigger_let_in` |
| `check_billing_integrity` exits zero in CI and after the pilot outlet's first day | the CI step of Task 14 on the pushed branch; the second half is an operations item: run it through `ops` after the first day and record the output |
| An outlet without a legal profile behaves exactly as it does today | `test_the_external_bill_flow_is_untouched_for_an_outlet_that_has_not_switched`, `test_an_outlet_that_bills_elsewhere_has_no_estimate`, `test_an_outlet_that_bills_elsewhere_shows_guests_no_estimate`; the phase 1 to 3 suites and `01-baseline.spec.ts`, unchanged |
| The outlet's chartered accountant has reviewed a sample Tax Invoice (and Bill of Supply if applicable) and the CA items are answered | not something a test can show: `docs/compliance.md` is the list; the two sample PDFs of `render_check` and a bill from manual check 2 are what to send. Record in the pull request that this is open until a pilot outlet's accountant has answered |

- [ ] **Step 4: Manual pass in a real browser**

With the stack of Step 2, seed a restaurant: `docker compose run --rm -T ops python manage.py seed_e2e_tenant` (use the printed emails, password and `qr_path`s with `http://127.0.0.1:5173`).

1. **Before the switch.** As the cashier, take a table through checkout: the external-bill form is there and works exactly as before. As the owner, Settings shows the two new panels and "Bill from DineBridge" greyed out with what is missing.
2. **The whole flow.** As the owner: legal profile with GSTIN `29ABCDE1234F1ZW` (the form fills state Karnataka and the PAN), FSSAI `12345678901234`, an address; default category 5%; switch on. A phone scans T1 and orders two dishes; kitchen and waiter serve them. Cashier: Start checkout; the panel shows the estimate with CGST and SGST lines and a whole-rupee total; Issue bill: the number is `INV/` + this year + `/000001`. Take payment: ₹1,500 by UPI with a reference and the rest in cash, with ₹2,000 "received": the sheet shows the change, the button reads "Record ₹… and close table", and the table is free afterwards.
3. **The documents.** From the Bills list open the bill: Print opens the 80 mm PDF, Download the A4 one. Read both against section 7 of the spec: seller block, FSSAI number, number and date, table, lines with SAC, taxable value, CGST and SGST at 2.5%, round-off, total in figures and in words, the tenders, "PAID". Rename the dish and change the legal name, then open the PDF again: nothing in it changed.
4. **Indian scripts.** Add a dish named `पनीर टिक्का` and one named `தோசை`, bill them, and look at both PDFs: the conjuncts and vowel signs are joined correctly, and ₹ is a rupee sign, not a box.
5. **Corrections.** Issue a bill on T2 with the service charge added, void it as the manager with a reason, remove the service charge, reissue: the numbers are consecutive and the first PDF says CANCELLED. On the paid bill of step 2, issue a credit note with a cash refund: `CRN/…/000001`, and the bill names it.
6. **The guest.** The phone at T2 sees "Estimate" before the issue, the bill with its number after, "Download PDF" works, and after payment the bill is still there although the menu says the visit has ended. A phone that scans T2 afterwards sees no bill.
7. **Share.** Create a share link, open it in a private window: the PDF. Revoke it: 404. Search the API's log for the token (`docker compose logs api | grep <token>`): nothing.
8. **Composition.** Seed another restaurant, set its profile to Composition: the document is titled "Bill of Supply", begins with "composition taxable person, not eligible to collect tax on supplies", and shows no tax line.

- [ ] **Step 5: Pull request notes**

Write into the pull request description: the results of Steps 1 and 2 (date, test counts, image size before and after); every step of this plan that was marked **Unverified** and what its first run showed; anything in Step 4 that did not behave as described; that the accountant's review (`docs/compliance.md`) is open; and the limitations listed in `docs/deployment.md`. Do not merge with an Unverified step that was never run.

- [ ] **Step 6: Commit**

Nothing to commit unless a check above led to a fix. A fix gets its own commit with the test that shows it:

```bash
git add <the files of the fix>
git commit -m "fix(billing): <what was wrong>"
```
