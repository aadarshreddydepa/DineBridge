BEGIN;

-- Who carries ready food to a table. At most one active task per visit; what it contains is
-- "every unit of the visit now in order_line.ready_qty", so the buckets stay the only record of
-- where food is (api/dispatch.py::sync_delivery).
CREATE TABLE delivery_task (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  visit_id uuid NOT NULL,
  status text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','ACKNOWLEDGED','DONE','CANCELLED')),
  assigned_to_id uuid,
  assigned_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  assigned_at timestamptz,
  acknowledged_at timestamptz,
  closed_at timestamptz,
  closed_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, outlet_id, id),
  CONSTRAINT delivery_task_assigned_check CHECK ((assigned_to_id IS NULL) = (assigned_at IS NULL)),
  CONSTRAINT delivery_task_state_check CHECK (
    (status = 'OPEN' AND acknowledged_at IS NULL AND closed_at IS NULL AND closed_by_id IS NULL) OR
    (status = 'ACKNOWLEDGED' AND assigned_to_id IS NOT NULL AND acknowledged_at IS NOT NULL
       AND closed_at IS NULL AND closed_by_id IS NULL) OR
    (status IN ('DONE','CANCELLED') AND closed_at IS NOT NULL AND closed_by_id IS NOT NULL)),
  FOREIGN KEY (tenant_id, outlet_id, visit_id) REFERENCES dining_visit(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  CONSTRAINT delivery_task_assignee_fkey FOREIGN KEY (tenant_id, outlet_id, assigned_to_id)
    REFERENCES floor_duty(tenant_id, outlet_id, user_id) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX delivery_task_active_visit_uq ON delivery_task(visit_id)
  WHERE status IN ('OPEN','ACKNOWLEDGED');
CREATE INDEX delivery_task_outlet_active_idx ON delivery_task(outlet_id, created_at)
  WHERE status IN ('OPEN','ACKNOWLEDGED');
CREATE INDEX delivery_task_assignee_idx ON delivery_task(assigned_to_id)
  WHERE status IN ('OPEN','ACKNOWLEDGED');

-- Staff only, for reading too: no guest route shows who carries the food.
ALTER TABLE delivery_task ENABLE ROW LEVEL SECURITY;
CREATE POLICY staff_only ON delivery_task
  USING (tenant_id = app_tenant() AND app_staff_in_tenant())
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
-- Migration 008 grants the API role full DML on every new table. Tasks are closed, never deleted.
REVOKE DELETE ON delivery_task FROM dinebridge_app;

-- Every kind from migration 008, plus 'delivery'. CREATE OR REPLACE keeps the grants from 008
-- (EXECUTE for dinebridge_app only).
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
    ELSE RAISE EXCEPTION 'unknown entity kind %', p_kind;
  END CASE;
END $$;

-- Food already standing at the pass when this is deployed gets a task, unassigned.
INSERT INTO delivery_task(tenant_id, outlet_id, visit_id)
SELECT dv.tenant_id, dv.outlet_id, dv.id
FROM dining_visit dv
WHERE dv.status IN ('OPEN','CHECKOUT')
  AND EXISTS (SELECT 1 FROM order_line ol JOIN orders o ON o.id = ol.order_id
              WHERE o.visit_id = dv.id AND ol.ready_qty > 0);

INSERT INTO schema_migration(version) VALUES ('018_delivery_task');
COMMIT;
