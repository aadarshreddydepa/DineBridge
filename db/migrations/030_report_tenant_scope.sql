BEGIN;

CREATE OR REPLACE FUNCTION resolve_entity(p_kind text, p_id uuid)
RETURNS TABLE(tenant_id uuid, outlet_id uuid, brand_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  CASE p_kind
    WHEN 'tenant' THEN RETURN QUERY SELECT e.id, NULL::uuid, NULL::uuid FROM tenant e WHERE e.id = p_id;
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

INSERT INTO schema_migration(version) VALUES ('030_report_tenant_scope');
COMMIT;
