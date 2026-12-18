"""Reconcile attempts and refunds with the restricted app and outbox-worker roles."""
from concurrent.futures import ThreadPoolExecutor
import logging
import signal
import threading

from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.db import connections
import psycopg

from api.db import one
from api.gateway import attempts, refunds
from api.security.context import TenantContext

log = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Reconcile Razorpay attempts and refunds (with --once for a single pass)"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *, once, **options):
        role = one("SELECT current_user AS role")
        if role["role"] != "dinebridge_app":
            raise CommandError("Payment jobs must use the restricted dinebridge_app database connection.")
        stop = threading.Event()
        for number in (signal.SIGINT, signal.SIGTERM):
            signal.signal(number, lambda *_: stop.set())
        while not stop.is_set():
            try:
                with psycopg.connect(**settings.WORKER_DATABASE, autocommit=True) as worker:
                    pending = worker.execute("SELECT tenant_id, attempt_id FROM due_payment_attempts(%s)", [50]).fetchall()
                    returns = refunds.due(worker)
                    jobs = [(attempts.run_due, item) for item in pending] + [(refunds.process, item) for item in returns]
                    with ThreadPoolExecutor(max_workers=4) as pool:
                        outcomes = [pool.submit(self._work, item, action, stop) for action, item in jobs]
                        failures = sum(task.result() is False for task in outcomes)
                    level = worker.execute("SELECT payment_queue_health()").fetchone()[0]
                    if failures and level == "ok":
                        level = "degraded"
                    if settings.REDIS_URL and not stop.is_set():
                        try:
                            cache.set("payment-jobs:health", level, 120)
                        except Exception:
                            log.warning("Could not publish payment worker status")
            except psycopg.Error as exc:
                log.error("Payment job could not enumerate work (%s)", type(exc).__name__)
                if once:
                    raise CommandError("Payment job could not enumerate work.") from None
            if once:
                break
            stop.wait(15)

    def _work(self, item, action, stop):
        if stop.is_set():
            return
        tenant_id, identifier = item
        try:
            TenantContext.set(tenant_id=tenant_id)
            action(identifier)
            return True
        except Exception as exc:
            log.error("Payment reconciliation failed (%s)", type(exc).__name__)
            return False
        finally:
            connections["default"].close()
