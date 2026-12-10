"""Where uploaded menu photos live. MEDIA_STORAGE selects local disk or an S3-compatible bucket.

Both classes offer save(key, content, content_type), delete(key), exists(key), read(key) and url(key),
and raise StorageError when the store cannot be reached.
"""
from functools import lru_cache
from urllib.parse import quote

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings


class StorageError(Exception):
    """The file could not be stored, checked, read or removed."""


class LocalStorage:
    """Files under MEDIA_ROOT, served at /uploads/ (Caddy in production, Django in DEBUG)."""

    def save(self, key, content, content_type):
        path = settings.MEDIA_ROOT / key
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as file:
                file.write(content)
        except OSError as exc:
            raise StorageError(str(exc)) from exc

    def delete(self, key):
        try:
            (settings.MEDIA_ROOT / key).unlink(missing_ok=True)
        except OSError as exc:
            raise StorageError(str(exc)) from exc

    def exists(self, key):
        return (settings.MEDIA_ROOT / key).is_file()

    def read(self, key):
        try:
            return (settings.MEDIA_ROOT / key).read_bytes()
        except OSError as exc:
            raise StorageError(str(exc)) from exc

    def url(self, key):
        return f"/uploads/{quote(key, safe='/')}"


class S3Storage:
    """Objects in one bucket, read publicly through public_base_url (the bucket or a CDN)."""

    def __init__(self, bucket, public_base_url, client):
        self.bucket, self.public_base_url, self.client = bucket, public_base_url.rstrip("/"), client

    def save(self, key, content, content_type):
        try:
            # Keys contain a random name and are never rewritten, so browsers may cache for good.
            self.client.put_object(Bucket=self.bucket, Key=key, Body=content, ContentType=content_type,
                                   CacheControl="public, max-age=31536000, immutable")
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(str(exc)) from exc

    def delete(self, key):
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(str(exc)) from exc

    def exists(self, key):
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return False
            raise StorageError(str(exc)) from exc
        except BotoCoreError as exc:
            raise StorageError(str(exc)) from exc
        return True

    def read(self, key):
        try:
            return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(str(exc)) from exc

    def url(self, key):
        return f"{self.public_base_url}/{quote(key, safe='/')}"


@lru_cache(maxsize=1)
def _s3_client():
    import boto3
    from botocore.config import Config

    # Uploads happen inside a request that holds a row lock: fail fast instead of hanging.
    return boto3.client(
        "s3",
        region_name=settings.S3_REGION or None,
        endpoint_url=settings.S3_ENDPOINT_URL or None,
        aws_access_key_id=settings.S3_ACCESS_KEY_ID or None,
        aws_secret_access_key=settings.S3_SECRET_ACCESS_KEY or None,
        config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 2}),
    )


def s3_storage():
    return S3Storage(settings.S3_BUCKET, settings.MEDIA_PUBLIC_BASE_URL, _s3_client())


def get_storage():
    return s3_storage() if settings.MEDIA_STORAGE == "s3" else LocalStorage()
