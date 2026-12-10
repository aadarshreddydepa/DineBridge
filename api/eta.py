"""When will each order line be ready? One estimate from the outlet's current kitchen load.

expected_ready_at = max(now + ceil(units_through / parallelism) * unit_minutes,
                        released_at + the item's own minimum estimate)

released_at is when the kitchen could first see the order: greatest(placed_at, the visit's
confirmed_at). An order held for a table that staff accepted late is not treated as overdue.
A held order (its visit is PENDING) is outside the queue: it adds no load and has no estimate.

units_through counts the queued and preparing units of this line and of every line before it in
the kitchen's queue. Once a line has nothing queued or preparing, the estimate is frozen at its
recorded ready_at (None if it was cancelled before anything was ready).
"""
from api.db import all_rows

DEFAULT_PARALLELISM = 3   # units the kitchen prepares at the same time
DEFAULT_UNIT_MINUTES = 8  # minutes one unit takes once started

# Same order as staff.kitchen_queue. ol.id makes the order total, so the window has no peers.
ESTIMATES = """
WITH pace AS (
  SELECT coalesce(kitchen_parallelism, %s) AS parallelism,
         coalesce(avg_unit_minutes, %s) AS unit_minutes
  FROM outlet WHERE id = %s
), queue AS (
  SELECT ol.id AS line_id, greatest(o.placed_at, dv.confirmed_at) AS released_at, ol.ready_at,
         ol.estimate_min_minutes_snapshot AS floor_minutes,
         ol.queued_qty + ol.preparing_qty AS units,
         sum(ol.queued_qty + ol.preparing_qty)
           OVER (ORDER BY greatest(o.placed_at, dv.confirmed_at), o.placed_at, o.id, ol.created_at, ol.id) AS units_through
  FROM order_line ol
  JOIN orders o ON o.id = ol.order_id
  JOIN dining_visit dv ON dv.id = o.visit_id
  WHERE o.outlet_id = %s AND dv.status IN ('OPEN', 'CHECKOUT')
)
SELECT q.line_id,
       CASE WHEN q.units = 0 THEN q.ready_at
            ELSE greatest(
              now() + make_interval(mins => (ceil(q.units_through::numeric / p.parallelism) * p.unit_minutes)::int),
              q.released_at + make_interval(mins => q.floor_minutes))
       END AS expected_ready_at
FROM queue q CROSS JOIN pace p
"""


def line_estimates(outlet_id):
    """{line_id: expected_ready_at} for every line of the outlet's open visits."""
    rows = all_rows(ESTIMATES, [DEFAULT_PARALLELISM, DEFAULT_UNIT_MINUTES, outlet_id, outlet_id])
    return {row["line_id"]: row["expected_ready_at"] for row in rows}


def order_estimate(line_values):
    """An order is ready when its last line is. None when no line has an estimate."""
    known = [value for value in line_values if value is not None]
    return max(known) if known else None
