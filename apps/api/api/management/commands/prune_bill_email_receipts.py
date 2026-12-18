"""Remove aged recipient fingerprints and flag sends interrupted before a result."""
from django.core.management.base import BaseCommand

from api.db import execute


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args, **options):
        unknown = execute("""UPDATE bill_email_receipt SET status = 'UNCERTAIN', finished_at = now()
                             WHERE status = 'SENDING' AND created_at < now() - interval '15 minutes'""")
        erased = execute("""UPDATE bill_email_receipt SET recipient_hash = NULL
                            WHERE recipient_hash IS NOT NULL AND created_at < now() - interval '30 days'""")
        self.stdout.write(f"Flagged {unknown} interrupted sends and erased {erased} recipient fingerprints.")
