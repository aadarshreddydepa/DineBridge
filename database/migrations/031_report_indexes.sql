-- index-concurrently: line_progress_event_outlet_time_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS line_progress_event_outlet_time_idx
    ON public.line_progress_event(outlet_id, occurred_at);
