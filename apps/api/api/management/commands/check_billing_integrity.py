"""Check every bill: the SQL integrity report, each bill's content hash, and each bill's figures
recomputed with the arithmetic it was issued with. Runs as the database owner, through `ops`:

    docker compose run --rm ops python manage.py check_billing_integrity

Exit status 0: the books are sound. Anything else: do not ignore it (docs/deployment.md)."""
import logging

from django.core.management.base import BaseCommand, CommandError

from api.billing import integrity, service
from api.db import all_rows

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Verify bills, payments, credit notes, tips and number series; exit non-zero on any problem"

    def handle(self, *args, **options):
        failures = 0
        for row in all_rows("SELECT bill_id, check_name, expected, actual FROM billing_integrity_report()"):
            failures += 1
            # The log line names the check and the bill; the figures go to this terminal only.
            logger.critical("billing integrity: check %s failed for bill %s", row["check_name"], row["bill_id"])
            self.stderr.write(f"{row['check_name']} bill={row['bill_id']} expected={row['expected']} actual={row['actual']}")
        bills = all_rows("SELECT id, invoice_number FROM bill ORDER BY issued_at, id")
        for bill in bills:
            for problem in integrity.problems(service.load_bill(bill["id"])):
                failures += 1
                logger.critical("billing integrity: bill %s: %s", bill["id"], problem)
                self.stderr.write(f"{bill['invoice_number']} bill={bill['id']}: {problem}")
        if failures:
            raise CommandError(f"{failures} billing integrity problem(s) found")
        self.stdout.write(f"billing integrity: {len(bills)} bill(s) checked, no problems")
