"""Refresh closed business-day activity snapshots. Run via the existing ops service."""
from datetime import date
from uuid import UUID

import psycopg
from django.core.management.base import BaseCommand, CommandError
from psycopg.rows import dict_row

from api import report_rollups
from database.migrate import connection_options


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--outlet", type=UUID)
        parser.add_argument("--from", dest="start", type=date.fromisoformat)
        parser.add_argument("--to", dest="end", type=date.fromisoformat)
        parser.add_argument("--limit", type=int, default=200)
        parser.add_argument("--force", action="store_true")

    def handle(self, *, outlet, start, end, limit, force, **options):
        if start and end and end < start:
            raise CommandError("--to must be on or after --from.")
        if not 1 <= limit <= 10_000:
            raise CommandError("--limit must be between 1 and 10000.")

        with psycopg.connect(autocommit=True, row_factory=dict_row, **connection_options()) as connection:
            days = report_rollups.candidates(connection, outlet, start, end, limit, force)
            updated = sum(report_rollups.refresh_day(connection, row["outlet_id"], row["business_date"], force=force)
                          for row in days)
        self.stdout.write(f"Refreshed {updated} of {len(days)} selected business dates.")
