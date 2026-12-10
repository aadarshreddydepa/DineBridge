"""Reconcile attempts and refunds with the restricted app and outbox-worker roles."""
import logging
import threading
import signal

from django.conf import settings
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
                    self._work(pending, attempts.run_due, stop)
                    self._work(refunds.due(worker), refunds.process, stop)
            except psycopg.Error as exc:
                log.error("Payment job could not enumerate work (%s)", type(exc).__name__)
                if once:
                    raise CommandError("Payment job could not enumerate work.") from None
            if once:
                break
            stop.wait(15)

    def _work(self, work, action, stop):
        for tenant_id, identifier in work:
            if stop.is_set():
                return
            try:
                TenantContext.set(tenant_id=tenant_id)
                action(identifier)
            except Exception as exc:
                log.error("Payment reconciliation failed (%s)", type(exc).__name__)
            finally:
                connections["default"].close()
