# Phase 6 design: analytics

Date: 2026-12-03. Status: awaiting review. Sources checked 2026-11-29 (section 10).

## Context

After phase 4 DineBridge holds every bill, tax line, tender, discount and tip of an outlet, and since phase 1 it has held every order line and every status change with its time and actor. Nothing reads them back as a report. A manager who wants yesterday's sales counts bills; an owner with three outlets has no single number.

The brief asks that managers "can see the total orders, orders by item and the total sale day wise, month wise and week wise, rush hours etc." This phase delivers that, plus the reports a restaurant needs once the software is its POS: how the money came in, the tax collected by rate, what was discounted, voided or cancelled and why, how long the kitchen and the floor take, how tables turn, and what each member of staff did, including tips.

It adds no new facts. Every number is derived from rows that phases 1–5 wrote, and the design's main obligation is that the numbers **reconcile to the bills**.

What this design takes from earlier phases:

| From | Used here | Change this phase asks of it |
|---|---|---|
| Phase 4 section 11 (`business_date` on `bill`, `payment`, `tip`, `credit_note`; the four covering indexes; `bill_tax_group`, `bill_adjustment`) | Every money report | None |
| Phase 4 `outlet_billing_settings.day_start`, `outlet.timezone` | The business day | None |
| Phase 4 `closure_record` for outlets in `EXTERNAL` mode | Shown apart, labelled | None |
| Phase 1 and 3 ledgers (`orders`, `order_line`, `line_progress_event` with `reverses_id`, `service_request` timestamps, `dining_visit`) | Orders, rush hours, preparation and service times, turnover | Four indexes (section 8) |
| Phase 5 `jobs` service and role `dinebridge_jobs` | Maintains the roll-up tables | One more loop; one more `due_*` function; write privileges on four tables |
| Phase 5 `gateway_refund.settled_method`, `payment_attempt` (`UNAPPLIED`) | Payment-method mix; "online payments returned" | None |
| Phase 5 `GET /staff/outlets/{id}/my-tips` | A staff member's own tips | None: it stays the only report a non-manager sees |

Migrations are numbered 030–031, assuming phase 5 takes 025–029.

## Goals

1. A manager opens one screen and sees today's orders, sales and how busy the outlet is, without waiting.
2. Sales by day, week and month; orders by item; rush hours; payment methods; tax by rate; discounts, voids and cancellations with reasons; kitchen and service times; table turnover; staff activity and tips.
3. Every money figure equals the sum of the bills it is made from, to the paisa. The identities of section 2 are asserted by tests and by the daily integrity run.
4. An owner sees each outlet and a roll-up of the whole tenant. A manager sees their outlet. Nobody else sees a report.
5. A year of a busy outlet's data answers within the budget of section 8.
6. Reports can be exported to CSV that opens correctly, and safely, in a spreadsheet.

## Out of scope

- GSTR-1, GSTR-3B and CMP-08 export files. The tax report gives an accountant the figures; producing portal files is separate work (phase 4, section 12, "Deferred").
- Profit, food cost, inventory and wastage. DineBridge knows prices, not costs.
- Forecasting, staffing suggestions, anomaly alerts, scheduled or emailed reports.
- Guest-level analytics of any kind: repeat visits, spend per person, contact lists. Guests are not identified, and section 7 keeps it so.
- Settlement reconciliation against the gateway's payouts and fees. The restaurant's Razorpay dashboard is the record of what reached the bank.
- Tip payout. The staff report says what each person is attributed; paying it is the restaurant's act.
- Custom report builders, saved views, pivoting. Fixed reports with a date range.
- A separate analytics database or read replica. Section 3 says when that changes.
- Covers (number of diners). No head count is recorded anywhere.
- Comparing outlets of different tenants, or any platform-wide benchmark.
- PDF and Excel exports. CSV only.

## 1. The business day

A restaurant open until 2 a.m. wants one night in one day. Phase 4 defines the rule and stores its result:

```
business_date(t) = date of ( t at the outlet's time zone  −  day_start )
```

with `outlet.timezone` (default `Asia/Kolkata`) and `outlet_billing_settings.day_start` (default `00:00`).

| Fact | Its business date |
|---|---|
| `bill`, `credit_note`, `payment`, `tip` | The stored `business_date` column, fixed at insert (phase 4) |
| `orders` | Computed from `placed_at` |
| `line_progress_event` | Computed from `occurred_at` |
| `service_request` | Computed from `requested_at` |
| `dining_visit` | Computed from `closed_at` (turnover, duration) |

- **Weeks** start on Monday. **Months** are calendar months. A "financial year" preset runs 1 April to 31 March, as invoice numbering does.
- **Changing `day_start`** affects new rows only. Stored business dates and stored roll-ups are not rewritten; a report that spans the change shows both rules side by side, each correct for its own day. The settings screen says so when the value is edited.
- **A visit that spans the cutover** is not split: its orders count on the day they were placed, its bill on the day it was issued. Totals over any range are unaffected; only the two neighbouring days differ from what a visit-based count would show.
- **"Today"** is the business date of now. It is open until the next cutover and is always computed from the facts, never from a roll-up.
- **Hours** in the rush-hour report are local clock hours (0–23) at the outlet's time zone.
- Computing the date for a timestamp column in SQL: `((occurred_at AT TIME ZONE %(tz)s) - %(day_start)s::interval)::date`, with the bounds of the requested range converted to UTC in Python first so the range predicate stays on the indexed timestamp column.

## 2. Metric definitions

One rule decides everything: **a sale is a bill**. Not an order, not a payment.

### What counts

| Thing | Treatment |
|---|---|
| Bill `ISSUED` or `PAID` | A sale on its `business_date`, at its stored figures. An issued bill is a sale even before it is paid; the unpaid part is shown as "Outstanding" |
| Bill `VOID` | Not a sale on any day. Listed under "Cancelled bills" with its number and reason. If it was voided after its business date closed, that day's figures change (section 3 handles the recomputation) |
| Credit note | Reduces sales on the **credit note's** `business_date`, by the bill's full figures. The original day is not changed (phase 4's rule) |
| Cancelled units | Never billed, so never in sales. Reported as "Cancelled before billing" with quantity, menu value and reason |
| Complimentary units | On the bill at nil value. In gross at menu price and removed again as "Complimentary"; reported with quantity, menu value, reason and who granted it |
| Discounts | Line and bill discounts as stored on the bill; reported by kind, reason and who granted |
| Service charge | Part of taxable value (phase 4). Shown as its own line; never merged into food sales |
| Tips | **Never** in sales, tax or collections. Their own report. Stored in their own tables so that no sales query can reach them |
| Round-off | Its own line between tax and the billed total |
| Payments | "Collected" on the payment's `business_date`, by method. Reversals and refunds are negative rows and net out on the day they happened |
| Online capture that could not be applied (phase 5 `UNAPPLIED`) | Not collected: no payment row exists. Listed as "Online payments returned" |
| Visits billed outside DineBridge (`closure_record`, `EXTERNAL` mode) | Shown in a separate block: count, the total the cashier typed, the payment label. Never added to DineBridge sales and never itemised |

### Measures

All in integer paise, per outlet and business date, over bills that are not void. Names are the JSON field names.

| Measure | Definition |
|---|---|
| `bills` | Count of bills |
| `gross_paise` | `Σ bill.gross_paise` (menu price × billed units) |
| `complimentary_paise` | `Σ bill_adjustment.amount_paise` where `kind = 'COMPLIMENTARY'` |
| `line_discount_paise` | `Σ bill_adjustment.amount_paise` where `kind = 'LINE_DISCOUNT'` |
| `bill_discount_paise` | `Σ bill.bill_discount_paise` |
| `net_paise` | `Σ bill.net_paise` |
| `service_charge_paise` | `Σ bill.service_charge_paise` |
| `tax_in_prices_paise` | `Σ (cgst + sgst + utgst)` over bills with `prices_include_tax` |
| `taxable_paise` | `Σ bill.taxable_paise` |
| `tax_paise` | `Σ (cgst_paise + sgst_paise + utgst_paise)` |
| `round_off_paise` | `Σ bill.round_off_paise` |
| `billed_paise` | `Σ bill.total_paise` |
| `credit_notes`, `credited_paise`, `credited_taxable_paise`, `credited_tax_paise` | Credit notes whose own `business_date` is the day |
| **`net_sales_paise`** | `taxable_paise − credited_taxable_paise`. **The headline "Sales".** Before tax, after discounts, including any voluntary service charge, less credit notes |
| `collected_paise` | `Σ payment.amount_paise` whose `business_date` is the day |
| `outstanding_paise` | `Σ (total − paid)` over bills that are `ISSUED` now |
| `tips_paise` | `Σ tip.amount_paise` whose `business_date` is the day |
| `average_bill_paise` | `net_sales_paise / (bills − credit_notes)`, rounded half-up; absent when the divisor is 0 |

"Gross" and "net" are in **listed-price terms**, as phase 4 stores them: before tax where menu prices exclude GST, including it where they include it. `net_sales_paise` is always before tax, which is why it is the headline and the only sales figure added across outlets in the tenant roll-up.

### Reconciliation identities

For any outlet and any set of business dates, with every sum over the same set:

| # | Identity |
|---|---|
| R1 | `gross − complimentary − line_discount − bill_discount = net` |
| R2 | `net + service_charge − tax_in_prices = taxable` |
| R3 | `taxable + tax + round_off = billed` |
| R4 | Over the outlet's whole history: `Σ billed − Σ credited − Σ collected = outstanding` |
| R5 | Items report: `Σ net_paise over items = net`; `Σ credited_net_paise over items = Σ bill.net_paise of the bills credited in the range` |
| R6 | Tax report: `Σ taxable over rates = taxable` and `Σ tax over rates = tax`; CGST equals SGST plus UTGST on every row |
| R7 | Payments report: `Σ over methods = collected` |
| R8 | Tips: `Σ over staff = tips` |
| R9 | Hours report: `Σ over hours of orders, units and bills = the day's orders, units and bills` |
| R10 | For every closed day: the stored roll-up rows equal what the roll-up query returns from the facts now |

R1–R3 follow from phase 4's row constraints and its checks C2, C3 and C5; they are restated here because a report that joins or filters carelessly can still break them. R4 is the bridge between sales and money: everything billed is either credited, collected or still owed. A void bill has net payments of zero (phase 4, C9), so its reversed tenders cancel inside `collected`.

### Operational measures

| Measure | Definition |
|---|---|
| `orders` | Count of `orders` placed on the day whose visit is not `VOID` and was not `PENDING` at the time of the report (a held order is not yet an order) |
| `units_ordered` | `Σ order_line.quantity` of those orders |
| `units_cancelled` | `Σ line_progress_event.quantity` where `to_state = 'CANCELLED'`, by the event's day, with `reason` |
| `units_served` | `Σ quantity` of `to_state = 'SERVED'` events, less those later reverted (an event that another event's `reverses_id` points at, and the reverting event itself, are both left out everywhere) |
| Kitchen wait | For each `QUEUED → PREPARING` event: its time minus the order's `placed_at` (or the visit's `confirmed_at` when later: a held order waits for acceptance, not for the kitchen) |
| Preparation time | For each `PREPARING → READY` event: its time minus the latest `→ PREPARING` event of the same line at or before it |
| Pass wait ("service time") | For each `READY → SERVED` event: its time minus the latest `→ READY` event of the same line at or before it |
| Order to table | For each `→ SERVED` event: its time minus the order's `placed_at` |
| Call response | `acknowledged_at − requested_at` for service requests of kind `WAITER` that were acknowledged |
| Call resolution | `resolved_at − requested_at` |
| Table acceptance wait | `confirmed_at − started_at` for visits that were `PENDING` |
| Visit duration | `closed_at − coalesce(confirmed_at, started_at)` for `CLOSED` visits |
| Turnover | `CLOSED` visits with a paid bill, per active table, per day |

Every duration is weighted by the event's `quantity` (three plates made ready together count three times) and stored as a count, a sum, a maximum and a histogram with fixed edges at 2, 5, 10, 15, 20, 30, 45 and 60 minutes. Averages are `sum / count`; the median and the 90th percentile are read from the histogram and shown as a bucket ("10–15 min"), not as a false-precision number. Durations above four hours are counted in the top bucket and left out of sums: they are forgotten taps, not service.

## 3. Query strategy

### Sizes

A busy outlet: 60 tables turning five times is about 300 bills a day. Rounded up:

| Table | Per day | Per year |
|---|---|---|
| `bill` | 300 | 110,000 |
| `payment`, `tip` | 350, 100 | 130,000, 37,000 |
| `bill_line` | 1,200 | 440,000 |
| `orders`, `order_line` | 450, 1,500 | 165,000, 550,000 |
| `line_progress_event` | 5,000 | 1,800,000 |
| `service_request` | 400 | 150,000 |

### Decision per metric

| Report | Source | Why |
|---|---|---|
| Sales totals, by day, week, month | **Direct**, index-only on `bill_outlet_date_idx`, `credit_note_outlet_date_idx` | A year is 110,000 index entries carrying every column needed: tens of milliseconds |
| Payment methods | **Direct**, index-only on `payment_outlet_date_idx` | 130,000 entries a year |
| Tax by rate and SAC | **Direct**: bills from the index, joined to `bill_tax_group` by primary key | One or two groups a bill. A filing period is a month or a quarter |
| Discounts, complimentary, voids, credit notes | **Direct**: `bill_adjustment` by `(bill_id, kind)` for the range's bills | A few percent of bills carry one |
| Tips by day | **Direct** on `tip_outlet_date_idx` | Small |
| Table turnover and duration, per table | **Direct** on `dining_visit(outlet_id, closed_at)`; range capped at 92 days | 27,000 visits a quarter |
| Items | **Roll-up** `stat_item_day` | 440,000 bill lines a year, three joins from line to menu item, and the tenant roll-up multiplies it by the number of outlets. About 80 rows a day after roll-up |
| Rush hours | **Roll-up** `stat_hour_day` | Needs time-zone arithmetic over every order and line; 24 rows a day after |
| Kitchen and service times, calls | **Roll-up** `stat_service_day` | 1.8 million events a year, each paired with an earlier event of its line. This is the one report that cannot be direct |
| Staff | **Roll-up** `stat_staff_day` | Built from the same event pairing, plus tips and adjustments |
| Anything for **today** | **Direct**, through the same SQL as the roll-up, for the one open day | A day is at most 5,000 events |
| Tenant roll-up of money | **Direct**, `outlet_id = ANY(…)` on the same indexes | 20 outlets × 12 months is 2.2 million index entries: within the budget for that one screen, and cached. Revisit with a `stat_money_day` table when a tenant's range passes about 3 million bills |

Money is deliberately **not** rolled up. Direct queries on bills cannot drift from the bills, which is goal 3; the roll-ups are confined to counts and durations where a late correction changes little and a recomputation repairs it.

### Roll-up tables

All have `tenant_id`, `outlet_id` with FK `outlet(tenant_id, id)`, `business_date date`, row-level security with the standard policy, and are **read-only to the API role**.

| Table | Primary key | Columns |
|---|---|---|
| `stat_item_day` | `(outlet_id, business_date, variant_id)` | `item_id`, `item_name`, `variant_name` (the names on the bill lines, latest of the day); `qty`, `complimentary_qty`, `gross_paise`, `discount_paise`, `net_paise` (from `bill_line` of non-void bills issued that day); `credited_qty`, `credited_net_paise` (lines of bills whose credit note is dated that day); `served_qty`, `served_menu_value_paise` (from `SERVED` events that day, less reverted); `cancelled_qty`, `cancelled_menu_value_paise` |
| `stat_hour_day` | `(outlet_id, business_date, hour)` | `orders`, `units_ordered`, `visits_started`, `bills`, `net_paise` (bills by the hour of `issued_at`) |
| `stat_service_day` | `(outlet_id, business_date, metric)` | `metric CHECK IN ('KITCHEN_WAIT','PREP','PASS_WAIT','ORDER_TO_TABLE','CALL_RESPONSE','CALL_RESOLUTION','ACCEPT_WAIT','VISIT_DURATION')`, `n bigint`, `sum_seconds bigint`, `max_seconds integer`, `buckets integer[]` (nine counts) |
| `stat_staff_day` | `(outlet_id, business_date, staff_user_id)` | `prepared_units` (their `→ READY` events), `served_units`, `pass_wait_n`, `pass_wait_sum_seconds`, `calls_acknowledged`, `call_response_n`, `call_response_sum_seconds`, `cancelled_units`, `discounts_granted`, `discount_paise`, `complimentary_paise`, `bills_voided`, `tip_count`, `tips_paise` (their `tip_share` rows of tips dated that day) |
| `stat_day_state` | `(outlet_id, business_date)` | `status CHECK IN ('SETTLING','FINAL')`, `computed_at`, `runs smallint`, `dirty boolean NOT NULL DEFAULT false`, `calc_version smallint`, `day_start time`, `timezone text` (the rule the day was computed under) |

`item_id` and `variant_id` are plain UUIDs without foreign keys to the catalogue: a roll-up row must survive the archiving of a menu item, and the names are stored beside them.

`stat_item_day` keeps `served_*` as well as billed quantities for two reasons: an outlet still on `EXTERNAL` billing has no bill lines, and its item report shows served quantities at menu value, labelled "Served (not billed through DineBridge)"; and for every outlet the difference between served and billed is the "served but not billed" check a manager wants.

### One definition, two uses

Each roll-up table has one SQL function in the migration, `stat_item_day_rows(p_outlet uuid, p_date date)`, `stat_hour_day_rows`, `stat_service_day_rows`, `stat_staff_day_rows`, each `STABLE`, `SECURITY INVOKER`, returning rows of the table's type. The job stores what they return; the API calls the same functions for the open day and returns the rows without storing them. There is no second implementation that could disagree, and identity R10 is a direct comparison.

### The roll-up job

A fifth loop in phase 5's `jobs` service, `rollup_stats`, every five minutes:

```sql
SELECT tenant_id, outlet_id, business_date FROM due_stat_days(200);   -- definer function, executable by dinebridge_jobs only
```

It returns days that are closed and either have no state row, are `dirty`, or are `SETTLING` and due for their next run. For each, under that tenant's context, in one `REPEATABLE READ` transaction:

```sql
DELETE FROM stat_item_day    WHERE outlet_id = $1 AND business_date = $2;
INSERT INTO stat_item_day    SELECT * FROM stat_item_day_rows($1, $2);
-- the same pair for stat_hour_day, stat_service_day, stat_staff_day
INSERT INTO stat_day_state(…) VALUES (…)
ON CONFLICT (outlet_id, business_date) DO UPDATE
   SET computed_at = now(), runs = stat_day_state.runs + 1, dirty = false, status = …;
```

- **Idempotent.** A day is replaced whole. Running it twice, or twice at once (the second waits on the state row, which is locked first), gives the same rows.
- **Settling.** A day is computed at its close, again 6, 24 and 48 hours later, and is then `FINAL`. This catches everything that legitimately arrives late without tracking it: a manager's undo up to 15 minutes after a tap, a visit still open across the cutover, a tip recorded the same business day after the first run.
- **Late corrections after that.** One thing can change a `FINAL` day: a bill of that day being voided later (it was issued and left unpaid overnight). A trigger `AFTER UPDATE OF status ON bill` marks `(outlet_id, OLD.business_date)` dirty when the new status is `VOID`; the next run recomputes the day. The trigger function is `SECURITY DEFINER` and does one upsert; it is the only write this phase adds to another phase's transaction, and it happens on a rare, manager-only action.
- **Credit notes, refunds, payment reversals** need no recomputation: each is a new row dated the day it happened.
- **Privileges.** `dinebridge_jobs` is granted `INSERT, DELETE` on the four data tables and `INSERT, UPDATE` on `stat_day_state`. `dinebridge_app` has `SELECT` only on all five (the migration revokes the rest). The job still works under a tenant context, so the policies apply to it.
- **Lag.** `/readyz`'s `jobs` block gains the number of due days and the age of the oldest.

### Reading

A report for a range reads stored rows for days with a state row and calls the row functions for days without one (today, and a day the job has not reached). At most three days are computed on the fly per request; beyond that the response carries `preparing_days: ["2026-12-01", …]` and the screen says "Figures for 1 Dec are still being prepared." A day whose stored `day_start` or `timezone` differs from the current setting is flagged `rule_changed` so the screen can footnote it.

Each report request runs in one `REPEATABLE READ, READ ONLY` transaction with `SET LOCAL statement_timeout = '5s'`: every figure on a screen comes from one snapshot, so the identities hold on screen even while bills are being issued. A timeout answers 503 `REPORT_TIMEOUT`.

### Backfill

`docker compose run --rm ops python manage.py backfill_stats [--outlet ID] [--from DATE] [--to DATE] [--force]` computes every closed day in the range through the same functions, oldest first, one transaction per day, skipping `FINAL` days of the current `calc_version` unless `--force`. It is run once at rollout for the outlet's whole history and again after any change to a row function, which bumps `calc_version` so that `due_stat_days` returns every older day by itself.

## 4. Reports

All amounts are returned in paise and shown with phase 4's `rupees()`. Every report takes `from` and `to` (business dates, inclusive, at most 400 days apart) and answers for one outlet.

| Report | Contents |
|---|---|
| **Overview** | Tiles for the range: sales (`net_sales_paise`), bills, average bill, orders, units, collected, outstanding, tips, average order-to-table time. Each with the change against the previous period of equal length. A sales line by day. Top five items. The busiest hour. "Needs a look": cancelled bills, discounts above 20% of a bill, cancellations, calls answered slower than two minutes |
| **Sales** | By `grain` (day, week, month): every measure of section 2 in the order of identities R1–R3, so the table reads down from gross to billed; then credit notes, collected, outstanding. The external-billing block when it applies |
| **Items** | Per item and portion: quantity, complimentary quantity, net value, share of net, credited quantity; served and cancelled quantities. Sorted by quantity or value; category subtotals; "not sold in this period" for active items with nothing |
| **Rush hours** | A weekday × hour grid of average orders per hour, and for one chosen day the hourly orders, units, bills and sales. The three busiest and three quietest service hours in words |
| **Payments** | By method: count, amount, share; refunds and reversals as their own negative rows; online payments returned; tips by method |
| **Tax** | For registered outlets, by rate and SAC: taxable value, CGST, SGST or UTGST, total tax; totals; round-off; credit notes by rate (each note reverses its bill's groups); document counts: first and last number of each series in the range, how many issued, how many cancelled. For composition and unregistered outlets: value of bills only. Headed "For your accountant — not a return" |
| **Discounts and cancellations** | Discounts by kind, by reason and by who granted; complimentary items; cancelled bills with number, amount, reason and who; credit notes with reason; units cancelled before billing by reason and item |
| **Kitchen and service** | For each duration measure: count, average, the median and 90th-percentile buckets, the maximum; a line by day of preparation time and pass wait; calls: how many, share acknowledged within 60 and 120 seconds (phase 3's amber and red) |
| **Tables** | Per table: visits, turns per day, average duration, sales, average bill; totals; visits rejected at the gate (`VOID` from `PENDING`) |
| **Staff** | Per person: role, units prepared, units served, average pass wait, calls answered and average response, cancellations, discounts granted, bills cancelled, tips attributed (count and amount) |

### Empty and low-data states

| Situation | Screen |
|---|---|
| No bills in the range | Tiles show "—", not "₹0.00"; one line: "No bills in this period." Charts are replaced by that line, not drawn empty |
| First day of use | "Reports fill in as you take orders. Today so far: …" with the live figures |
| No previous period to compare | The change indicator is omitted |
| Fewer than 20 events behind a duration | The average is shown with "from 7 orders"; no median or percentile |
| Outlet on external billing | Sales, tax and payment reports show the external block and "Switch on billing in DineBridge to see itemised sales"; orders, rush hours, kitchen and staff reports work fully |
| A staff member with no activity | Not listed |
| Tips switched off | The tips column and tile are absent |
| Days still being prepared | The banner of section 3 |

## 5. Routes and roles

All paths have the `/api/v1` prefix; all are `GET`.

| Path | Decorator | Entity | Roles | Limit |
|---|---|---|---|---|
| `/staff/outlets/{outlet_id}/reports/{report}?from=&to=&grain=` with `report` in `overview`, `sales`, `items`, `hours`, `payments`, `tax`, `adjustments`, `service`, `tables`, `staff` | staff | outlet | `OWNER`, `MANAGER` | `REPORT` 60/minute per user |
| `/staff/outlets/{outlet_id}/reports/{report}/export?from=&to=&grain=` | staff | outlet | `OWNER`, `MANAGER` | `REPORT_EXPORT` 20/hour per user |
| `/staff/tenants/{tenant_id}/reports/{report}?from=&to=&grain=` with `report` in `overview`, `sales`, `items`, `payments`, `tax` | staff, `scope="tenant"` | tenant | `OWNER` | `REPORT_TENANT` 20/minute per user |
| `/staff/tenants/{tenant_id}/reports/{report}/export` | staff, `scope="tenant"` | tenant | `OWNER` | `REPORT_EXPORT` |

- `staff_route` applies its `limit` to non-GET requests only, so these limits are applied inside the views, as phase 4 does for its PDF routes.
- `resolve_entity` gains one kind, **`tenant`**, returning `tenant_id` only (`outlet_id` and `brand_id` NULL); the migration restates every earlier kind. `LABELS` gains "Restaurant group". With `scope="tenant"` only a tenant-wide membership counts, so an owner of a single outlet reaches their outlet's reports and not the roll-up.
- The tenant roll-up returns the tenant total and one row per outlet. Items are matched across outlets by the brand's `variant_id`. Sales, tax and collections add; durations, tables and staff are per outlet only and have no tenant route.
- Cashiers, waiters and kitchen staff get 403 on every route here. Their one figure is their own tips (phase 5).
- No new events. Reports are pulled; the screen for "today" refetches when the staff stream delivers `bill.issued`, `bill.paid`, `bill.voided`, `payment.recorded` or `credit_note.issued`, at most once every 30 seconds.

| | Owner (tenant-wide) | Owner (one outlet) | Manager | Cashier, waiter, kitchen | Guest |
|---|---|---|---|---|---|
| Outlet reports and export | every outlet | their outlet | their outlet | — | — |
| Tenant roll-up | ✓ | — | — | — | — |
| Staff report | ✓ | ✓ | ✓ | — | — |
| Own tips (phase 5) | ✓ | ✓ | ✓ | ✓ | — |

Errors: `RANGE_TOO_LONG` (422, over 400 days, or over 92 for `tables`), `RANGE_INVALID` (422), `REPORT_TIMEOUT` (503).

Audit: `report.exported` with the report name and range, on every export. Viewing a report is not audited.

## 6. Export, caching and limits

### CSV

- UTF-8 with a byte-order mark (Excel on Windows otherwise misreads ₹ and Indian scripts), CRLF line ends, every field quoted, quotes doubled (RFC 4180).
- First lines: the outlet's trade name, the report, the range, the time generated and "Business day starts at 04:00" when it is not midnight. Then a header row and the data.
- Amounts are rupees with two decimals and no separators or symbol (`2577.00`), so they are numbers in every locale. Dates are `YYYY-MM-DD`.
- **Formula injection.** Item names, discount reasons, void reasons and staff names are typed by people. Any text cell whose first character, after leading spaces, is `=`, `+`, `-`, `@`, a tab or a carriage return is prefixed with an apostrophe. This is applied by the one function that writes a text cell; numeric cells are written by a different function that accepts only `int` and emits digits, so a negative amount is not escaped. A test feeds `=HYPERLINK(…)`, `+1`, `-1+1`, `@SUM`, a leading tab and a leading space before `=` through every exportable text column.
- `Content-Disposition: attachment; filename="sales_2026-11-01_2026-11-30.csv"`, built from fixed words and dates only. `Cache-Control: private, no-store`. `X-Content-Type-Options: nosniff` is already set by Caddy.
- Generated in the request from the same data as the screen and streamed. No file is stored.

### Caching

Report JSON is cached in the Django cache (Redis) under `rep:{calc_version}:{tenant_id}:{outlet_id or '*'}:{report}:{from}:{to}:{grain}`:

| Range | Lifetime |
|---|---|
| Includes the open business day | 30 seconds |
| Closed days only | 10 minutes |

The cache is read only after the route has authorised the caller, and the key carries the tenant and outlet, so one tenant's entry cannot answer another's request. Entries above 256 KB are not cached. A recomputed day is visible at most 10 minutes late; the screen shows "as of 14:32" from the response's `generated_at`. Responses carry `Cache-Control: private, no-store`: the browser does not keep financial data.

Redis runs with `allkeys-lru` and 128 MB; report entries are small and short-lived and may be evicted at any time without effect.

## 7. Privacy

- **No guest-level data.** No report query reads `browser_access`, `receipt_send`, `bill.buyer_*`, a nickname or a contact. A test parses the SQL of the report module and the four row functions and fails if any of those identifiers appears. The smallest unit any report shows is a bill (by number, in the cancelled-bills and credit-note lists only) or a table.
- **Order notes** are never included.
- **Staff-level data** is shown only in the Staff report and the "who granted" columns, to owners and managers of that outlet. A manager sees every member of the outlet's team including owners and other managers: the figures are what they did at work, and the manager is accountable for the floor. Staff are shown by full name and role as on the team screen. Staff rows are never included in the tenant roll-up.
- **A staff member's own data.** Each person sees their own tips (phase 5). Nothing else per person is exposed to that person in this phase; a "my day" view is a later, separate decision.
- **Retention.** Roll-ups hold counts and sums per staff member per day and are kept as long as the facts they summarise. When a staff account is removed from a tenant the rows stay (they are the outlet's operating record) and the report shows the stored name.
- Staff activity figures are personal data of employees held by their employer. *To confirm with counsel: that showing them to the outlet's managers needs no further notice under the DPDP Act than the employment relationship already provides.*

## 8. Performance

### Budget

Measured on the seeded year of section 9 (one outlet: 110,000 bills, 440,000 bill lines, 1.8 million events), PostgreSQL 18 on the pilot's instance size, cold report cache, warm database cache:

| Request | p95 |
|---|---|
| Overview, today | 150 ms |
| Any outlet report, 31 days | 200 ms |
| Any outlet report, 366 days | 500 ms |
| Tax report, one quarter | 300 ms |
| Tenant overview, 10 outlets, 366 days | 1,500 ms |
| CSV export, 366 days | 2,000 ms |
| Roll-up of one closed day | 2,000 ms |
| Backfill | 1 year of one outlet in under 15 minutes |

A CI job runs the seeded-year fixture and fails when a budget is exceeded by more than 50%, so a slow query is caught as a regression rather than by a manager.

### Indexes

Phase 4 provides `bill_outlet_date_idx`, `payment_outlet_date_idx`, `credit_note_outlet_date_idx`, `tip_outlet_date_idx`, `tip_share(staff_user_id)`, `bill_line(bill_id)` and `bill_adjustment(bill_id, kind)`. `orders_outlet_placed_idx ON orders(outlet_id, placed_at)` exists since migration 001. This phase adds:

| Index | For |
|---|---|
| `line_progress_event_outlet_time_idx ON line_progress_event(outlet_id, occurred_at)` | The roll-up reads one outlet-day of events. Today the table is indexed by `(line_id, id)` only |
| `service_request_outlet_time_idx ON service_request(outlet_id, requested_at)` | Call metrics; the existing index on these columns is partial (unresolved requests only) |
| `dining_visit_outlet_closed_idx ON dining_visit(outlet_id, closed_at) WHERE status = 'CLOSED'` | Turnover and duration |
| `dining_visit_outlet_started_idx ON dining_visit(outlet_id, started_at)` | Visits started per hour; acceptance wait |
| `stat_item_day_variant_idx ON stat_item_day(tenant_id, variant_id, business_date)` | The tenant roll-up of items |

The first is built on the largest table in the system. The migration creates it with `CREATE INDEX CONCURRENTLY`, which cannot run inside a transaction: `031` is therefore a migration without `BEGIN`/`COMMIT`, with `IF NOT EXISTS` on every statement so it can be re-run. *To confirm at implementation: that `db/migrate.py` can run a file outside a transaction; if not, it gains a `-- no-transaction` marker.*

## 9. Frontend

- A **Reports** entry in the staff navigation for owners and managers (phase 3's role-to-view table gains one row). `frontend/src/staff/reports/` holds one component per report, a shared date-range picker with presets (Today, Yesterday, Last 7 days, This week, This month, Last month, This financial year, Custom) and a day/week/month switch.
- An owner with tenant-wide access gets an outlet selector with "All outlets" first.
- Every chart has a **Table** toggle showing the same numbers, which is also what a screen reader is given. Colour is never the only carrier: series have labels at the line ends and the rush-hour grid prints the number in each cell.
- Phone first, as the rest of the staff app: tiles stack, tables scroll horizontally with a frozen first column, charts are at least 240 px tall.

### Chart library

**Chart.js 4**, imported piecewise (the bar and line controllers, the two scales, tooltip and legend only), wrapped in one local component of about 40 lines, and loaded only with the reports chunk through `React.lazy`.

| Considered | Verdict |
|---|---|
| Chart.js, tree-shaken, no React wrapper | Chosen. Bars and lines are all this phase draws; canvas rendering stays smooth on low-end Android phones with 366 points; one dependency with none of its own |
| Recharts | Rejected: pulls in a set of D3 packages and renders SVG nodes per point, the largest bundle of the three for charts this simple |
| uPlot | Smaller than Chart.js and very fast, but built for time series; grouped and stacked bars for payment methods need plugins written by hand |
| Hand-written SVG | No dependency at all, and viable for bars. Rejected because axes, tick rounding in lakh and crore, tooltips and touch handling would be written and maintained here |
| Apache ECharts, Plotly | Rejected on size |

The rush-hour heat grid is not a chart: it is a CSS grid of 7 × 24 cells whose background is one of five steps of a single colour, with the number inside. No library draws it.

Bundle rule: the guest app and every non-report staff screen must not grow at all (the reports are a separate chunk; a build test asserts the main chunks do not import `chart.js`), and the reports chunk must stay under **90 kB gzipped**, asserted in CI from the Vite build output. *The tree-shaken size of Chart.js is to confirm by that measurement; if it does not fit, the fallback is the hand-written SVG bar and line components.*

## Migration and rollout

| Migration | Content |
|---|---|
| `030_analytics_rollups` | The five `stat_*` tables with policies and privileges (`SELECT` only for `dinebridge_app`; writes for `dinebridge_jobs`); the four row functions; `due_stat_days`; the dirty-marking trigger on `bill`; `resolve_entity` with the `tenant` kind; `stat_item_day_variant_idx` |
| `031_analytics_indexes` | The four indexes on existing tables, built concurrently, outside a transaction |

Nothing existing is changed except by adding indexes and one trigger.

Rollout:

1. Apply `030` and deploy the code. Reports are behind `REPORTS_ENABLED` (default off): no navigation entry, routes answer 404.
2. Apply `031` outside service hours (the build reads the whole events table).
3. Run `backfill_stats` for every outlet. Run `check_report_integrity` (below) and confirm it is clean.
4. Set `REPORTS_ENABLED=1`. Owners and managers see Reports.
5. The owner of the pilot outlet compares one closed day's Sales and Tax reports with the day's bills printed from phase 4's bills list. This is the acceptance step.

`manage.py check_report_integrity` (owner role), run by `ops` at every deploy and in CI after the suite: for every outlet, identities R1–R9 over all time and month by month, and R10 for a sample of 30 closed days per outlet (all of them with `--full`). Any failure logs at critical level and exits non-zero. Phase 2's daily `backup` run calls the SQL part after phase 4's billing report.

## Tests

| Suite | Checks |
|---|---|
| Known answers | The fixture below: every measure of section 2 for each outlet and for the tenant, to the paisa |
| Identities: properties | With hypothesis, generated histories (bills in both pricing modes and all three registration types, discounts, complimentary units, service charge, voids before and after the day closes, credit notes on later days, split tenders, reversals, refunds, tips, unapplied captures): R1–R9 hold for every outlet, every single day where the identity is daily, and every range |
| Roll-up | R10 for every day of the generated histories; running the roll-up twice changes nothing; two concurrent runs of one day leave one correct set of rows; a void of a `FINAL` day's bill marks it dirty and the next run corrects it; a manager's undo and a late tip inside the settling window are picked up; `backfill_stats` equals the job's output; bumping `calc_version` makes every day due |
| Business day | With `day_start = 04:00` an order at 01:30 belongs to the previous date; a 02:00 bill likewise; a time-zone other than `Asia/Kolkata`; changing `day_start` leaves stored days untouched and flags them; week and month boundaries; the financial-year preset |
| Durations | Hand-built event sequences with known answers for each measure, including partial quantities, a reverted event (left out with its reversal), a held order (kitchen wait starts at acceptance), and a four-hour outlier |
| Treatment | A void bill appears in no sales measure and in the cancelled list; a credit note lowers its own day; a complimentary unit is in gross and removed; a tip changes no sales, tax or collection figure; a cancelled unit is in no bill figure; an `UNAPPLIED` capture is not collected; an external-mode closure is in no DineBridge total |
| Roles and isolation | Each row of the role table; a manager of outlet A gets 403 or 404 on outlet B's reports; an outlet-only owner cannot reach the tenant roll-up; a tenant roll-up contains only that tenant's outlets; another tenant's IDs change nothing; the `stat_*` tables have policies and the app role cannot write them; the existing isolation suites pick up the new tables and routes; the cache cannot serve tenant A's entry to tenant B (same parameters, different tenant) |
| Privacy | The identifier scan of section 7; no report response contains a UUID of a `browser_access`; staff rows appear only in the two places stated |
| CSV | Byte-order mark, quoting, CRLF; the injection cases; a Devanagari item name and ₹ round-trip; negative amounts stay numeric; the totals row equals the JSON report |
| Limits and errors | `REPORT`, `REPORT_EXPORT`, `REPORT_TENANT`; range validation; a forced slow query answers `REPORT_TIMEOUT` |
| Performance (CI, marked slow) | The seeded-year fixture against the budget table; `EXPLAIN` of the sales, payments and tax queries shows index-only or index scans on the named indexes and no sequential scan of `bill`, `payment` or `line_progress_event` |
| Frontend build | The size and import assertions of section 9 |
| Playwright | A manager opens Reports on a phone viewport and sees today's tiles; issues and pays a bill in a second context and the sales tile changes within 30 seconds; switches to Items, toggles Table, exports CSV and the file's total matches the screen; a waiter account has no Reports entry and the route is refused; an owner switches to "All outlets"; the empty state on an outlet with no bills |

### The known-answer fixture

`tests/analytics_fixture.py` builds one tenant with four outlets on one business date, each issuing bills that are the worked examples of phase 4, section 2, so the expected figures are already published there:

| Outlet | Setup | Bills | Gross | Compl. | Line disc. | Bill disc. | Net | Service ch. | Taxable | Tax | Round-off | Billed |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| X | Regular, 5%, exclusive | A, C | 2,704.00 | 149.00 | 27.75 | 141.63 | 2,385.62 | 0.00 | 2,385.62 | 119.30 | 0.08 | 2,505.00 |
| Y | Regular, 5%, inclusive | B, E | 1,857.00 | 0.00 | 0.00 | 100.00 | 1,757.00 | 0.00 | 1,673.34 | 83.66 | 0.00 | 1,757.00 |
| Z | Regular, 18%, exclusive | D | 1,985.00 | 0.00 | 0.00 | 0.00 | 1,985.00 | 198.50 | 2,183.50 | 393.04 | 0.46 | 2,577.00 |
| W | Composition | F | 505.25 | 0.00 | 0.00 | 0.00 | 505.25 | 0.00 | 505.25 | 0.00 | −0.25 | 505.00 |
| **Tenant** | | 6 | 7,051.25 | 149.00 | 27.75 | 241.63 | 6,632.87 | 198.50 | 6,747.71 | 596.00 | 0.29 | 7,344.00 |

Checks on the tenant row: R1 `7,051.25 − 149.00 − 27.75 − 241.63 = 6,632.87`; R2 `6,632.87 + 198.50 − 83.66 = 6,747.71` (tax in prices is outlet Y's 83.66); R3 `6,747.71 + 596.00 + 0.29 = 7,344.00`.

The fixture then adds, with their expected effects stated in the test: bill D paid ₹1,500.00 by UPI and ₹1,077.00 in cash (phase 4's example) with a ₹120.00 tip, its five units served three and two by two people, so split 72.00 and 48.00; bill A left `ISSUED` (outstanding 1,167.00); a seventh bill at X voided the next day; a full credit note for bill B on the next day; three orders with fixed event times giving a preparation time of exactly 12, 12 and 21 minutes; and a second tenant with one bill, which must appear nowhere.

A second fixture, `seed_analytics_year` (a management command, development and CI only), generates the year of section 8 from a fixed random seed for the performance tests.

## Done when

- A manager opens Reports on their phone and sees today's orders, sales, average bill and busiest hour within the budget; the figures change within 30 seconds of a bill being paid at the till.
- Sales by day, week and month, orders by item and rush hours — the brief's list — are each one tap away, for any range up to 400 days.
- For the pilot outlet's first closed day, the Sales report's billed total equals the sum of the day's printed bills, and the Tax report's CGST and SGST equal the sums on those bills, checked by the owner.
- `check_report_integrity` exits zero in CI and after the backfill of the pilot outlet.
- The known-answer fixture's table is reproduced to the paisa by the API, and the tenant roll-up row equals the sum of the four outlets.
- A bill voided the day after it was issued disappears from that day's item and hour figures at the next roll-up run, with no manual step.
- An exported CSV with an item named `=HYPERLINK("http://x","y")` opens in a spreadsheet as that text.
- A waiter, a cashier and a kitchen account get 403 from every report route; a manager of one outlet gets no data of another; an owner sees all outlets and the roll-up.
- No report response and no SQL in the report module mentions a guest access, a contact or a buyer.
- The main guest and staff bundles are byte-for-byte free of the chart library, and the reports chunk is under 90 kB gzipped.

## 10. Compliance notes and sources

Checked on **2026-11-29**. This section is not legal or tax advice.

### Relied on

| Point | What the design relies on | Source |
|---|---|---|
| Sales and tax figures | Every definition in section 2 is built on phase 4's stored bill columns and its checks C1–C11; the legal basis of those figures (rates, rounding under CGST s.170, bill of supply, invoice numbering) is in phase 4, section 12, and is not re-derived here | `2026-11-30-phase4-billing-design.md`, sections 2, 4, 9, 12 |
| Credit notes reduce sales in the period they are issued | Phase 4's rule, restated | Phase 4, section 5; item 14 of its chartered-accountant list is still open |
| Tips are outside sales and tax | Phase 4's position; item 5 of its chartered-accountant list is still open | Phase 4, section 3 |
| Record retention | Books are kept 72 months after the annual return's due date; nothing in this phase deletes facts, and roll-ups can always be rebuilt from them | Phase 4, section 12 (from secondary sources) |
| CSV formula injection | Cells beginning with `=`, `+`, `-`, `@`, tab or carriage return are interpreted as formulas by spreadsheet programs; the documented mitigation is to prefix such a cell so it is read as text, and to quote fields | OWASP, "CSV Injection" (owasp.org/www-community/attacks/CSV_Injection), from prior knowledge; **not re-fetched on the date above** |
| Employee and guest data | The DPDP Act's substantive duties (notice, consent, safeguards) are reported to commence on 14 May 2027 | Phase 5, section 13 |

### To confirm

| # | Open fact | Default in this design |
|---|---|---|
| 1 | With the chartered accountant: that "sales" for the owner's purposes is taxable value net of credit notes, with credit notes in the period issued, and that the Tax report's layout (by rate and SAC, document counts with cancelled numbers) gives what the return preparation needs | As designed; the report is headed "not a return" |
| 2 | With the chartered accountant: how a composition outlet's turnover should be presented (value of bills of supply) | `billed_paise` less credit notes |
| 3 | With counsel: whether showing per-person activity and tips to managers needs a notice to staff | Shown to owners and managers only; the team screen gains one line telling staff that activity and tips are visible to their managers |
| 4 | Chart.js tree-shaken size | Measured in CI against the 90 kB budget; SVG fallback otherwise |
| 5 | `CREATE INDEX CONCURRENTLY` through `db/migrate.py` | A no-transaction migration file |

## Dependencies on earlier designs

| Design | Needed | Conflict |
|---|---|---|
| Phase 4 | Section 11's columns and indexes exactly as written; `bill.business_date` fixed at insert; `bill_adjustment.kind` and `granted_by_id`; `bill.voided_by_id`; `bill_line.order_line_id` | None. One trigger is added to `bill` (dirty marking), which fires only on a status change to `VOID` and writes one row in a table of this phase |
| Phase 4 | A way from `order_line` to the brand's `variant_id` and `item_id` (`offering_id → outlet_offering.variant_id → item_variant.item_id`) | None; it is the path phase 4 uses for tax categories |
| Phase 5 | The `jobs` service, role `dinebridge_jobs` and the `due_*` pattern; `gateway_refund.settled_method` | None. If phase 6 were built before phase 5, the roll-up loop would need its own service; the order of phases avoids that |
| Phase 3 | `line_progress_event.reverses_id`; `service_request.acknowledged_at`; `dining_visit.confirmed_at` and the `PENDING` and `VOID` states | None |

## Open questions for the product owner

Work proceeds on the recommended default for each.

| # | Question | Recommended default |
|---|---|---|
| 1 | Is the headline "Sales" figure before tax or what guests paid | Before tax, after discounts, less refunds (`net_sales_paise`); "Billed" and "Collected" are shown beside it |
| 2 | Should managers see what each member of staff did, including tips | Yes, for their own outlet; owners see every outlet |
| 3 | Should waiters and kitchen staff see their own figures beyond tips | Not in this phase |
| 4 | Which day does a week start on | Monday |
| 5 | How far back can a report go in one request | 400 days; longer periods by exporting year by year |
| 6 | Is an emailed daily summary to the owner wanted | Not in this phase; it becomes simple once phase 5's email channel exists, and is the first candidate for a follow-up |
| 7 | Should the owner compare outlets against each other on one chart | The roll-up lists outlets side by side in a table; no ranking chart |
| 8 | Should item reports use billed quantities or served quantities | Billed, with served shown beside it so differences are visible |
| 9 | Are the amber and red thresholds for calls (60 and 120 seconds) the right service targets to report against | Yes, the same values phase 3 uses on the floor |
| 10 | Should outlets still on external billing see estimated sales from their orders | No: only what their cashier typed, labelled; orders and kitchen reports work regardless |
