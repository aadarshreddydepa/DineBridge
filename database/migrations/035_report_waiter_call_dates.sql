-- index-concurrently: service_request_waiter_requested_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS service_request_waiter_requested_idx
    ON public.service_request(outlet_id, requested_at) WHERE kind = 'WAITER';
