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
  BEGIN
    DELETE FROM bill WHERE id = v_bill;
    RAISE EXCEPTION 'a bill was deleted';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'a bill was deleted' THEN RAISE; END IF;
  END;
  BEGIN
    DELETE FROM bill_tax_group WHERE bill_id = v_bill;
    RAISE EXCEPTION 'a tax group was deleted';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'a tax group was deleted' THEN RAISE; END IF;
  END;
  BEGIN
    UPDATE bill_line SET quantity = quantity + 1 WHERE bill_id = v_bill;
    RAISE EXCEPTION 'a bill line was edited';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'a bill line was edited' THEN RAISE; END IF;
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
