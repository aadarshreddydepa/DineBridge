-- index-concurrently: bill_outlet_voided_at_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS bill_outlet_voided_at_idx
    ON public.bill(outlet_id, voided_at) WHERE status = 'VOID';
