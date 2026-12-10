#!/usr/bin/env python3
import os
import sys


if __name__ == "__main__":
    # Management commands run as the owner; a dev server should exercise RLS like the real API.
    # The outbox worker has its own least-privilege role and must never hold the owner connection.
    if sys.argv[1:2] not in (["runserver"], ["run_outbox"], ["run_payment_jobs"]):
        os.environ.setdefault("DINEBRIDGE_DB_OWNER", "1")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "dinebridge.settings")
    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)
