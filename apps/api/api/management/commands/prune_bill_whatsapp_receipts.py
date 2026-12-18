"""Erase aged recipient fingerprints and flag interrupted WhatsApp receipts."""
from django.core.management.base import BaseCommand

from api.db import execute


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args, **options):
        uncertain = execute("""UPDATE bill_whatsapp_receipt SET status = 'UNCERTAIN', finished_at = now()
                               WHERE status = 'SENDING' AND created_at < now() - interval '15 minutes'""")
        erased = execute("""UPDATE bill_whatsapp_receipt SET recipient_hash = NULL
                            WHERE recipient_hash IS NOT NULL AND created_at < now() - interval '30 days'""")
        self.stdout.write(f"Flagged {uncertain} interrupted sends and erased {erased} recipient fingerprints.")
