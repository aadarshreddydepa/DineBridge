# Phase 4 design: billing

Date: 2026-11-30. Status: awaiting review; revised on 2026-12-02 while the implementation plan was written (the last section lists the revisions). Legal sources checked 2026-11-29 (section 12).

## Context

DineBridge replaces the restaurant's POS: it issues the GST bill itself (decided 2026-11-29). Today the code assumes an external POS. `api/staff.py::complete_billing` stores a cashier's attestation in `closure_record` (an external bill reference, a total and a payment label) and closes the visit. Nothing in the system knows a tax rate, a GSTIN or an invoice number, and the guest app says "Taxes and any service charges are handled by the restaurant at billing."

This phase makes DineBridge the system of record for the bill: who the seller is, what was charged, what tax applied, what number the document carries, and how it was paid. It is the most data-critical phase. A wrong figure here is a wrong tax return for the restaurant.

Phases 2 and 3 (`2026-11-30-phase2-realtime-ops-design.md`, `2026-11-30-phase3-service-flow-design.md`) were specified when this was written and have been built since. This design depends on them at these points:

| From | Used here | Change this phase asks of it |
|---|---|---|
| Phase 2 storage (`api/storage.py`: `save`, `url`, `delete`, `exists`) | Reading the logo for the PDF | Adds `read(key) -> bytes` to both classes. The S3 credentials already include `GetObject` |
| Phase 2 event delivery | Staff and guest screens refresh on bill events | The guest stream forwards only known types: `bill.issued`, `bill.voided`, `bill.paid` and `visit.adjustments_changed` are added to its list (type and ID only, as for every guest frame) |
| Phase 2 `backup` service (daily loop, owner role) | Runs the daily SQL integrity report (section 9) | One `psql` step after the dump |
| Phase 3 visit states (`PENDING`, `OPEN`, `CHECKOUT`, `CLOSED`, `VOID`) | A bill is issued only for a visit in `CHECKOUT`; a `PENDING` or `VOID` visit never has one | None |
| Phase 3 "current visit" of a guest (the visit of the access's table with its `expected_visit_number`) | Guest bill routes | The bill routes also accept a `CLOSED` visit and a revoked access (section 7) |
| Phase 3 undo (`SERVED → READY` within a time limit) | Would change a line after its bill was issued | Undo is refused while the visit has an `ISSUED` bill (section 4) |
| Phase 3 service requests (`OPEN`, `ACKNOWLEDGED`, `RESOLVED`) | Issue and settle resolve what is unresolved | None |
| Phase 3 `resolve_entity` (adds `delivery`) | This phase replaces the function again | The new body restates every earlier kind |

Phase 3 deferred merging two tables into one visit "to the bill model". It stays deferred: a bill is computed from one visit's order lines, so a merge is a re-parenting of orders before any bill is issued, which is service-flow work that nothing here blocks.

Migrations are numbered 021–024: phase 2 took 013–014 and phase 3 took 015–020 (confirmed against `db/migrations/` on 2026-12-02).

## Goals

1. An outlet states its legal identity once; every bill carries a frozen copy of it.
2. Bill totals are computed by one integer algorithm, identical for preview and issue, and reproducible from stored rows forever.
3. Invoice numbers are consecutive per outlet and financial year, never skipped and never reused, under any concurrency.
4. An issued bill cannot be edited by the API, by mistake or on purpose. Corrections are new rows: void and reissue before payment, credit note after.
5. A cashier records cash, card-machine and UPI payments, including split tenders, and the visit closes exactly when the bill is paid.
6. Staff and guests can read and download the bill as a PDF that prints ₹ and Indian scripts correctly.
7. Phase 5 can add online payments, online tips and sending the bill without changing any table from this phase except by adding values.

## Out of scope

- Online payments, gateway refunds, sending bills by email or WhatsApp (phase 5). Phase 4 defines the seams (section 6).
- Split bills per guest. One bill per visit; section 4 says what a later split changes.
- Alcohol. It is outside GST and taxed under state VAT/excise, usually on a separate bill. Outlets that serve alcohol cannot bill it through DineBridge yet (section 2).
- Partial credit notes (refund of one dish after payment). Phase 4 has full credit notes only.
- E-invoicing (IRN/QR from the Invoice Registration Portal), GSTR-1/GSTR-3B export files, dynamic B2C QR codes, TCS, e-way bills. Section 13 says when each matters.
- Inventory, recipe costing, multi-currency, loyalty, coupons, happy-hour price rules.
- Raw ESC/POS printing, cash-drawer control, kitchen tickets. The 80 mm bill is a PDF printed through the browser.
- Tip payout to staff. Tips are recorded and attributed; paying them out is a report in phase 6.
- Takeaway and delivery (packaging charges, aggregator rules). Dine-in only.

## 1. Legal identity per outlet

### Where it lives

Everything legal lives on the outlet, in a new table `outlet_legal_profile`, with **no inheritance at read time**.

| Field | Why outlet-level |
|---|---|
| GSTIN | One registration per state per legal entity; two outlets in one state share it, outlets in different states never do |
| FSSAI licence or registration number | Issued per premises |
| Address | Per premises; printed on the bill and it fixes the state |
| Legal entity name, PAN | Usually the same across a tenant, but franchise outlets under one brand are different legal entities |
| Logo, display name | Already resolved outlet → brand by `outlet_brand_override`; the bill uses the same chain, with an optional bill-only logo |

Inheritance was rejected because a change at brand level would silently alter the bills of another legal entity. The settings screen offers "Copy from another outlet" to pre-fill the form; the copy is saved as that outlet's own row. `tenant.legal_name` pre-fills the legal name for the first outlet.

`outlet.address` (free text) stays for existing screens. The guest app shows the structured address once a profile exists.

### `gst_state` (reference, global)

`code char(2) PRIMARY KEY`, `name text NOT NULL`, `uses_utgst boolean NOT NULL`.

Seeded in the migration from the GST portal's state-code list. `uses_utgst` is true for the union territories without a legislature: `04` Chandigarh, `26` Dadra and Nagar Haveli and Daman and Diu, `31` Lakshadweep, `35` Andaman and Nicobar Islands, `38` Ladakh. Delhi (`07`), Puducherry (`34`) and Jammu and Kashmir (`01`) have legislatures and use SGST. *The code list and the UTGST flags are to confirm with a chartered accountant against the portal list before the seed is merged.*

The table has no `tenant_id`. It gets row-level security with a `SELECT`-only policy `USING (true)`; the app role has `SELECT` only.

### `outlet_legal_profile`

| Column | Type and constraints |
|---|---|
| `outlet_id` | `uuid PRIMARY KEY` |
| `tenant_id` | `uuid NOT NULL`; `FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id)` |
| `registration_type` | `text NOT NULL CHECK IN ('REGULAR','COMPOSITION','UNREGISTERED')` |
| `legal_name` | `text NOT NULL`, non-blank, ≤ 200 |
| `trade_name` | `text NOT NULL`, non-blank, ≤ 200 |
| `gstin` | `text`; `CHECK ((gstin IS NULL) = (registration_type = 'UNREGISTERED'))`; `CHECK (gstin IS NULL OR gstin_valid(gstin))`; `CHECK (gstin IS NULL OR left(gstin, 2) = state_code)` |
| `pan` | `text CHECK (pan ~ '^[A-Z]{5}[0-9]{4}[A-Z]$')`; `CHECK (gstin IS NULL OR pan IS NULL OR substr(gstin, 3, 10) = pan)` |
| `fssai_number` | `text NOT NULL CHECK (fssai_number ~ '^[0-9]{14}$')` |
| `address_line1` | `text NOT NULL`, non-blank, ≤ 200 |
| `address_line2` | `text NOT NULL DEFAULT ''` |
| `city` | `text NOT NULL`, non-blank |
| `state_code` | `char(2) NOT NULL REFERENCES gst_state(code)` |
| `pincode` | `text NOT NULL CHECK (pincode ~ '^[1-9][0-9]{5}$')` |
| `phone`, `email` | `text NOT NULL DEFAULT ''` |
| `certificates` | `jsonb NOT NULL DEFAULT '[]'`, array of `{label, number, valid_until?}`; at most 6; validated by the serializer (label ≤ 40, number ≤ 60) |
| `bill_header`, `bill_footer` | `text NOT NULL DEFAULT ''`, ≤ 300 each |
| `bill_logo_asset_id` | `uuid`; `FOREIGN KEY (tenant_id, bill_logo_asset_id) REFERENCES media_asset(tenant_id, id)`. NULL means the effective brand logo |
| `serves_alcohol` | `boolean NOT NULL DEFAULT false`: the owner's answer to the alcohol question (section 2) |
| `version` | `bigint NOT NULL DEFAULT 1` (optimistic concurrency, as on `outlet_offering`) |
| `created_at`, `updated_at`, `updated_by_id` | `timestamptz`, `timestamptz`, `uuid REFERENCES staff_user(id)` |

PAN is optional: for a registered seller it is characters 3–12 of the GSTIN. It is stored only so an unregistered seller can print it.

### GSTIN validation

Format for the seller: `^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$` (state code, PAN, entity number, `Z`, check character). The check character is "Luhn mod 36" over the first 14 characters. The algorithm is not in the Act or Rules; it is the one every public validator uses and is verified here against the widely published sample `27AAPFU0939F1ZV`.

```sql
CREATE FUNCTION gstin_check_char(p text) RETURNS text LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE alphabet constant text := '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ';
        total integer := 0; product integer;
BEGIN
  FOR i IN 1..14 LOOP
    product := (strpos(alphabet, substr(p, i, 1)) - 1) * (CASE WHEN i % 2 = 0 THEN 2 ELSE 1 END);
    total := total + product / 36 + product % 36;
  END LOOP;
  RETURN substr(alphabet, ((36 - total % 36) % 36) + 1, 1);
END $$;

CREATE FUNCTION gstin_valid(p text) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
  SELECT p ~ '^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$' AND right(p, 1) = gstin_check_char(p) $$;
```

`api/billing/gstin.py` implements the same check for form errors. A buyer's GSTIN (section 4) is checked with the looser pattern `^[0-9]{2}[0-9A-Z]{13}$` plus the check character, because UIN and other special registrations do not follow the seller pattern. The check proves the number is well formed, not that the registration is active; the settings screen says so.

### How the bill differs by registration type

| | `REGULAR` | `COMPOSITION` | `UNREGISTERED` |
|---|---|---|---|
| Document title | Tax Invoice | Bill of Supply | Bill |
| `bill.document_type` | `TAX_INVOICE` | `BILL_OF_SUPPLY` | `BILL` |
| First line of the document | — | "composition taxable person, not eligible to collect tax on supplies" (exact words, at the top) | — |
| GSTIN printed | Yes | Yes | No (PAN if given) |
| Tax lines | CGST + SGST, or CGST + UTGST | None | None |
| Effective tax rate in the computation | Category rate | 0 | 0 |
| `prices_include_tax` | Applies | Ignored: the listed price is the price | Ignored |
| Numbering | Same series rules (section 5) | Same | Same |

A composition dealer pays tax on turnover out of its own pocket and must not show or collect it; an unregistered restaurant must not collect it either. Both are enforced by a `CHECK` on `bill` (tax columns are zero unless the seller is `REGULAR`). The composition signboard requirement is the restaurant's concern, not the software's. *To confirm with a chartered accountant: that a restaurant on composition may not serve alcohol (administrative practice says so; the statute is argued both ways).*

### Who may edit

Only `OWNER`. Managers and cashiers read it. A save writes an `audit_event` (`legal_profile.updated`) with the full before and after rows, bumps `version`, and appends `outlet.legal_profile_updated`.

Changes never touch issued bills. At issue, the seller's identity is copied onto the `bill` row (typed columns for what queries need, `seller_snapshot jsonb` for the rest; section 4). Changing the GSTIN starts a new number series for bills issued afterwards (section 5).

## 2. Tax configuration

### Rules relied on

Verified on 2026-11-29; sources and caveats are in section 12.

| Rule | Design consequence |
|---|---|
| Restaurant service is taxed at 5% without input tax credit, except at "specified premises" where it is 18% with credit. A premises is specified when the hotel there supplied a room above ₹7,500 a day in the previous financial year, or the hotel filed an opt-in declaration. A standalone restaurant cannot opt in | The rate is a property of the outlet, chosen from seeded categories, not of the dish |
| The place of supply of restaurant service is where it is performed (IGST Act s.12(4)) | Dine-in at the outlet is always intra-state: CGST + SGST, or CGST + UTGST. IGST is never charged in this phase and no column exists for it |
| SAC 9963; six-digit 996331 for "services provided by restaurants, cafes and similar eating facilities" | Default `hsn_sac` is `996331`. Six digits satisfies the requirement at every turnover |
| Alcohol for human consumption is outside GST | Out of scope; see below |

### `tax_category`

Tenant-level, so menu items (brand-level) can reference it.

| Column | Type and constraints |
|---|---|
| `id` | `uuid PRIMARY KEY` |
| `tenant_id` | `uuid NOT NULL REFERENCES tenant(id)`; `UNIQUE (tenant_id, id)` |
| `code` | `text NOT NULL CHECK (code ~ '^[A-Z0-9_]{2,20}$')`; `UNIQUE (tenant_id, code)` |
| `name` | `text NOT NULL`, non-blank |
| `rate_bp` | `integer NOT NULL CHECK (rate_bp BETWEEN 0 AND 4000 AND rate_bp % 2 = 0)`: the total GST rate in basis points (500 = 5%). Even, so each half is a whole number of basis points |
| `hsn_sac` | `text NOT NULL CHECK (hsn_sac ~ '^[0-9]{4,8}$')` |
| `active` | `boolean NOT NULL DEFAULT true` |
| `created_at`, `updated_at` | `timestamptz` |

`rate_bp`, `hsn_sac` and `code` never change after insert. The app role may update only `name`, `active` and `updated_at` (column-level grant; section 9). A rate change in law is handled by creating a new category and switching the outlet default, which keeps every `bill_line.tax_category_id` meaningful forever.

A trigger on `tenant` insert seeds two rows (a `SECURITY DEFINER` function, so the rows are written whoever creates the tenant), and the migration seeds them for existing tenants:

| `code` | `name` | `rate_bp` | `hsn_sac` |
|---|---|---|---|
| `GST5` | Restaurant service 5% | 500 | 996331 |
| `GST18` | Restaurant service 18% (specified premises) | 1800 | 996331 |

### Resolution

`menu_item` gains `tax_category_id uuid` with `FOREIGN KEY (tenant_id, tax_category_id) REFERENCES tax_category(tenant_id, id)`. NULL means "outlet default", and almost every item stays NULL.

The category of an order line at billing time is `coalesce(menu_item.tax_category_id, outlet_billing_settings.default_tax_category_id)`, reached through `order_line.offering_id → outlet_offering.variant_id → item_variant.item_id`. Modifiers take the category of their item. The category is resolved **when the bill is computed**, not when the order is placed: the bill is the tax document and the rate in force at issue applies. It is then frozen on `bill_line`.

A brand with one standalone outlet and one outlet in a specified premises must leave food items on "outlet default"; an explicit category on an item applies at every outlet of the brand. The item editor says this next to the field.

### `outlet_billing_settings`

One row per outlet, created by a trigger on `outlet` insert (as `outlet_event_mutex` is; `SECURITY DEFINER`) and by the migration for existing outlets.

| Column | Type, default, constraints |
|---|---|
| `outlet_id` | `uuid PRIMARY KEY`; with `tenant_id`, FK to `outlet(tenant_id, id)` |
| `billing_mode` | `text NOT NULL DEFAULT 'EXTERNAL' CHECK IN ('EXTERNAL','DINEBRIDGE')` |
| `prices_include_tax` | `boolean NOT NULL DEFAULT false` |
| `default_tax_category_id` | `uuid`; FK `(tenant_id, default_tax_category_id) → tax_category(tenant_id, id)`; `CHECK (billing_mode = 'EXTERNAL' OR default_tax_category_id IS NOT NULL)` |
| `round_to_rupee` | `boolean NOT NULL DEFAULT true` |
| `service_charge_enabled` | `boolean NOT NULL DEFAULT false` |
| `service_charge_bp` | `integer NOT NULL DEFAULT 0 CHECK (service_charge_bp BETWEEN 0 AND 2000)`; `CHECK (NOT service_charge_enabled OR service_charge_bp > 0)` |
| `tip_enabled` | `boolean NOT NULL DEFAULT true` |
| `cashier_discount_limit_bp` | `integer NOT NULL DEFAULT 0 CHECK (BETWEEN 0 AND 10000)` |
| `invoice_prefix` | `text NOT NULL DEFAULT 'INV' CHECK (invoice_prefix ~ '^[A-Z0-9]{1,4}$')` |
| `credit_note_prefix` | `text NOT NULL DEFAULT 'CRN'`, same pattern; `CHECK (credit_note_prefix <> invoice_prefix)` |
| `einvoice_applicable` | `boolean NOT NULL DEFAULT false` (section 4, buyer details) |
| `default_bill_template` | `text NOT NULL DEFAULT 'THERMAL_80' CHECK IN ('A4','THERMAL_80')` |
| `share_link_days` | `integer NOT NULL DEFAULT 30 CHECK (BETWEEN 1 AND 90)` |
| `day_start` | `time NOT NULL DEFAULT '00:00'` (business-date cutover; section 11) |
| `version`, `updated_at`, `updated_by_id` | as on the profile |

A trigger refuses `billing_mode = 'DINEBRIDGE'` unless an `outlet_legal_profile` row exists for the outlet. Only `OWNER` edits; every staff role reads.

**Prices are tax-exclusive by default.** Menus in Indian restaurants are conventionally priced before GST, existing outlets entered their prices that way, and the guest app already tells guests that taxes are added at billing. An owner who prints tax-inclusive menus turns `prices_include_tax` on. The setting is copied onto each bill. The guest menu shows "Prices include GST" or "GST extra" accordingly.

### Alcohol

Phase 4 does not bill alcohol. There is no category for it and the item editor offers none. An outlet that serves alcohol keeps billing drinks on its existing system and must not list them as orderable items in DineBridge; the legal-profile screen asks "Does this outlet serve alcohol?", stores the answer (`serves_alcohol`) and shows that instruction while it is yes.

Room left in the model: tax is stored per rate group in `bill_tax_group` with named component columns. Adding state VAT means a `regime` column on `tax_category`, a VAT column on the group, and a second bill per visit in its own series, which the "one active bill per visit" index (section 4) is written to allow by adding a column to it.

### The algorithm

One pure function, `api/billing/tax.py::compute(lines, adjustments, settings, seller) -> BillFigures`, is used for the staff preview, the guest view and the issue. It takes and returns Python `int` paise only; the module imports neither `float` arithmetic nor `Decimal`. The frontend never computes tax; it displays what the server returns.

**Choice.** Tax is computed **per rate group on the bill**, each half (CGST, SGST/UTGST) computed separately and rounded half-up to the paisa; the bill total is then rounded half-up to the rupee, with the difference shown as a round-off line. Per-line tax rounding was rejected: on a 12-line bill it can drift several paise from the rate-wise figure the restaurant reports in its return. Tax amounts stay in paise and are not themselves rounded to the rupee (section 12, CA item 3).

**Rounding primitive**, for non-negative integers `a`, `b > 0`:

```
rhu(a, b) = (2*a + b) // (2*b)        # a/b rounded half-up, integer arithmetic only
```

**Allocation primitive** (largest remainder), used wherever an amount `D` is spread over weights `w_i` with sum `W > 0`:

```
s_i = (D * w_i) // W
leftover = D - sum(s_i)                         # 0 <= leftover < count
give 1 paisa to the `leftover` entries with the largest (D * w_i) % W; ties go to the lower index
```

It always sums to exactly `D` and never gives an entry more than its proportional share rounded up.

**Steps.** Inputs: order lines of the visit with `q_i = quantity - cancelled_qty > 0` (lines with `q_i = 0` are left off the bill), unit price `u_i = base_unit_paise + modifier_unit_paise`, rate `r_i` (the category's `rate_bp`, or 0 when the seller is not `REGULAR`), and the visit's active adjustments (section 3).

| # | Step | Formula | Rounding |
|---|---|---|---|
| 1 | Line gross | `g_i = u_i * q_i` | exact |
| 2a | Complimentary units `c_i` (clamped to `q_i`) | `comp_i = u_i * c_i` | exact |
| 2b | Line discount on the rest, `rest_i = g_i - comp_i` | percent `p` bp: `d_i = rhu(rest_i * p, 10000)`; fixed `f`: `d_i = min(f, rest_i)` | half-up to the paisa |
| 2c | After line adjustments | `a_i = g_i - comp_i - d_i` | exact |
| 3a | Bill discount on `A = Σ a_i` | percent: `D = rhu(A * p, 10000)`; fixed: `D = min(f, A)` | half-up to the paisa |
| 3b | Share of the bill discount per line | allocate `D` over weights `a_i`, in `line_no` order | largest remainder |
| 3c | Line net | `n_i = a_i - share_i`; `N = Σ n_i` | exact |
| 4a | Service charge, when applied at `sc` bp | `S = rhu(N * sc, 10000)` | half-up to the paisa |
| 4b | Share of the service charge per rate group | allocate `S` over each group's `Σ n_i`, groups ordered by `(rate_bp, hsn_sac)` | largest remainder |
| 5 | Group base, for each distinct `(rate_bp, hsn_sac)` | `B_k = Σ n_i in group + S_k` | exact |
| 6 | Tax per group, with `c = r/2` | exclusive: `T_k = B_k`, `X_k = rhu(T_k * c, 10000)`. Inclusive: `X_k = rhu(B_k * c, 10000 + r)`, `T_k = B_k - 2*X_k` | half-up to the paisa, per half |
| 7 | Bill sums | `taxable = Σ T_k`; `cgst = Σ X_k`; `sgst` or `utgst = Σ X_k` (by the seller's state) | exact |
| 8 | Round-off | `pre = taxable + 2*cgst`. If `round_to_rupee`: `total = ((pre + 50) // 100) * 100`, `round_off = total - pre` (from −49 to +50). Otherwise `total = pre`, `round_off = 0` | half-up to the rupee |

Properties that follow by construction, and that the database checks (section 9):

- CGST always equals SGST (or UTGST), on every group and on the bill.
- Inclusive pricing never changes what the guest pays: `T_k + 2*X_k = B_k` exactly.
- `Σ share_i = D` and `Σ S_k = S` exactly.
- Every amount before step 6 is in "listed price" terms: pre-tax when prices are exclusive, tax-inclusive when they are inclusive. A discount of ₹100 takes ₹100 off what the guest pays in both modes.

`calc_version = 1` is stored on every bill. Any change to these steps is a new version; old bills are re-checked with the version they were made with.

### Worked examples

All amounts in rupees; the stored values are the same numbers × 100.

**A. Exclusive prices, 5%, no adjustments.**

| Line | Qty × price | Gross |
|---|---|---|
| Paneer Tikka | 2 × 289.00 | 578.00 |
| Dal Makhani | 1 × 249.00 | 249.00 |
| Butter Naan | 3 × 55.00 | 165.00 |
| Sweet Lassi | 1 × 119.00 | 119.00 |

Taxable 1,111.00. CGST 2.5% = 27.775 → 27.78. SGST 27.78. Pre-round 1,166.56. Round-off +0.44. **Total 1,167.00.**

**B. Inclusive prices, 5%.**

Chicken Biryani 1 × 350.00, Masala Dosa 2 × 180.00, Filter Coffee 1 × 99.00. Base 809.00.
Half-tax `= rhu(80900 × 250, 10500)` = 1926.19… → 19.26. Taxable = 809.00 − 2 × 19.26 = 770.48. Pre-round 809.00. Round-off 0.00. **Total 809.00** (printed: taxable 770.48, CGST 19.26, SGST 19.26). Check: 770.48 × 2.5% = 19.262 → 19.26.

**C. Exclusive prices, 5%, a complimentary unit, a line discount and a 10% bill discount.**

| # | Line | Gross | Line adjustment | After (`a_i`) | Share of bill discount | Net (`n_i`) |
|---|---|---|---|---|---|---|
| 1 | Butter Chicken 2 × 425.00 | 850.00 | — | 850.00 | 85.00 | 765.00 |
| 2 | Veg Pulao 1 × 185.00 | 185.00 | 15% = 27.75 | 157.25 | 15.73 | 141.52 |
| 3 | Roti 4 × 65.00 | 260.00 | — | 260.00 | 26.00 | 234.00 |
| 4 | Gulab Jamun 2 × 149.00 | 298.00 | 1 complimentary = 149.00 | 149.00 | 14.90 | 134.10 |
| | | 1,593.00 | 176.75 | 1,416.25 | 141.63 | 1,274.62 |

Bill discount 10% of 1,416.25 = 141.625 → 141.63. Floors of the shares are 85.00, 15.72, 26.00, 14.90 (sum 141.62); the one paisa left goes to line 2, which has the largest remainder. Taxable 1,274.62. CGST 31.8655 → 31.87. SGST 31.87. Pre-round 1,338.36. Round-off −0.36. **Total 1,338.00.**

**D. Specified premises (18%), exclusive prices, 10% service charge the guest agreed to.**

Tasting Plate 2 × 650.00, Risotto 1 × 325.00, Mocktail 2 × 180.00. Net 1,985.00. Service charge 198.50. Taxable 2,183.50. CGST 9% = 196.515 → 196.52. SGST 196.52. Pre-round 2,576.54. Round-off +0.46. **Total 2,577.00.**

**E. Inclusive prices, 5%, fixed ₹100 bill discount.**

| # | Line | Gross | Share of discount | Net |
|---|---|---|---|---|
| 1 | Thali 2 × 299.00 | 598.00 | 57.06 | 540.94 |
| 2 | Fresh Lime Soda 3 × 120.00 | 360.00 | 34.35 | 325.65 |
| 3 | Papad 2 × 45.00 | 90.00 | 8.59 | 81.41 |
| | | 1,048.00 | 100.00 | 948.00 |

Floors are 57.06, 34.35, 8.58; the leftover paisa goes to line 3. Half-tax `= rhu(94800 × 250, 10500)` = 2257.14… → 22.57. Taxable 948.00 − 45.14 = 902.86. **Total 948.00.**

**F. Composition dealer.** Meals 1 × 249.50, Tea 3 × 85.25. Value 505.25, no tax lines. Round-off −0.25. **Total 505.00.** The document is a Bill of Supply.

## 3. Charges and adjustments

### Service charge

Legal position (section 12): the Central Consumer Protection Authority's guidelines of 4 July 2022 forbid adding a service charge automatically or by default, collecting it under another name, or making it a condition of service. The Delhi High Court upheld them on 28 March 2025; appeals by the restaurant associations are pending before a Division Bench with no stay, and the CCPA was still penalising restaurants in 2026.

Decision:

- `service_charge_enabled` is **off** by default. Turning it on shows the owner that text and requires a tick to acknowledge it.
- Even when enabled it is **never part of a bill by default**. Staff add it to a visit with "Add service charge — guest agreed", which is an adjustment row naming the staff member. It can be removed the same way.
- The line is labelled "Service charge (voluntary)". The label is not configurable, so it cannot be renamed into a "staff welfare fee".
- When applied it is part of the value of the supply and is taxed at the rate of the food it relates to (step 4b spreads it over rate groups).
- A guest who objects after the bill is issued gets a void and reissue without it (manager).

### Discounts and complimentary items

Adjustments are attached to the **visit** while it is open, in `visit_adjustment`. The preview applies them; issuing a bill copies them, with the computed amounts, into `bill_adjustment`. A void leaves them in place for the reissue.

| Kind | Target | Value | Who may add | Reason |
|---|---|---|---|---|
| `BILL_DISCOUNT` | Whole bill | Percent (1–10000 bp) or fixed paise | `OWNER`, `MANAGER`; `CASHIER` only percent, up to `cashier_discount_limit_bp` (default 0: not at all) | Required, 3–200 characters |
| `LINE_DISCOUNT` | One order line | Percent or fixed | `OWNER`, `MANAGER` | Required |
| `COMPLIMENTARY` | N units of one order line | Units | `OWNER`, `MANAGER` | Required |
| `SERVICE_CHARGE` | Whole bill | The outlet's `service_charge_bp`, copied at the time | `OWNER`, `MANAGER`, `CASHIER` | Not required |

At most one active adjustment of each kind per target (partial unique indexes). Removing is allowed to managers and to the person who added it. Adjustments can be added or removed only while the visit has no `ISSUED` or `PAID` bill. Each add and remove writes an `audit_event` with the actor, kind, value and reason, and appends `visit.adjustments_changed` so open previews refresh. Guests see "Discount" and "Complimentary", never the reason.

A complimentary unit is a 100% discount on that unit: it stays on the bill at zero value, marked "Complimentary". A dish that was served and rejected is handled this way: a `SERVED` unit cannot be cancelled, and phase 3's undo is only for a mis-tap within minutes. *To confirm with a chartered accountant: complimentary items are billed at nil value with no GST.*

`visit_adjustment` columns: `id`, `tenant_id`, `outlet_id`, `visit_id` (FK to `dining_visit(tenant_id, outlet_id, id)`), `kind`, `order_line_id` (FK to `order_line(tenant_id, outlet_id, id)`), `method` (`PERCENT`/`FIXED`), `value_bp`, `value_paise`, `units`, `reason`, `created_by_id`, `created_at`, `removed_at`, `removed_by_id`. `CHECK`s fix the shape per kind (a line kind has `order_line_id`; a discount has exactly one of `value_bp`/`value_paise` matching `method` and a non-blank reason; `COMPLIMENTARY` has `units >= 1`; `(removed_at IS NULL) = (removed_by_id IS NULL)`). The app role may insert, and update only `removed_at` and `removed_by_id`.

### Cancelled units

Cancelled units are excluded by step 1 (`q_i = quantity - cancelled_qty`). A bill can be issued only when every unit of the visit is `SERVED` or `CANCELLED`. `CANCELLED` is terminal; the only way out of `SERVED` is phase 3's undo, which is refused while the visit has an `ISSUED` bill. So after issue no order line of the visit changes again unless the bill is voided first. The integrity check (section 9) verifies that each bill line's quantity still equals its order line's.

### Tips

A tip is the guest's gift to the staff. It is **not** part of the bill total, not taxed, and not revenue. It is stored in its own tables, never in `bill` or `payment`, so no revenue query can pick it up by accident, and it is not printed on the tax document. *To confirm with a chartered accountant: a voluntary tip passed in full to staff is outside the value of supply.*

- `tip`: `id`, `tenant_id`, `outlet_id`, `bill_id`, `amount_paise bigint CHECK (amount_paise <> 0)`, `method` (same list as payments), `payment_id` (the tender it arrived with, or NULL), `reverses_tip_id` (unique; a reversal is a negative row), `recorded_by_id`, `recorded_at`, `business_date`, `idempotency_key` (`UNIQUE (outlet_id, idempotency_key)`, up to 220 characters: a tip moved by a payment correction carries that request's key and a suffix).
- `tip_share`: `tip_id`, `staff_user_id REFERENCES staff_user(id)`, `tenant_id`, `outlet_id`, `amount_paise`, `basis CHECK IN ('SERVED_UNITS','MANUAL')`, primary key `(tip_id, staff_user_id)`. The shares of a tip sum to its amount (constraint trigger). A share of zero paise is not stored.

A tip that arrived with a tender follows that tender: reversing the tender on an open bill reverses the tip (a negative `tip` row with negative shares); on a paid bill, where a reversal comes with its replacement (section 6), the tip is recorded again with the replacement for the same people. Voiding a bill reverses any tip still standing on it.

A tip is recorded with a payment ("₹1,000 for a ₹940 bill, keep the change": payment 940, tip 60) or on its own against an `ISSUED` or `PAID` bill until the end of that business day. Cash handed straight to a waiter is not recorded.

Attribution, decided when the tip is recorded:

1. By default the staff who served the food share it in proportion to units served (`SERVED_UNITS`): the weight of each person is the sum of `line_progress_event.quantity` where `to_state = 'SERVED'` and they are `actor_id`, over the visit's lines, leaving out events that phase 3's undo reversed. The split uses the allocation primitive, people ordered by their first `SERVED` event. There is always at least one such person, because a bill needs at least one served unit. With one waiter per table, which phase 3's sections make the normal case, that waiter gets all of it.
2. The cashier may instead name one person (`MANUAL`), for example when the guest says who it is for.

The table's section waiter (`dining_table.waiter_id` from phase 3) is not used: it says who was responsible for the table at one moment, while the `SERVED` events say who did the work, and phase 3's "Served" on a delivery task writes those events under the person who tapped it.

Example: a ₹150.00 tip on a visit where three people served 7, 3 and 2 units is split 87.50, 37.50 and 25.00.

## 4. The bill as data

### One bill per visit

A visit has at most one bill that is not void. Split bills per guest are out: guests are not identified, and splitting a bill means splitting lines, discounts and rounding, each with its own invoice number. Guests who want to share the cost use split tenders on the one bill (section 6).

Room left: uniqueness is the partial index `bill_active_visit_uq ON bill(visit_id) WHERE status <> 'VOID'`. Split bills later add a `part_no` column to that index and a `bill_part_no` to the lines; nothing else in the model assumes one bill.

### The draft is not stored

While the visit is open there is no bill row. The preview is computed on every request from `order_line`, `line_modifier`, `visit_adjustment`, the settings and the profile. This is what lets every bill table be insert-only: a bill is written once, complete, in one transaction.

### Tables

All have `tenant_id`, `outlet_id`, composite foreign keys, and row-level security in the same migration.

**`bill`**

| Group | Columns |
|---|---|
| Identity | `id`; `visit_id` (FK `dining_visit(tenant_id, outlet_id, id)`); `sequence_in_visit integer` (1 for the first bill of a visit, 2 for a reissue); `replaces_bill_id` (the void bill this one replaces); `table_label text` |
| Document | `document_type CHECK IN ('TAX_INVOICE','BILL_OF_SUPPLY','BILL')`; `series_id`; `serial_no integer`; `invoice_number text CHECK (invoice_number ~ '^[A-Z0-9/-]{1,16}$')`; `fy_start_year smallint`; `issuer_key text`; `issued_at timestamptz`; `issued_by_id`; `business_date date` |
| Seller (frozen) | `seller_registration_type`; `seller_legal_name`; `seller_trade_name`; `seller_gstin`; `seller_fssai_number`; `seller_state_code`; `uses_utgst boolean`; `seller_snapshot jsonb` (address lines, city, state name, pincode, phone, email, PAN, certificates, header, footer, logo storage key, profile version, the outlet's time zone and the cashier's first name: everything else the document prints, so that an old bill prints the same for good and a guest's copy needs no staff data) |
| Buyer (optional) | `buyer_name`, `buyer_gstin`, `buyer_address` |
| Settings (frozen) | `prices_include_tax`, `round_to_rupee`, `calc_version smallint`, `template_version smallint` |
| Money (`bigint` paise, all `>= 0` except round-off) | `gross_paise`, `line_discount_paise`, `bill_discount_paise`, `net_paise`, `service_charge_paise`, `taxable_paise`, `cgst_paise`, `sgst_paise`, `utgst_paise`, `round_off_paise`, `total_paise` |
| Proof | `content_hash bytea` (SHA-256 of the canonical JSON of this row's immutable columns and all its lines, groups and adjustments); `created_txid xid8 NOT NULL DEFAULT pg_current_xact_id()` (the transaction that wrote the bill; section 9) |
| State (the only mutable columns) | `status CHECK IN ('ISSUED','PAID','VOID')`, `paid_at`, `voided_at`, `voided_by_id`, `void_reason` |

Row constraints on `bill`:

```sql
CHECK (net_paise = gross_paise - line_discount_paise - bill_discount_paise),
CHECK (CASE WHEN prices_include_tax
            THEN taxable_paise + cgst_paise + sgst_paise + utgst_paise = net_paise + service_charge_paise
            ELSE taxable_paise = net_paise + service_charge_paise END),
CHECK (total_paise = taxable_paise + cgst_paise + sgst_paise + utgst_paise + round_off_paise),
CHECK (round_off_paise BETWEEN -49 AND 50),
CHECK (CASE WHEN round_to_rupee THEN total_paise % 100 = 0 ELSE round_off_paise = 0 END),
CHECK (cgst_paise = sgst_paise + utgst_paise),
CHECK (CASE WHEN uses_utgst THEN sgst_paise = 0 ELSE utgst_paise = 0 END),
CHECK (seller_registration_type = 'REGULAR' OR (cgst_paise = 0 AND NOT prices_include_tax)),  -- the price of a seller who charges no GST is the price
CHECK ((replaces_bill_id IS NULL) = (sequence_in_visit = 1)),
CHECK ((seller_registration_type, document_type) IN
       (('REGULAR','TAX_INVOICE'), ('COMPOSITION','BILL_OF_SUPPLY'), ('UNREGISTERED','BILL'))),
CHECK ((seller_gstin IS NULL) = (seller_registration_type = 'UNREGISTERED')),
CHECK (issuer_key = coalesce(seller_gstin, outlet_id::text)),
CHECK (buyer_gstin IS NULL OR right(buyer_gstin, 1) = gstin_check_char(buyer_gstin)),
CHECK ((status = 'ISSUED' AND paid_at IS NULL AND voided_at IS NULL) OR
       (status = 'PAID'   AND paid_at IS NOT NULL AND voided_at IS NULL) OR
       (status = 'VOID'   AND paid_at IS NULL AND voided_at IS NOT NULL
                          AND voided_by_id IS NOT NULL AND length(btrim(void_reason)) > 0)),
UNIQUE (tenant_id, outlet_id, id),
UNIQUE (series_id, serial_no),
UNIQUE (tenant_id, issuer_key, fy_start_year, invoice_number),
UNIQUE (visit_id, sequence_in_visit)
-- plus: CREATE UNIQUE INDEX bill_active_visit_uq ON bill(visit_id) WHERE status <> 'VOID';
```

**`bill_line`** — one per order line with billable units.

`id`, `bill_id`, `line_no`, `order_line_id` (FK `order_line(tenant_id, outlet_id, id)`), `item_name`, `variant_name`, `modifiers_text` (for example "Extra cheese, No onion"), `tax_category_id`, `hsn_sac`, `tax_rate_bp` (the effective rate: 0 for a seller that is not `REGULAR`), `unit_price_paise`, `quantity`, `complimentary_qty`, `gross_paise`, `line_discount_paise`, `bill_discount_share_paise`, `net_paise`.

`CHECK (gross_paise = unit_price_paise * quantity)`, `CHECK (net_paise = gross_paise - line_discount_paise - bill_discount_share_paise AND net_paise >= 0)`, `CHECK (quantity >= 1 AND complimentary_qty BETWEEN 0 AND quantity)`, `UNIQUE (bill_id, line_no)`, `UNIQUE (bill_id, order_line_id)`.

Line amounts are in listed-price terms. Taxable value and tax are authoritative per rate group, not per line; the PDF prints them in the tax summary.

**`bill_tax_group`** — one per distinct `(rate_bp, hsn_sac)` on the bill; always at least one row, with rate 0 for a seller that is not `REGULAR`.

`bill_id`, `rate_bp`, `hsn_sac`, `base_paise`, `service_charge_share_paise`, `taxable_paise`, `cgst_paise`, `sgst_paise`, `utgst_paise`. Primary key `(bill_id, rate_bp, hsn_sac)`. `CHECK (cgst_paise = sgst_paise + utgst_paise)`, `CHECK (sgst_paise = 0 OR utgst_paise = 0)`.

**`bill_adjustment`** — what was applied, with computed amounts.

`id`, `bill_id`, `kind` (as `visit_adjustment`), `bill_line_id` (NULL for bill-level kinds), `method`, `value_bp`, `value_paise`, `units`, `amount_paise CHECK (>= 0)`, `reason`, `granted_by_id`, `granted_at`, `visit_adjustment_id`.

**`credit_note`**, **`payment`**, **`invoice_series`**, **`tip`**, **`tip_share`**, **`bill_share_link`**: sections 5, 6, 3 and 7.

### Lifecycle

```
            (visit OPEN or CHECKOUT)                    (visit CHECKOUT)                      (visit CLOSED)
 preview, not stored ──issue──▶ ISSUED ──payments reach the total──▶ PAID ──full credit note──▶ PAID + credit note
                                  │
                                  └──void (net paid = 0, reason)──▶ VOID ──issue again──▶ a new ISSUED bill
```

| Transition | Preconditions | In the same transaction |
|---|---|---|
| Issue | Outlet in `DINEBRIDGE` mode; visit `CHECKOUT` (also a trigger on `bill` insert); no unit `QUEUED`, `PREPARING` or `READY`; at least one billable unit; no bill that is not void; the request's `expected_total_paise` equals the computed total (else 409 `BILL_CHANGED` with the new preview); if the taxable value is ₹50,000 or more, buyer name and address are present (422 `BUYER_DETAILS_REQUIRED`) | Lock table and visit (`_locked_visit`); compute; allocate the number (section 5); insert `bill`, lines, groups, adjustments; resolve the visit's unresolved `BILL` service request; audit; `bill.issued`. A bill whose total is 0 is settled immediately (next row) |
| Settle (`ISSUED → PAID`) | Net payments equal the total | Set `status`, `paid_at`; close the visit exactly as `complete_billing` does today (`CLOSED`, `closed_at`, `next_visit_number + 1`, revoke the table's browser accesses); resolve any service request still unresolved; audit; `bill.paid`, `visit.closed` |
| Void (`ISSUED → VOID`) | `OWNER` or `MANAGER`; reason; net payments are 0 (reverse them first) | Set `status`, `voided_at`, `voided_by_id`, `void_reason`; audit; `bill.voided`. The number stays used |
| Reissue | A void bill exists and no active bill | An ordinary issue; `sequence_in_visit` is the next integer and `replaces_bill_id` points at the void bill |
| Full credit note | Bill `PAID`; `OWNER` or `MANAGER`; reason; refund tenders summing to the total | Section 5 |

Issue is idempotent: if the visit already has an `ISSUED` bill, the request returns it with 200 and writes nothing; a new bill returns 201.

There is no transition out of `PAID` and none out of `VOID`. An issued bill is never edited: a wrong item, a forgotten discount or an unwanted service charge is a void and a reissue, which costs one invoice number and leaves a visible trail.

### Interaction with the visit

| Existing behaviour | Change |
|---|---|
| `start_checkout` freezes ordering | Unchanged, response included: the screens read the preview from `GET …/visits/{id}/bill` |
| `cancel_checkout` returns the visit to `OPEN` | Refused with 409 `BILL_ISSUED` while an `ISSUED` bill exists. Void it first; then the visit can reopen for more orders and be billed again |
| `progress_line` works during `CHECKOUT` | Unchanged; issue requires that nothing is left to progress, so after issue there is nothing it can move |
| Phase 3 undo works during `CHECKOUT` | Refused with 409 `BILL_ISSUED` while an `ISSUED` bill exists |
| `complete_billing` closes the visit | Allowed only when the outlet is in `EXTERNAL` mode (409 `BILLING_MODE_DINEBRIDGE` otherwise). In `DINEBRIDGE` mode the visit closes only through settle |
| A visit with every unit cancelled | New `POST …/close-empty` (`OWNER`, `MANAGER`): closes a `CHECKOUT` visit that has no billable unit, without a bill; audit `visit.closed_empty` |

A deferred constraint trigger on `dining_visit` enforces the rules in the database: a visit may become `CLOSED` only if it has a `closure_record`, or a `PAID` bill, or no billable units; and a visit with an `ISSUED` bill stays in `CHECKOUT`. A trigger on `order_line` refuses any change of a line's quantities or prices, and any new line, while its visit has a bill that is not void: that is what makes the undo rule above hold for every code path.

### Legacy `closure_record`

The table and its rows stay, readable, and unchanged. An outlet in `EXTERNAL` mode keeps writing them through `complete_billing`. An outlet in `DINEBRIDGE` mode never writes one. Nothing is back-filled into `bill`: an external attestation is not an invoice. Phase 6 reports show external-mode days from `closure_record` and DineBridge days from `bill`, labelled. The route and table are removed in a later phase once no outlet is in `EXTERNAL` mode.

### Buyer details

Optional `buyer_name`, `buyer_gstin`, `buyer_address` at issue, for a guest who asks for a "GST bill" in a company name. The supply stays intra-state whatever the buyer's state. If the outlet has `einvoice_applicable = true` and a `buyer_gstin` is given, issue is refused with 409 `EINVOICE_REQUIRED`: that invoice must come from an e-invoicing system, which DineBridge is not (section 12).

## 5. Invoice numbering

Rule relied on (CGST Rule 46(b), and the same wording for bills of supply and credit notes): a consecutive serial number, at most 16 characters, in one or more series, containing only letters, digits, hyphen and slash, unique for a financial year.

### Format

```
{prefix}/{fy}/{serial}        INV/2627/000001        15 characters with a 3-letter prefix, 16 with 4
```

- `prefix`: 1–4 characters `A–Z0–9`, from `outlet_billing_settings.invoice_prefix` (bills) or `credit_note_prefix` (credit notes).
- `fy`: the last two digits of the start and end years of the April–March financial year; `2627` is 1 April 2026 to 31 March 2027. The financial year is taken from `issued_at` in the outlet's time zone.
- `serial`: six digits, zero-padded, starting at 1 in each series. A series is exhausted at 999,999 (about 2,700 bills a day); issue then fails with 409 `SERIES_EXHAUSTED` and the owner chooses a new prefix.

All three document types of section 1 draw from the bill series. Credit notes have their own series.

### `invoice_series`

`id`, `tenant_id`, `outlet_id`, `doc_kind CHECK IN ('BILL','CREDIT_NOTE')`, `fy_start_year smallint`, `issuer_key text`, `prefix text`, `next_serial integer NOT NULL DEFAULT 1 CHECK (next_serial BETWEEN 1 AND 1000000)`, `created_at`.

- `UNIQUE (outlet_id, doc_kind, fy_start_year, issuer_key, prefix)`: the series a document belongs to.
- `UNIQUE (tenant_id, issuer_key, fy_start_year, prefix)`: two outlets that share a GSTIN (same legal entity, same state) cannot use the same prefix in a year, and a credit-note prefix cannot equal a bill prefix. The settings screen checks this on save; the constraint is the backstop.

`issuer_key` is the GSTIN, or the outlet ID for an unregistered seller. A new financial year, a changed prefix or a changed GSTIN each start a new series at 1; an old series is simply no longer drawn from.

### Allocation

```sql
-- Called inside the issuing transaction, after the table and visit rows are locked.
INSERT INTO invoice_series(tenant_id, outlet_id, doc_kind, fy_start_year, issuer_key, prefix)
VALUES (…) ON CONFLICT (outlet_id, doc_kind, fy_start_year, issuer_key, prefix) DO NOTHING;
SELECT id, next_serial FROM invoice_series WHERE … FOR UPDATE;      -- waits for a concurrent issuer
UPDATE invoice_series SET next_serial = next_serial + 1 WHERE id = …;
-- then INSERT INTO bill(… series_id, serial_no = the value read, invoice_number = formatted …)
```

- **Gap-free.** The increment and the bill insert commit or roll back together. A failed issue gives its number back because nothing was committed.
- **No reuse.** `UNIQUE (series_id, serial_no)` on `bill` and on `credit_note`.
- **No skipping, enforced.** A trigger on `invoice_series` allows an update only when `NEW.next_serial = OLD.next_serial + 1` and nothing else changes. A trigger on `bill` and `credit_note` insert requires `serial_no = series.next_serial - 1` and `invoice_number` equal to the formatted value, so a row can only take the number just allocated.
- **Concurrency.** The series row lock is held until commit, so issuing is serial per outlet. That is already true of every state change, because `append_event` holds `outlet_event_mutex` to the end of the transaction.

Lock order for every billing transaction, extending the one phase 3 states: `dining_table` row → `dining_visit` row → (`order_line`, `service_request` rows where touched) → `bill` row → `invoice_series` row → `outlet_event_mutex` (last, inside `append_event`).

### Void bills

A void bill keeps its number forever, is marked cancelled (`status = 'VOID'`, a "CANCELLED" watermark on the PDF), and stays in every listing. The reissue takes the next number. *To confirm with a chartered accountant: a bill cancelled before payment and re-billed is reported as a cancelled document number, with no credit note.*

### Credit notes

The minimum that is coherent: after a bill is `PAID`, the only correction is a **full credit note** that reverses the whole bill, numbered in its own series.

`credit_note`: `id`, `bill_id UNIQUE`, `series_id`, `serial_no`, `credit_note_number`, `fy_start_year`, `issuer_key`, `issued_at`, `business_date`, `issued_by_id`, `reason` (non-blank), `taxable_paise`, `cgst_paise`, `sgst_paise`, `utgst_paise`, `round_off_paise`, `total_paise`. `UNIQUE (series_id, serial_no)`, `UNIQUE (tenant_id, issuer_key, fy_start_year, credit_note_number)`. An insert trigger requires the bill to be `PAID` and every amount to equal the bill's.

Issuing one records, in the same transaction, the refund tenders as negative `payment` rows that carry `credit_note_id` and sum to the bill total. The bill stays `PAID`; reports subtract the credit note in the period it was issued. The visit stays closed. For a seller that is not `REGULAR` the document is titled "Refund Note".

Deferred: partial credit notes, debit notes, and the statutory deadline check for credit notes (30 November after the financial year). *To confirm with a chartered accountant: the reporting of credit notes to unregistered guests in the return.*

## 6. Payments recorded offline

### `payment`

Insert-only.

| Column | Type and constraints |
|---|---|
| `id`, `tenant_id`, `outlet_id`, `bill_id` | FK `bill(tenant_id, outlet_id, id)` |
| `method` | `text NOT NULL CHECK IN ('CASH','CARD_OFFLINE','UPI_OFFLINE','OTHER')` |
| `amount_paise` | `bigint NOT NULL CHECK (amount_paise <> 0)`; negative for a reversal or refund |
| `reference` | `text NOT NULL DEFAULT ''`, ≤ 100: card slip number, UPI reference, or for `OTHER` the name of the method (`CHECK (method <> 'OTHER' OR length(btrim(reference)) > 0)`) |
| `reverses_payment_id` | `uuid UNIQUE`, FK to `payment`: this row cancels that one |
| `credit_note_id` | FK to `credit_note`: this row is a refund under that note |
| `reason` | `text`; `CHECK (amount_paise > 0 OR length(btrim(reason)) > 0)` |
| `received_by_id`, `received_at`, `business_date` | who, when, and the outlet's business date |
| `idempotency_key`, `tender_no` | `UNIQUE (outlet_id, idempotency_key, tender_no)` |

`CHECK ((amount_paise > 0) = (reverses_payment_id IS NULL AND credit_note_id IS NULL))`. An insert trigger requires a reversal to have the same bill and method as its original and exactly the negated amount.

### Rules

- **Take payment.** `POST /staff/bills/{id}/payments` with `Idempotency-Key` and a list of tenders, each `{method, amount_paise, reference}`, and optionally a tip. All tenders in a request are inserted together. A retry with the same key and the same body returns the current bill and inserts nothing (200); the same key with a different body (another amount, method, reference, reason or tip), or for another bill, is refused with 409 `IDEMPOTENCY_CONFLICT`. The same holds for a reversal, a tip and a credit note.
- **Split tenders and part payment.** Any number of tenders, in one request or several. The bill shows `paid_paise` and `due_paise`.
- **No overpayment.** The sum of payments may never exceed the total (409 `OVERPAYMENT`). **Cash change is not stored.** The screen takes "cash received" to show the change; only the amount applied to the bill is sent. Money above the total is either change or a tip, and a tip is its own row.
- **Paid.** The bill becomes `PAID` in the transaction whose payment brings the net to exactly the total, and the visit closes in that same transaction. This replaces the attestation in `complete_billing`: nobody types a total; the total is the bill's.
- **Mistakes.** A wrong tender is reversed by a manager (`POST /staff/payments/{id}/reverse`, reason required), which inserts the negative row. On an `ISSUED` bill the due amount goes back up. On a `PAID` bill a reversal is accepted only together with its replacement in one request (same amount, another method), so the net never leaves the total.
- **Refunds.** Only under a full credit note (section 5).
- Every request that writes a payment, a reversal, a tip or a credit note requires an `Idempotency-Key` header (8–200 characters, as for orders).
- Nothing is ever updated or deleted.

Example (bill D, total 2,577.00): the guest pays 1,500.00 by UPI and hands over ₹1,100 in cash. The request carries `UPI_OFFLINE 150000` with the UPI reference and `CASH 107700`; the screen shows change ₹23. Net paid 2,577.00: the bill is `PAID` and the visit `CLOSED`.

### The seam for phase 5

`api/billing/payments.py::PaymentService.record(bill_id, tenders, tip, actor, idempotency_key)` is the only code that inserts a `payment` that pays a bill, and the only caller of settle apart from the issue of a zero bill (settle itself lives in `api/billing/service.py`). Phase 5 calls the same function from a verified gateway webhook. It adds, without altering phase 4 rows:

- method values `CARD_ONLINE`, `UPI_ONLINE` (a widened `CHECK`), and `payment.attempt_id`;
- a table `payment_attempt` (`bill_id`, `amount_paise`, `tip_paise`, `provider`, `provider_ref`, status `CREATED`/`SUCCEEDED`/`FAILED`/`EXPIRED`), which is mutable and is not a ledger: money exists only once a `payment` row does;
- the interface the gateway adapter implements:

```python
class PaymentGateway(Protocol):
    name: str
    def create_attempt(self, *, bill_id, invoice_number, amount_paise, tip_paise, return_url) -> AttemptHandle: ...
    def parse_webhook(self, headers, body) -> GatewayEvent: ...      # verifies the signature; raises if invalid
    def refund(self, *, provider_ref, amount_paise, reason) -> RefundHandle: ...
```

A guest paying online adds a tip at pay time: the attempt carries `tip_paise`, and success records one payment for the bill amount and one `tip` row, with the attribution of section 3. `received_by_id` is nullable from phase 5 on (a gateway is not a staff member); in phase 4 it is `NOT NULL`. Sending the bill uses `BillDocument.render` and `bill_share_link` (section 7).

## 7. Bill document

### Library

**WeasyPrint**, rendering an HTML template with CSS.

| Considered | Verdict |
|---|---|
| WeasyPrint | Chosen. Text is shaped by Pango and HarfBuzz, so Devanagari, Tamil, Telugu, Kannada, Malayalam, Bengali, Gujarati, Gurmukhi and Odia conjuncts render correctly, with automatic per-glyph font fallback inside a mixed-script item name. A4 and 80 mm are two stylesheets on one template. Reads WebP, PNG, JPEG (through Pillow, already a dependency) and SVG logos |
| ReportLab | Rejected: no complex-script shaping, so Indian-language item names come out broken |
| fpdf2 with uharfbuzz | Workable and needs no system packages, but layout is hand-positioned code, and every template change is a code change |
| Headless Chromium | Rejected: several hundred megabytes in the image and a browser process per render |

The cost is one `apt-get` layer in the `python:3.14-slim` image: `libpango-1.0-0`, `libpangoft2-1.0-0`, `libharfbuzz-subset0`, `fontconfig`. The Dockerfile has no apt step today; this adds one. WeasyPrint is pinned to an exact version.

### Fonts

Bundled in the repository under `api/billing/fonts/` and loaded with `@font-face` from file paths, so rendering never depends on fonts installed in the image: Noto Sans (Latin, digits and ₹ U+20B9), and Noto Sans Devanagari, Bengali, Gujarati, Gurmukhi, Kannada, Malayalam, Oriya, Tamil and Telugu, Regular and Bold, static TTF files under the SIL Open Font License. Twenty files, about 4 MB (first estimated at 7 MB). Urdu is not bundled; it is added when an outlet needs it.

### Stored or regenerated

**Regenerated on demand from the snapshot rows; nothing is stored in phase 4.**

- The record is the data. A stored file would be a second source of truth that can disagree with it.
- A bill's state changes after issue. A PDF stored at issue would not show that the bill was later cancelled; a regenerated one carries the watermark.
- Every figure and every seller string on the document comes from `bill`, `bill_line`, `bill_tax_group`, `bill_adjustment`, `payment` and `credit_note`. No current setting is read, so a ten-year-old bill prints the same content.
- Templates are versioned in code (`templates/billing/v1/…`). A change to what a document says adds a version; old versions stay, and `bill.template_version` says which one a bill uses.

What can drift is pixel-level appearance across WeasyPrint or font upgrades, which is accepted. Rendering takes on the order of 100–300 ms and runs outside any database transaction. The logo is read through the new `read(key)` of phase 2's storage classes and kept in the Django cache for an hour (asset keys are never reused); a missing logo is skipped.

When phase 5 sends a bill to a guest, it stores the exact bytes it sent through the same storage, under a private prefix, as the record of what the guest received. That is a delivery record, not the bill.

### Contents

Every field, in print order. "T" marks fields only on a Tax Invoice.

| Block | Fields |
|---|---|
| Top line | Composition statement (Bill of Supply only) |
| Header | Logo; trade name; legal name if different; address lines, city, state name, pincode; phone, email; GSTIN (or PAN if unregistered); FSSAI number with the label "FSSAI Lic. No."; each certificate as `label: number`; `bill_header` |
| Title | "Tax Invoice", "Bill of Supply" or "Bill"; "CANCELLED" across the page when void |
| Document | Number; date and time of issue (outlet time zone); table label; "Replaces {number}" on a reissue; place of supply: state name and code (T) |
| Buyer | Name, address, GSTIN when given |
| Lines | Serial; description (item, variant, modifiers); SAC; quantity; unit price; amount; "Complimentary" or the line discount where present. Identical lines (same item, variant, modifiers, price, no line adjustment) are merged for display |
| Totals | Subtotal; discounts; service charge (voluntary); taxable value (T); for each rate group, CGST @ x% and SGST or UTGST @ x% with amounts (T); round-off; **total in figures and in words** (Indian numbering: lakh, crore) |
| Tax summary (T) | Per SAC and rate: taxable value, CGST, SGST/UTGST, total tax |
| Notes | "Prices are inclusive of GST" when so; "Tax is not payable on reverse charge" (T) |
| Payment | Each tender: method, amount, reference; amount due if any; "PAID" with the time. Credit note number and date if one exists |
| Footer | `bill_footer`; "This is a computer-generated document and does not require a signature."; the cashier's first name |

Tips are not printed. *To confirm with a chartered accountant: the signature line (Rule 46 excuses a signature only for an electronic invoice issued under the Information Technology Act) and the reverse-charge line.*

### Templates

- `A4`: for download, email and B2B guests.
- `THERMAL_80`: 80 mm roll, 72 mm printable width, larger type, no tax-summary table (rates appear on the tax lines). The page height is computed by rendering once on a long page, measuring the content, and rendering again at that height. Printed from the browser's print dialog. **Included in phase 4**, because a restaurant replacing its POS prints on a thermal printer first.

### Access

| Reader | Route | Scope |
|---|---|---|
| Staff | `GET /staff/bills/{id}/pdf?template=` | Any role at the outlet |
| Guest at the table | `GET /api/v1/bill`, `GET /api/v1/bill/pdf` | The visit of their table |
| Anyone with a link | `GET /api/v1/shared-bills/{token}` | One bill |

The guest's visit is found as phase 3 defines it (the visit of the access's table whose `visit_number` equals the access's `expected_visit_number`), with one extension for these two routes: the visit may be `CLOSED` and the access revoked. The bill is the table's, so a guest sees every line of the visit, which matches phase 3's table-wide order view. Before issue the guest sees the preview, labelled "Estimate"; after issue the bill, with its PDF. The route is declared with `allow_revoked_for=("GET",)`, so a guest can still open the paid bill after the visit closes, until the access cookie expires.

`bill_share_link`: `id`, `tenant_id`, `outlet_id`, `bill_id`, `token_hash bytea UNIQUE` (SHA-256 of a 32-byte random URL-safe token; the token itself is never stored), `created_by_id`, `created_at`, `expires_at`, `revoked_at`. Created by staff (`POST /staff/bills/{id}/share-links`); the screen shows it as a QR code and a copyable link. It expires after `share_link_days` (default 30) and can be revoked (`DELETE /staff/bills/{id}/share-links` revokes every live link of the bill). The public route looks the token up with a new definer function `resolve_bill_share(token_hash)` that returns the tenant and bill for an unexpired, unrevoked link, then sets the tenant context. An unknown, expired or revoked token returns 404 with no detail. Responses carry `Cache-Control: private, no-store` and `Referrer-Policy: no-referrer`.

## 8. Routes, roles and events

All paths have the `/api/v1` prefix. `ALL` is every staff role at the outlet; `MGR` is `OWNER`, `MANAGER`; `TILL` is `OWNER`, `MANAGER`, `CASHIER`.

| Method | Path | Decorator | Entity | Roles | Limit |
|---|---|---|---|---|---|
| GET | `/staff/outlets/{outlet_id}/legal-profile` | staff | outlet | `TILL` | staff default |
| PUT | `/staff/outlets/{outlet_id}/legal-profile` | staff | outlet | `OWNER` | `BILLING_CONFIG` 30/hour per user |
| GET | `/staff/outlets/{outlet_id}/billing-settings` | staff | outlet | `ALL` | staff default |
| PATCH | `/staff/outlets/{outlet_id}/billing-settings` | staff | outlet | `OWNER` | `BILLING_CONFIG` |
| POST | `/staff/outlets/{outlet_id}/tax-categories` | staff, `scope="tenant"` | outlet | `OWNER` | `BILLING_CONFIG` |
| PATCH | `/staff/tax-categories/{tax_category_id}` | staff, `scope="tenant"` | tax_category | `OWNER` | `BILLING_CONFIG` |
| PATCH | `/staff/items/{item_id}` (existing) | staff, `scope="tenant"` | item | `MGR` | accepts `tax_category_id` |
| GET | `/staff/visits/{visit_id}/bill` | staff | visit | `ALL` | staff default |
| POST | `/staff/visits/{visit_id}/adjustments` | staff | visit | `TILL`, narrowed by kind in the view | staff default |
| DELETE | `/staff/adjustments/{adjustment_id}` | staff | adjustment | `TILL`; managers or the creator | staff default |
| POST | `/staff/visits/{visit_id}/bill` | staff | visit | `TILL` | `BILL_WRITE` 120/minute per user |
| POST | `/staff/visits/{visit_id}/close-empty` | staff | visit | `MGR` | `BILL_WRITE` |
| GET | `/staff/outlets/{outlet_id}/bills?date=&status=` | staff | outlet | `TILL` | staff default |
| GET | `/staff/bills/{bill_id}` | staff | bill | `ALL` | staff default |
| GET | `/staff/bills/{bill_id}/pdf` | staff | bill | `ALL` | `BILL_PDF_STAFF` 120/minute per user |
| POST | `/staff/bills/{bill_id}/void` | staff | bill | `MGR` | `BILL_WRITE` |
| POST | `/staff/bills/{bill_id}/payments` | staff | bill | `TILL` | `BILL_WRITE` |
| POST | `/staff/payments/{payment_id}/reverse` | staff | payment | `MGR` | `BILL_WRITE` |
| POST | `/staff/bills/{bill_id}/tips` | staff | bill | `TILL` | `BILL_WRITE` |
| POST | `/staff/bills/{bill_id}/credit-note` | staff | bill | `MGR` | `BILL_WRITE` |
| POST | `/staff/bills/{bill_id}/share-links` | staff | bill | `TILL` | `BILL_WRITE` |
| DELETE | `/staff/bills/{bill_id}/share-links` | staff | bill | `TILL` | `BILL_WRITE` |
| GET | `/bill` | guest, `allow_revoked_for=("GET",)` | — | guest of the table | guest default |
| GET | `/bill/pdf` | guest, `allow_revoked_for=("GET",)` | — | guest of the table | `BILL_PDF_GUEST` 10/minute per access |
| GET | `/shared-bills/{token}` | public | — | — | `BILL_SHARE` 30/minute per client address |
| GET | `/outlets/{outlet_id}/config` (existing) | public | — | — | adds `billing` (below) |

Staff limits apply to non-GET requests as today; the two PDF limits are applied inside the views because they are GETs. `tax_category` is tenant-level, so its two write routes use `scope="tenant"`: only a tenant-wide owner creates or renames a category. The list of categories is returned inside `GET …/billing-settings` (`tax_categories`) and the existing catalogue response, so there is no separate list route.

`GET /staff/visits/{id}/bill` returns `{visit_status, mode, preview | bill, adjustments, payments, tips, previous_bills, blockers, buyer_details_required, settings, served_by, staff}`, where `blockers` lists what stops an issue (`BILLING_MODE_EXTERNAL`, `LEGAL_PROFILE_MISSING`, `TAX_SETTINGS_MISSING`, `VISIT_NOT_IN_CHECKOUT`, `OUTSTANDING_UNITS`, `NO_BILLABLE_UNITS`). The public config adds `billing: {mode, prices_include_tax, legal: {legal_name, trade_name, gstin, fssai_number, address, certificates}}`; all of it is printed on every bill.

### Who can do what

| Action | Owner | Manager | Cashier | Waiter | Kitchen | Guest |
|---|---|---|---|---|---|---|
| Edit legal profile, tax and billing settings | ✓ | read | read | — | — | public part |
| Set an item's tax category | ✓ | ✓ | — | — | — | — |
| See preview and bill, download PDF | ✓ | ✓ | ✓ | ✓ | ✓ | own table |
| Add service charge | ✓ | ✓ | ✓ | — | — | — |
| Bill discount | ✓ | ✓ | up to the limit | — | — | — |
| Line discount, complimentary | ✓ | ✓ | — | — | — | — |
| Issue a bill | ✓ | ✓ | ✓ | — | — | — |
| Take payment, record a tip, create a share link | ✓ | ✓ | ✓ | — | — | — |
| Void, reverse a payment, credit note, close an empty visit | ✓ | ✓ | — | — | — | — |

### `resolve_entity`

`CREATE OR REPLACE` with four more kinds: `bill`, `payment` and `adjustment` (→ `visit_adjustment`) return `tenant_id, outlet_id`; `tax_category` returns `tenant_id` only. The function is one `CASE`, so the migration must restate every kind present at that point, including `delivery` from phase 3. `LABELS` in `policy.py` gains the four names.

### Events

Appended last in each transaction with `append_event`. Payloads carry IDs and amounts, never names or reasons.

| Event type | Payload |
|---|---|
| `outlet.legal_profile_updated`, `outlet.billing_settings_updated` | `{outlet_id}` |
| `visit.adjustments_changed` | `{visit_id}` |
| `bill.issued` | `{bill_id, visit_id, invoice_number, total_paise, sequence_in_visit}` |
| `bill.voided` | `{bill_id, visit_id, invoice_number}` |
| `payment.recorded` | `{bill_id, visit_id, payment_ids, paid_paise, due_paise}` |
| `payment.reversed` | `{bill_id, visit_id, payment_id, paid_paise, due_paise}` |
| `bill.paid` | `{bill_id, visit_id, total_paise}` |
| `visit.closed` (existing) | `{visit_id}` |
| `tip.recorded` | `{bill_id, tip_id, amount_paise}` |
| `credit_note.issued` | `{bill_id, credit_note_id, credit_note_number, total_paise}` |

All are written with `visit_id` except the two outlet events. `bill.issued`, `bill.voided`, `bill.paid` and `visit.adjustments_changed` are added to the guest stream's list in phase 2's worker; the guest receives only the type and ID and refetches `GET /bill`.

### Audit

Every write in this phase calls `audit()`. Actions: `legal_profile.updated`, `billing_settings.updated`, `tax_category.created`, `tax_category.updated`, `item.tax_category_changed`, `visit.adjustment_added`, `visit.adjustment_removed`, `bill.issued`, `bill.voided`, `payment.recorded`, `payment.reversed`, `tip.recorded`, `credit_note.issued`, `bill.share_link_created`, `bill.share_link_revoked`, `visit.closed`, `visit.closed_empty`. Configuration changes store full before and after rows; money actions store the amounts and the reason in `reason`.

## 9. Data integrity

### Privileges

Migration 008 set default privileges that give `dinebridge_app` `SELECT, INSERT, UPDATE, DELETE` on every new table. Each billing table is therefore narrowed explicitly in the migration that creates it.

| Table | App role may | Enforced by |
|---|---|---|
| `gst_state` | `SELECT` | `REVOKE INSERT, UPDATE, DELETE` |
| `outlet_legal_profile`, `outlet_billing_settings` | `SELECT`, `INSERT`, `UPDATE` | `REVOKE DELETE`; row constraints |
| `tax_category` | `SELECT`, `INSERT`, `UPDATE (name, active, updated_at)` | `REVOKE UPDATE, DELETE` then the column grant |
| `visit_adjustment` | `SELECT`, `INSERT`, `UPDATE (removed_at, removed_by_id)` | column grant; trigger: only NULL → value, and only while the visit has no `ISSUED` or `PAID` bill |
| `invoice_series` | `SELECT`, `INSERT`, `UPDATE (next_serial)` | column grant; trigger: exactly `+ 1` |
| `bill` | `SELECT`, `INSERT`, `UPDATE (status, paid_at, voided_at, voided_by_id, void_reason)` | column grant; `bill_guard` trigger (below) |
| `bill_line`, `bill_tax_group`, `bill_adjustment`, `credit_note`, `payment`, `tip`, `tip_share` | `SELECT`, `INSERT` | `REVOKE UPDATE, DELETE`; `BEFORE UPDATE OR DELETE` trigger running the existing `reject_ledger_mutation()` |
| `bill_share_link` | `SELECT`, `INSERT`, `UPDATE (revoked_at)` | column grant; trigger: revoked once, nothing else changes |

The triggers fire for every role, including the owner. Correcting billing data by hand therefore needs a migration that disables a trigger by name, which is visible in review.

`bill_guard` (`BEFORE UPDATE OR DELETE ON bill`):

- `DELETE` is rejected.
- Any column outside the five state columns differing between `OLD` and `NEW` is rejected.
- `OLD.status` must be `ISSUED`; `NEW.status` must be `PAID` or `VOID`.

A `BEFORE INSERT` trigger on `bill` requires `status = 'ISSUED'`, `created_txid = pg_current_xact_id()` and the serial just allocated from its series (section 5). `BEFORE INSERT` triggers on `bill_line`, `bill_tax_group` and `bill_adjustment` require the parent's `created_txid` to equal `pg_current_xact_id()`, so nothing can be appended to a bill after the transaction that issued it.

`SELECT … FOR UPDATE` needs `UPDATE` on at least one column. It works on `bill` and `invoice_series`; on the pure insert-only tables it is refused, and nothing needs it there.

### Cross-row consistency

One function, `bill_assert_consistent(p_bill uuid)`, raises on the first failed check. It is called by `DEFERRABLE INITIALLY DEFERRED` constraint triggers after insert on `bill`, `bill_line`, `bill_tax_group`, `bill_adjustment`, `payment` and `credit_note`, and after update on `bill`, so it runs once the transaction has written everything and before it commits. (The three child tables have triggers of their own although their rows can only be written in the transaction that inserts their bill: that transaction can run the bill's check early with `SET CONSTRAINTS ALL IMMEDIATE` and write a wrong child row afterwards. The check runs once per row, not once per bill: running it once per bill needs a marker kept by the session, which the session's role could forge. On a bill of 40 lines, 2 tax groups and 4 adjustments one check takes about 1 ms and all 47 about 27 ms at commit.) The checks are one set-returning function, `billing_violations(bill)`, shared by `bill_assert_consistent` and the report below, so the two cannot drift apart. A failure has SQLSTATE `DB001`; its figures are in the error's `DETAIL`, which is never logged. A violation aborts the commit; the API maps it to 500 and logs it as critical, because it means a bug, not a user error.

| # | Check |
|---|---|
| C1 | `Σ bill_line.gross_paise = bill.gross_paise` |
| C2 | `Σ bill_line.line_discount_paise = bill.line_discount_paise = Σ bill_adjustment.amount_paise` over `LINE_DISCOUNT` and `COMPLIMENTARY` |
| C3 | `Σ bill_line.bill_discount_share_paise = bill.bill_discount_paise = Σ bill_adjustment.amount_paise` over `BILL_DISCOUNT` |
| C4 | `Σ bill_line.net_paise = bill.net_paise` |
| C5 | `bill.service_charge_paise = Σ bill_adjustment.amount_paise` over `SERVICE_CHARGE` `= Σ bill_tax_group.service_charge_share_paise` |
| C6 | For each group: `base_paise = Σ net_paise of its lines + service_charge_share_paise`; every line's `(tax_rate_bp, hsn_sac)` has a group and every group has a line |
| C7 | For each group: exclusive, `taxable_paise = base_paise` and `cgst_paise = (2*taxable*(rate/2) + 10000) / 20000`; inclusive, `cgst_paise = (2*base*(rate/2) + 10000 + rate) / (2*(10000 + rate))` and `taxable_paise = base_paise - 2*cgst_paise`. Integer division, which is `rhu` |
| C8 | `Σ` of the groups' `taxable_paise`, `cgst_paise`, `sgst_paise`, `utgst_paise` equal the bill's columns |
| C9 | With `paid = Σ payment.amount_paise` and `credited = coalesce(credit_note.total_paise, 0)`: `ISSUED` ⇒ `0 <= paid < total`; `PAID` ⇒ `paid = total - credited`; `VOID` ⇒ `paid = 0` |
| C10 | A credit note exists only for a `PAID` bill and equals it amount for amount |
| C11 | The bill has at least one line, and `bill_line.quantity = order_line.quantity - order_line.cancelled_qty` for every line of a bill that is not void |

Together with the row `CHECK`s of section 4, C1–C8 mean lines + adjustments + taxes + round-off equal the total, exactly, or the bill does not exist.

Two more deferred triggers: the shares of a tip sum to the tip (on `tip`, `tip_share`), and the visit-close rule of section 4 (on `dining_visit`).

### Scheduled check

`billing_integrity_report()` returns one row per violation, `(bill_id, check_name, expected, actual)`, running C1–C11 as set-based queries over all bills, plus:

| # | Check |
|---|---|
| S1 | For every series: the count of its documents equals `next_serial - 1` and their serials are exactly `1 … next_serial - 1` (no gap, no duplicate) |
| S2 | No visit has two bills that are not void; every `CLOSED` visit with billable units has a `PAID` bill or a `closure_record` (in either mode, so no record of when an outlet switched is needed) |
| S3 | An `ISSUED` bill belongs to a visit in `CHECKOUT`, a `PAID` bill to a `CLOSED` visit |
| S4 | Every tip's shares sum to it |

The management command `check_billing_integrity` (owner role) runs the report and additionally recomputes `content_hash` for every bill and recomputes each bill's figures with `compute()` at its `calc_version`. Any row, any hash mismatch or any figure mismatch logs at critical level and exits non-zero. It runs through the `ops` service at every deploy and in CI after the test suite. Between deploys, phase 2's `backup` service runs the SQL report alone once a day after its dump (`psql`, owner role) and treats a non-empty result as a failed run. `db/tests/002_billing_integrity.sql` asserts the report is empty, in the style of `001_integrity.sql`.

### Row-level security

Every new table with `tenant_id` gets `ENABLE ROW LEVEL SECURITY` and its policies in the migration that creates it. The three configuration tables (`tax_category`, `outlet_legal_profile`, `outlet_billing_settings`) and the bill tables share one pattern, stricter than the standard `tenant_isolation` policy: reading needs only the tenant (the public config names the seller, and a guest's estimate and bill are read through the API from all of them), writing needs a signed-in member of the tenant (`tenant_read` for `SELECT`, `staff_insert` and `staff_update` with `app_staff_in_tenant()`, no policy for `DELETE`), so a guest's request cannot write money or configuration even through a bug; `invoice_series`, `tip`, `tip_share` and `bill_share_link` are staff-only for reading too. `gst_state` gets the read-only policy of section 1. `resolve_bill_share` is `SECURITY DEFINER`, owned by `dinebridge`, `SET search_path = public, pg_temp`, executable only by `dinebridge_app`, like the resolvers of migration 008. The consistency functions are `SECURITY INVOKER`: they read the same tenant's rows the transaction just wrote.

## 10. Frontend

`money()` in `StaffApp.tsx` and `formatMoney()` in `App.tsx` format with `maximumFractionDigits: 0`. Billing screens use a new `rupees(paise)` that always shows two decimals; the menu keeps the old one.

### Staff: visit panel (`frontend/src/staff/VisitBill.tsx`)

Phase 3 splits `StaffApp.tsx` into views under `frontend/src/staff/` and leaves the cashier's Tables section unchanged for this phase. The external-bill form (`billRef`, `billAmount`, `billMethod`) is shown only in `EXTERNAL` mode. In `DINEBRIDGE` mode the panel shows, from `GET /staff/visits/{id}/bill`:

| State | Shown | Actions |
|---|---|---|
| Visit `OPEN` | Running preview: lines, discounts, taxes, round-off, total; "Estimate" | Add or remove discount, complimentary, service charge; Start checkout |
| Visit `CHECKOUT`, no bill | The same preview and the list of blockers | Adjustments; optional buyer details; **Issue bill** (sends `expected_total_paise`); Back to ordering |
| `ISSUED` | The bill, its number, paid and due | **Take payment**; Print (thermal), Download (A4); Share (QR and link); Void (manager, reason) |
| `PAID` | The bill, tenders, tip | Print, Download, Share; Add tip (same business day); Credit note (manager), from the day's bill list |
| `VOID` | Listed under "Previous bills" with the reason | Download |

Take payment is a sheet: the due amount; rows of tender (method, amount, reference), "Add another method" for a split; for cash, a "received" field that shows the change; an optional tip with "for: served staff (automatic)" or one named person; a confirm button that reads "Record ₹2,577.00 and close table". The request carries an `Idempotency-Key` generated when the sheet opens. A 409 `BILL_CHANGED` or `OVERPAYMENT` reloads the bill.

A "Bills" list under Tables (cashier and above) shows the business day's bills by number with status, for reprint, credit note and payment correction after the table has closed.

### Staff: settings

Two panels under Settings, visible to owners (read-only for managers):

- **Legal profile**: registration type first, which shows or hides GSTIN; GSTIN checked as typed (format, check character, state match) and it fills the state and PAN; FSSAI; structured address with a state dropdown from `gst_state`; certificates as repeatable label/number rows; header and footer; bill logo; "Copy from another outlet"; the alcohol question. A live preview of the bill header sits beside the form.
- **Tax and billing**: default tax category (the two seeded ones explained in plain words: "Most restaurants: 5%" / "Restaurant inside a hotel classed as specified premises: 18%"); prices include GST; round to the rupee; service charge with the legal notice and acknowledgement; cashier discount limit; number prefixes with a preview of the next number; default print template; and the switch **Bill from DineBridge**, enabled only when the profile is complete, with a confirmation that the external-bill form will disappear.

### Staff: menu editor (`MenuStudio.tsx`)

The item form gains "Tax category" with "Outlet default (5%)" selected and the other active categories below, and a note that an explicit choice applies at every outlet of the brand. The catalogue response adds `tax_category_id`.

### Guest (`App.tsx`)

- Phase 3's "Your table" tab gains **View bill**, replacing its running subtotal and "taxes are added at billing" note: before issue, the estimate for the whole table with the line "Final bill is issued by the restaurant"; after issue, the bill with number, tax lines, paid/due and "Download PDF". It refetches on the guest stream's bill events.
- **Request bill** keeps creating a `BILL` service request. Its confirmation now adds "You can view your bill here" with the link. Issuing the bill resolves the request.
- The cart note becomes "GST extra as applicable" or "Prices include GST" from the public config; in `EXTERNAL` mode the current sentence stays.
- A footer on the menu shows the legal name, GSTIN and FSSAI number from the public config.
- There is no pay button in phase 4. Phase 5 adds it on the issued bill.

## 11. Reporting hooks for phase 6

No reports are designed here. These columns and indexes exist so that they are cheap.

- `business_date date` on `bill`, `payment`, `tip` and `credit_note`: the outlet-local date of `issued_at - day_start` (or `received_at`, `recorded_at`), computed once at insert. Day, week and month sales are range scans with no time-zone arithmetic. `day_start` lets an outlet that trades past midnight keep one night in one day.
- `bill_outlet_date_idx ON bill(outlet_id, business_date) INCLUDE (status, total_paise, taxable_paise, cgst_paise, sgst_paise, utgst_paise)`: day sales and total tax from the index alone, with `status <> 'VOID'`.
- `bill_tax_group` has primary key `(bill_id, rate_bp, hsn_sac)`: tax collected by rate is `bill` (by the index above) joined to its groups. The SAC-wise summary a return needs is the same query grouped by `hsn_sac`.
- `payment_outlet_date_idx ON payment(outlet_id, business_date, method) INCLUDE (amount_paise)`: payment-method totals; reversals and refunds net out because they are negative rows.
- `credit_note_outlet_date_idx ON credit_note(outlet_id, business_date)`: credit notes reduce sales in the period they are issued.
- `tip_outlet_date_idx ON tip(outlet_id, business_date)` and `tip_share(staff_user_id)`: tips by day and by person.
- `bill_line(bill_id)` and `bill_line.order_line_id`: item sales join to `order_line` and through `offering_id` to the item. `bill_line.net_paise` is the item's sales value in listed-price terms; `bill.prices_include_tax` says which.
- `bill_adjustment(bill_id, kind)` with `granted_by_id`: discounts by reason and by person.

Later, from the same rows: GSTR-1 export (B2C summary by rate, B2B invoices by `buyer_gstin`, HSN summary, documents issued with cancelled counts from `invoice_series` and void bills) and the composition return figures.

## Migration and rollout

| Migration | Content |
|---|---|
| `021_billing_reference` | `gst_state` and its seed; `gstin_check_char`, `gstin_valid` |
| `022_billing_config` | `tax_category` with seed rows and the tenant trigger; `outlet_legal_profile`; `outlet_billing_settings` with a row for every existing outlet (`EXTERNAL`) and the outlet trigger; `menu_item.tax_category_id`; `outlet_business_date()`; privileges and policies |
| `023_billing_documents` | `invoice_series`, `visit_adjustment`, `bill`, `bill_line`, `bill_tax_group`, `bill_adjustment`, `credit_note`, `payment`, `tip`, `tip_share`, `bill_share_link`; constraints, guard triggers, privileges, policies, indexes |
| `024_billing_functions` | `billing_violations`, `bill_assert_consistent`, the deferred constraint triggers, `billing_integrity_report`, the visit and order-line guards, `resolve_bill_share`, `resolve_entity` with the new kinds |

None of these changes existing rows except adding one nullable column to `menu_item`. `db/rollback/024_disable_billing_consistency.sql` disables the deferred consistency triggers (and nothing else), for use only if a false positive blocks service.

Code lives in a new package `api/billing/` (`tax.py`, `gstin.py`, `numbering.py`, `guard.py`, `config.py`, `service.py`, `payments.py`, `integrity.py`, `links.py`, `document.py`, `render_check.py`, `views.py`, `serializers.py`, `templates/`, `fonts/`). `api/staff.py` keeps `start_checkout`, `cancel_checkout` and `complete_billing`, each with the mode check added.

Rollout:

1. Deploy migrations and code. Every outlet is in `EXTERNAL` mode: nothing changes for staff or guests, and the external-bill form works as before. The new settings panels appear for owners.
2. Per outlet, the owner completes the legal profile and the tax settings. **Billing stays disabled until then**: the switch is greyed out with the list of what is missing, and the API refuses `DINEBRIDGE` mode without a profile and a default category.
3. The owner previews a bill on a live table (the preview works in either mode once the profile exists) and checks it with their accountant.
4. The owner switches the outlet to `DINEBRIDGE`. The switch is refused while any visit of the outlet is in `CHECKOUT`, so no table is caught between the two flows. From then on `complete-billing` is refused for that outlet.
5. Switching back to `EXTERNAL` is allowed when no bill of the outlet is `ISSUED`. Bills already issued stay as they are. The number series continues if the outlet returns.

The `EXTERNAL` mode and `closure_record` writes are removed in a later phase, after every outlet has switched.

## Tests

Added to the existing pytest suite. `hypothesis` is added as a development dependency for the property tests.

| Suite | Checks |
|---|---|
| Tax arithmetic: examples | Examples A–F of section 2 and the tip example of section 3, to the paisa |
| Tax arithmetic: properties | For generated bills (1–40 lines, prices 0–₹50,000, quantities 1–20, both pricing modes, rates 0/5/18%, every adjustment combination, both rounding settings): all sums of C1–C8 hold; CGST equals SGST; `-49 <= round_off <= 50`; the total is a whole rupee when rounding is on; inclusive pricing gives `taxable + tax = base`; allocations sum exactly and no share exceeds its weight's ceiling; no negative amount; the result is unchanged when lines are shuffled and re-sorted by `line_no`; a non-`REGULAR` seller has zero tax; the function never produces or accepts a `float` |
| GSTIN | Known-good numbers pass; every single-character change of one fails; state mismatch and PAN mismatch are rejected by the form and by the table constraint; SQL and Python implementations agree on generated strings |
| Invoice numbers: concurrency | Real commits: 50 threads issue bills for 50 visits of one outlet; the numbers are exactly 1…50 with no gap or duplicate. A transaction that fails after allocation leaves no gap. Two outlets sharing a GSTIN cannot hold the same prefix. A bill issued on 1 April local time starts the new year's series at 1. Format is at most 16 characters of the allowed set |
| Lifecycle | Issue is refused with outstanding units, in `OPEN`, in `EXTERNAL` mode, with a changed total, and with a second active bill; two concurrent issues for one visit produce one bill; a zero-total bill is paid and the visit closed at issue; void needs zero net payments; reissue points at the void bill; `cancel-checkout` and phase 3's undo are refused while a bill is issued; `complete-billing` is refused in `DINEBRIDGE` mode; `close-empty` works only with no billable unit |
| Payments | Split tenders; part payment; overpayment refused; the paying request closes the visit, advances `next_visit_number` and revokes access exactly once; an idempotent retry inserts nothing; two cashiers paying the same bill at once cannot overpay; reversal rules on `ISSUED` and `PAID` bills; credit note with refunds leaves C9 true |
| Immutability | As `dinebridge_app`: `UPDATE` and `DELETE` on each insert-only table fail on privilege; `UPDATE bill SET total_paise` fails; `PAID → ISSUED`, `VOID → ISSUED` and `PAID → VOID` fail; inserting a line into a committed bill fails; `next_serial` cannot move by anything but one; `tax_category.rate_bp` cannot change. As the owner role: the same statements fail on the triggers |
| Consistency triggers | For each of C1–C11, a deliberately wrong insert through raw SQL fails at commit |
| Integrity report | Empty after the whole suite; non-empty for a tampered row created with triggers disabled in a test-only transaction |
| Isolation | The existing schema, row and route isolation suites pick up the new tables and staff routes automatically; added cases: a guest reads only their own table's bill, not another table's or another tenant's; a share token of tenant A resolves only its bill; an expired or revoked token is 404; `gst_state` is readable and not writable |
| Roles | Each row of the "who can do what" table, including the cashier discount limit and outlet-only versus tenant-wide owners on tax categories |
| Document | For each template and document type, the PDF's extracted text contains every field of section 7; an item name in Devanagari, Tamil and Telugu and the ₹ sign extract correctly; a void bill carries "CANCELLED"; the composition statement is the first text on a Bill of Supply; rendering works in the built Docker image (a CI step, since system libraries are involved) |
| Snapshot | Changing the legal profile, a category name, an item name and the settings after issue changes neither the bill's JSON nor its PDF text |

## Done when

- An owner completes a legal profile with a real GSTIN, switches the outlet on, and a cashier issues `INV/2627/000001` for a table, takes ₹1,500 by UPI and the rest in cash, and the table closes.
- The guest at that table sees the same bill on their phone and downloads a PDF whose totals match examples A–F to the paisa for the corresponding inputs.
- A manager voids an issued bill, the cashier reissues it, and the two numbers are consecutive with the first marked cancelled.
- Fifty concurrent issues produce fifty consecutive numbers.
- As the app role, no statement can change an amount on an issued bill, and a hand-made inconsistent bill cannot commit.
- `check_billing_integrity` exits zero in CI and after the pilot outlet's first day.
- An outlet without a legal profile behaves exactly as it does today.
- The outlet's chartered accountant has reviewed a sample Tax Invoice (and Bill of Supply if applicable) and the CA items of section 12 are answered.

## 12. Compliance notes and sources

Checked on **2026-11-29** by web search and page fetch. The CBIC rule pages (`taxinformation.cbic.gov.in`) could not be fetched from the build environment (certificate error), so several points rest on reproductions of the rules and on practitioner commentary rather than the official text. This section is not legal advice; the last table lists what a chartered accountant must confirm before a pilot.

### Verified

| Point | What the design relies on | Source |
|---|---|---|
| Restaurant GST rate | 5% without input tax credit; 18% with credit at "specified premises"; from 1 April 2025 specified premises are defined by the hotel's actual room value above ₹7,500 a day in the previous year or by a hotel's opt-in declaration (Notification 05/2025-Central Tax (Rate), 16 January 2025, amending 11/2017); a standalone restaurant cannot opt in. No later change was found in 2026 coverage | TaxGuru FAQ on specified premises (taxguru.in/goods-and-service-tax/faqs-restaurant-service-supplied-specified-premises.html); Bajaj Finserv, Razorpay and Motilal Oswal 2026 guides |
| Place of supply | Restaurant and catering services: where the services are actually performed (IGST Act s.12(4)); dine-in at the outlet is therefore intra-state | CBIC IGST Act s.12 page (search excerpt); Teachoo |
| SAC | 9963; 996331 for restaurants, cafes and similar eating facilities | Notification 11/2017 annexure as reproduced by busy.in and incorpx.io |
| Invoice number | Consecutive serial, at most sixteen characters, one or multiple series, letters, digits, hyphen and slash, unique for a financial year (Rule 46(b)) | CBIC Rule 46 (search excerpt); gstzen.in reproduction; ERPNext documentation |
| Tax invoice particulars | Rule 46 (a)–(q) as listed by gstzen.in: supplier name, address, GSTIN; number; date; recipient details where registered, or where the value is ₹50,000 or more, or on request; HSN/SAC; description; quantity; total value; taxable value after discount; rates; tax amounts; place of supply for inter-state; reverse charge; signature, not required for an electronic invoice under the IT Act | gstzen.in/a/tax-invoice-cgst-rule-46.html |
| Bill of supply | Issued instead of a tax invoice by a composition taxpayer (CGST Act s.31(3)(c)); the words "composition taxable person, not eligible to collect tax on supplies" at the top; "composition taxable person" on the signboard | cbic-gst.gov.in/composition-rules.html; knowyourgst.com on s.31 |
| Composition for restaurants | 5% of turnover (2.5% + 2.5%), limit ₹1.5 crore (₹75 lakh in some states), no tax collected from the guest | ClearTax, busy.in, Paytm guides |
| Rounding | CGST Act s.170: tax and other sums payable are rounded to the nearest rupee, 50 paise or more upward. The return forms accept two decimals, and the e-invoice schema has a separate invoice-level round-off field | ClearTax and ICAI pages on s.170; gimbooks.com |
| Service charge | CCPA guidelines of 4 July 2022; upheld by the Delhi High Court on 28 March 2025 (W.P.(C) 10683/2022); appeals pending before a Division Bench with no stay; CCPA enforcement continuing in 2026 | Business Standard 28 March 2025; Bar & Bench; the judgment on delhihighcourt.nic.in |
| FSSAI number on bills | FSSAI order of 8 June 2021: the 14-digit licence or registration number on cash receipts, invoices, cash memos and bills, from 1 October 2021 (some reports say enforcement from 1 January 2022) | FSSAI order PDF (fssai.gov.in); Deccan Herald; LiveLaw |
| E-invoicing | Mandatory for business-to-business invoices when aggregate turnover exceeded ₹5 crore in any year since 2017–18 (from 1 August 2023); unchanged for 2026–27 per the guides found; not required for invoices to consumers | Tally Solutions, IndiaFilings, gimbooks.com |
| GSTIN check character | Luhn mod 36 over 14 characters; computed here for `27AAPFU0939F1ZV` | python-stdnum documentation; public validators. Not in the Act or Rules |
| Small invoices | A registered person may skip the tax invoice below ₹200 for an unregistered buyer who does not ask (s.31(3)(b)). DineBridge issues one for every visit regardless | knowyourgst.com on s.31 |

### Deferred, and when it matters

| Item | When it becomes necessary |
|---|---|
| E-invoicing (IRN) | An outlet whose legal entity is over the ₹5 crore threshold and that issues invoices to registered buyers. Until then `einvoice_applicable` blocks those invoices |
| Dynamic QR code on consumer invoices | Entities with turnover above ₹500 crore (Notification 14/2020-Central Tax); current status in 2026 was not confirmed |
| GSTR-1, GSTR-3B, CMP-08 export files | When owners ask; the data is in place (section 11) |
| Alcohol under state VAT | Before any outlet bills drinks through DineBridge |
| Record retention | Books are kept for 72 months after the annual return's due date (CGST Act s.36, from secondary sources). Nothing in this phase deletes billing data; the retention policy belongs with backups in phase 2 |

### To confirm with a chartered accountant

Each has a default that the design uses until told otherwise.

| # | Question | Default in this design |
|---|---|---|
| 1 | The exact current text of Rule 46, Rule 49 and Rule 53(1A), and whether any particular is missing from the layout of section 7 | The field list of section 7 |
| 2 | Is a signature needed on a printed bill, and is "computer-generated, no signature required" acceptable | The line is printed; no signature block |
| 3 | Is rounding the invoice total to the rupee, with tax lines kept in paise, acceptable under s.170 | Yes; `round_to_rupee` can be turned off per outlet |
| 4 | May the three document types share one number series per outlet, and may a void bill be reported as a cancelled number without a credit note | Yes to both |
| 5 | Is a voluntary tip passed to staff outside the value of supply, including when it is collected by card with the bill | Yes; tips are never taxed and never on the bill |
| 6 | Is a voluntary service charge taxed at the food's rate | Yes |
| 7 | Are complimentary items correctly shown at nil value with no GST | Yes |
| 8 | Is every item served for consumption in the restaurant (including packaged water and soft drinks) taxed at the restaurant-service rate under SAC 996331 | Yes; one default category per outlet |
| 9 | For an outlet in a specified premises: is 18% correct for it this year, and how is the yearly status change handled | The owner selects `GST18`; the rate is a setting, changed on 1 April if the status changes |
| 10 | The state-code list and which territories use UTGST | The seed of section 1 |
| 11 | May a composition restaurant serve alcohol; the ₹75 lakh states | Not enforced by the software |
| 12 | For composition and unregistered sellers, the right document for a refund after payment | "Refund Note" from the credit-note series |
| 13 | HSN/SAC digits required on consumer bills at the outlet's turnover | Six digits always |
| 14 | How credit notes to unregistered guests and the time limit under s.34 are reported | Recorded with date and bill reference; reporting is the accountant's |

## Open questions for the product owner

Work proceeds on the recommended default for each.

| # | Question | Recommended default |
|---|---|---|
| 1 | Should menu prices be tax-exclusive or inclusive by default | Exclusive, switchable per outlet |
| 2 | May a cashier give discounts without a manager | No (`cashier_discount_limit_bp = 0`); the owner can raise it per outlet |
| 3 | Should waiters be able to take payment at the table | No in phase 4: cashier, manager, owner. Revisit with online payments in phase 5 |
| 4 | When several staff served a table, how is a tip split | By units served, unless the cashier names one person. The alternative is "all of it to the table's section waiter" |
| 5 | Should managers get a share when they served | Yes: whoever served shares. Say so if owners and managers must be excluded |
| 6 | Outlets that serve alcohol | Not billable in phase 4; they keep their drinks billing elsewhere. If the first pilot outlet serves alcohol, this becomes the next piece of work before its launch |
| 7 | Is a full credit note enough for refunds after payment | Yes for the pilot; partial credit notes arrive with gateway refunds in phase 5 |
| 8 | How long should a shared bill link work | 30 days, revocable |
| 9 | Should the table close automatically the moment the bill is fully paid | Yes, as today's `complete-billing` does |
| 10 | Business day for restaurants open past midnight | Calendar day (`day_start = 00:00`); an owner can set, for example, 04:00 |
| 11 | Which printers do pilot outlets have | Assume an 80 mm thermal printer usable from the browser's print dialog; if not, direct printer support is separate work |
| 12 | Should guests see the running estimate before the bill is issued, including other guests' orders at the table | Yes: the bill belongs to the table |
| 13 | Is the service-charge label fixed | Yes: "Service charge (voluntary)", not editable |

## Revisions of 2026-12-02 (made while the implementation plan was written)

The plan is `docs/superpowers/plans/2026-12-02-phase4-billing.md`. Every worked example of section 2 and the tip example of section 3 were recomputed, by hand and by running the arithmetic: all are right as printed, and none was changed. What changed:

| Where | Change | Why |
|---|---|---|
| Context | Phases 2 and 3 are built; migrations 021–024 confirmed | The code was read again: phase 3 ends at `020_visit_move_cascades` |
| 1, 2 | `outlet_legal_profile.serves_alcohol`, `created_at`; the two row-creating triggers are `SECURITY DEFINER` | The alcohol answer has to persist to keep its instruction on screen; a trigger insert must not depend on the context of whoever creates a tenant or outlet |
| 3 | `tip_share` carries `tenant_id`, `outlet_id`; a tip follows its tender through a reversal; a void reverses standing tips; a tip's key may be 220 characters | Section 4 says every table has both columns; the spec defined a negative tip row but not when one is written |
| 4 | Two more `CHECK`s on `bill`; a bill is inserted only for a visit in `CHECKOUT`; the snapshot also freezes the time zone and the cashier's first name; the checkout response is unchanged | Backstops for rules the API already follows; the printed time and name must not depend on later data; the screens read the preview route |
| 4, 9 | Guards `order_line_billed` and `dining_visit_billing`; deferred triggers only on `bill`, `payment`, `credit_note`; one function behind the commit-time check and the report; S2 without "after the switch"; S3 covers `PAID` too | "Undo is refused while a bill is issued" must hold for every path; the child tables are covered by their bill's trigger; one implementation cannot drift; the mode-switch time is not stored |
| 6 | `settle` is in `service.py` and is also called by the issue of a zero bill | A bill of zero is paid at issue, before any payment exists |
| 7, 8 | `DELETE /staff/bills/{id}/share-links`; the fields of `GET …/visits/{id}/bill`; fonts are 20 files, about 4 MB | The spec named revocation and its audit action but no route |
| 9 | Row-level security of the bill tables: tenant to read, staff to write; four tables staff-only | Stricter than the standard policy, at no cost to any route |

## Revisions made during implementation

| Where | Change | Why |
|---|---|---|
| 9 | `bill_line`, `bill_tax_group` and `bill_adjustment` have their own deferred consistency triggers (`…_consistent`), one check per row | A transaction could use up the bill's check with `SET CONSTRAINTS ALL IMMEDIATE` and then write a wrong child row; the API role was able to commit that |
| 6 | The same `Idempotency-Key` with a different body is refused (409 `IDEMPOTENCY_CONFLICT`) instead of being answered as a retry | A request that differs from the first attempt must never be answered as if it had been recorded. No column was added: the request is compared with the rows its key wrote |
| 9 | `tax_category`, `outlet_legal_profile` and `outlet_billing_settings`: tenant to read, staff to write, like the bill tables | With the plain `tenant_isolation` policy a guest's context could insert a tax category or rewrite the legal profile and the billing settings at the database level; only the routes stood in the way |
| 4 | `bill_adjustment.bill_line_id` references `bill_line(tenant_id, outlet_id, bill_id, id)` with the adjustment's own `bill_id` | The reference named the outlet but not the bill, so SQL could attach an adjustment to a line of another bill of the same outlet |
