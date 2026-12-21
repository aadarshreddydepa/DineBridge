-- index-concurrently: service_request_waiter_acknowledged_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS service_request_waiter_acknowledged_idx
    ON public.service_request(outlet_id, acknowledged_at) WHERE kind = 'WAITER' AND acknowledged_at IS NOT NULL;
