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
CREATE CONSTRAINT TRIGGER bill_consistent AFTER INSERT OR UPDATE ON bill
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION bill_consistency_trigger('id');
CREATE CONSTRAINT TRIGGER payment_consistent AFTER INSERT ON payment
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION bill_consistency_trigger('bill_id');
CREATE CONSTRAINT TRIGGER credit_note_consistent AFTER INSERT ON credit_note
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION bill_consistency_trigger('bill_id');
-- bill_line, bill_tax_group and bill_adjustment rows can only be written in the transaction that
-- inserts their bill (bill_child_guard), but the bill's own trigger is not enough for them: that
-- transaction can run its deferred checks early (SET CONSTRAINTS ALL IMMEDIATE) and write a child
-- row afterwards, when the bill's check has been used up. So every child row queues the check too.
-- It runs once per row, on purpose: running it once per bill would need a marker kept by the
-- session ("this bill was checked"), and whoever can write the row can forge the marker. Measured
-- on a bill of 40 lines, 2 tax groups and 4 adjustments: one check takes about 1 ms, all 47 at
-- commit about 27 ms, next to about 35 ms for inserting the rows.
CREATE CONSTRAINT TRIGGER bill_line_consistent AFTER INSERT ON bill_line
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION bill_consistency_trigger('bill_id');
CREATE CONSTRAINT TRIGGER bill_tax_group_consistent AFTER INSERT ON bill_tax_group
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION bill_consistency_trigger('bill_id');
CREATE CONSTRAINT TRIGGER bill_adjustment_consistent AFTER INSERT ON bill_adjustment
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
