"""Outbox delivery: claim pending outbox_entry rows in event order and publish each event to the
Redis channel of its outlet.

Runs as dinebridge_worker on its own psycopg connection (settings.WORKER_DATABASE), never on
Django's connection. Delivery is at-least-once and ordered per outlet; consumers ignore any event
whose id is not greater than the last one they handled.
"""
import json
import logging
import time

import psycopg
from django.conf import settings
from psycopg.rows import dict_row

logger = logging.getLogger(__name__)

NOTIFY_CHANNEL = "dinebridge_outbox"
BATCH = 100
POLL_SECONDS = 5
MAX_BACKOFF_SECONDS = 30
ADVISORY_LOCK = 20261130  # one active worker per database; a second instance stands by
LOCK_TIMEOUT_MS = 5000    # longest a pass waits for a row someone else has locked
STUCK_ATTEMPTS = 20       # failed publishes of one event (roughly nine minutes) before it is an ERROR

# The NOT EXISTS clause keeps per-outlet order across retries: while an earlier event of an outlet
# is waiting for its next attempt, later events of that outlet are not claimed.
# No SKIP LOCKED: skipping a row that something else has locked would publish that outlet's later
# events first, and consumers would then drop the skipped one as older than their cursor. The
# advisory lock already leaves one worker, so there is nobody to share the queue with.
CLAIM = """
SELECT o.id, o.event_id, o.attempts, e.outlet_id, e.visit_id, e.event_type, e.payload
FROM outbox_entry o JOIN domain_event e ON e.id = o.event_id
WHERE o.processed_at IS NULL AND o.next_attempt_at <= now()
  AND NOT EXISTS (
    SELECT 1 FROM outbox_entry p JOIN domain_event pe ON pe.id = p.event_id
    WHERE pe.outlet_id = e.outlet_id AND p.processed_at IS NULL
      AND p.event_id < o.event_id AND p.next_attempt_at > now())
ORDER BY o.event_id
LIMIT %s
FOR UPDATE OF o
"""


def connect():
    return psycopg.connect(autocommit=True, row_factory=dict_row, **settings.WORKER_DATABASE)


def channel(outlet_id):
    return f"outlet:{outlet_id}"


def message(row):
    return json.dumps({"id": row["event_id"], "type": row["event_type"],
                       "visit_id": str(row["visit_id"]) if row["visit_id"] else None,
                       "payload": row["payload"]}, separators=(",", ":"))


def backoff_seconds(attempts):
    """Wait after the attempts-th failure: 2, 4, 8, 16, then 30 seconds."""
    return min(MAX_BACKOFF_SECONDS, 2 ** min(attempts, 6))


def deliver_batch(conn, publish, limit=BATCH):
    """Publish up to limit due events in one transaction. Returns (delivered, failed).

    publish(channel, message) raises on failure. A failure stops the batch: the cause is Redis,
    not the message, so trying the rest would only burn attempts. failed is 0 or 1. A pass that
    cannot lock its rows within LOCK_TIMEOUT_MS publishes nothing and also counts as failed.
    """
    try:
        return _deliver(conn, publish, limit)
    except psycopg.errors.LockNotAvailable:
        logger.warning("outbox: pending rows are locked by another session; retrying")
        return 0, 1


def _deliver(conn, publish, limit):
    with conn.transaction():
        conn.execute("SELECT set_config('lock_timeout', %s, true)", [str(LOCK_TIMEOUT_MS)])
        rows = conn.execute(CLAIM, [limit]).fetchall()
        delivered, failure = [], None
        for row in rows:
            try:
                publish(channel(row["outlet_id"]), message(row))
            except Exception as exc:
                failure = (row, exc)
                break
            delivered.append(row["id"])
        if delivered:
            conn.execute(
                """UPDATE outbox_entry SET processed_at = now(), attempts = attempts + 1, last_error = NULL
                   WHERE id = ANY(%s)""", [delivered])
        if failure:
            row, exc = failure
            attempts = row["attempts"] + 1
            conn.execute(
                """UPDATE outbox_entry SET attempts = %s, last_error = %s,
                          next_attempt_at = now() + make_interval(secs => %s)
                   WHERE id = %s""",
                [attempts, f"{type(exc).__name__}: {exc}"[:500], backoff_seconds(attempts), row["id"]])
            logger.warning("outbox: publish failed", extra={"event_id": row["event_id"], "attempts": attempts})
            if attempts == STUCK_ATTEMPTS:  # exactly once per row: attempts only ever goes up by one
                logger.error("outbox: event still undelivered after %s attempts; outlet %s is stuck behind it",
                             attempts, row["outlet_id"],
                             extra={"event_id": row["event_id"], "attempts": attempts})
    return len(delivered), 1 if failure else 0


def run(publish, should_stop, *, connect=connect, poll_seconds=POLL_SECONDS, alive=lambda: None):
    """Deliver until should_stop() is true. Wakes on NOTIFY, and every poll_seconds regardless."""
    while not should_stop():
        try:
            with connect() as conn:
                locked = conn.execute("SELECT pg_try_advisory_lock(%s) AS locked", [ADVISORY_LOCK]).fetchone()
                if not locked["locked"]:
                    logger.info("outbox: another worker is active; standing by")
                    alive()
                    time.sleep(poll_seconds)
                    continue
                conn.execute(f"LISTEN {NOTIFY_CHANNEL}")
                logger.info("outbox: delivering")
                while not should_stop():
                    alive()
                    delivered, failed = deliver_batch(conn, publish)
                    if delivered == BATCH:
                        continue  # a full batch: more may be waiting
                    for _ in conn.notifies(timeout=1 if failed else poll_seconds, stop_after=1):
                        pass
        except psycopg.Error:
            logger.exception("outbox: database error; reconnecting")
            time.sleep(min(poll_seconds, 2))
