"""Copy locally stored menu photos to the S3 bucket. Run once, before MEDIA_STORAGE becomes s3."""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from api.db import all_rows
from api.storage import LocalStorage, s3_storage


class Command(BaseCommand):
    help = "Copy uploaded photos from MEDIA_ROOT to the S3 bucket (safe to run again)"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report what would be copied")

    def handle(self, *args, **options):
        if not settings.S3_BUCKET:
            raise CommandError("Set S3_BUCKET (and credentials) first.")
        local, bucket = LocalStorage(), s3_storage()
        rows = all_rows("""SELECT DISTINCT storage_key, mime_type FROM media_asset
                           WHERE starts_with(storage_key, 'uploaded/') ORDER BY storage_key""")
        copied = present = missing = 0
        for row in rows:
            key = row["storage_key"]
            if bucket.exists(key):
                present += 1
            elif not local.exists(key):
                missing += 1
                self.stderr.write(f"in neither place: {key}")
            else:
                if not options["dry_run"]:
                    bucket.save(key, (settings.MEDIA_ROOT / key).read_bytes(), row["mime_type"])
                copied += 1
        verb = "would be copied" if options["dry_run"] else "copied"
        self.stdout.write(f"{len(rows)} photos: {copied} {verb}, {present} already in the bucket, {missing} missing")
        if missing:
            raise CommandError(f"{missing} photos are in the database but in neither place.")
