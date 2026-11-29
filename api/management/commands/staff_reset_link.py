"""Print a one-hour password reset link for any staff account. Runs as the database owner."""
from django.core.management.base import BaseCommand, CommandError

from api.db import one
from api.security.credentials import CredentialService


class Command(BaseCommand):
    help = "Issue a password reset link for a staff account"

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)

    def handle(self, *args, **options):
        user = one("SELECT id FROM staff_user WHERE lower(email) = %s AND is_active",
                   [options["email"].strip().lower()])
        if not user:
            raise CommandError("No active staff account has that email.")
        self.stdout.write(CredentialService.issue(user["id"], "RESET"))
