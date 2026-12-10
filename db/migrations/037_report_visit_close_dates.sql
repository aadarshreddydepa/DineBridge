-- index-concurrently: dining_visit_outlet_closed_at_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS dining_visit_outlet_closed_at_idx
    ON public.dining_visit(outlet_id, closed_at) WHERE status IN ('CLOSED', 'VOID');
