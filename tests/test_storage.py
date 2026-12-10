"""Photo storage: local disk, an S3-compatible bucket (faked), the upload route, the copy command."""
import io
from unittest.mock import patch as mock_patch

import pytest
from botocore.exceptions import ClientError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from PIL import Image

from api import catalog, storage
from api.db import execute, one
from tests.factory import login, set_ctx

S3 = {"MEDIA_STORAGE": "s3", "S3_BUCKET": "photos", "MEDIA_PUBLIC_BASE_URL": "https://cdn.example.test"}
CACHE = "public, max-age=31536000, immutable"


class FakeS3:
    """The four boto3 client calls S3Storage makes."""

    def __init__(self, fail=False):
        self.objects, self.fail = {}, fail

    def put_object(self, **kwargs):
        if self.fail:
            raise ClientError({"Error": {"Code": "500", "Message": "boom"}}, "PutObject")
        self.objects[kwargs["Key"]] = kwargs

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
        return {}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "Not Found"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key]["Body"])}


def fake_bucket(fake):
    return mock_patch("api.storage._s3_client", return_value=fake)


def png():
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), "tomato").save(buffer, format="PNG")
    return SimpleUploadedFile("dish.png", buffer.getvalue(), content_type="image/png")


def test_local_storage_round_trip(tmp_path):
    with override_settings(MEDIA_ROOT=tmp_path):
        local = storage.LocalStorage()
        local.save("uploaded/t/a.webp", b"abc", "image/webp")
        assert (tmp_path / "uploaded/t/a.webp").read_bytes() == b"abc"
        assert local.exists("uploaded/t/a.webp") and not local.exists("uploaded/t/b.webp")
        assert local.url("uploaded/t/a b.webp") == "/uploads/uploaded/t/a%20b.webp"
        with pytest.raises(storage.StorageError):
            local.save("uploaded/t/a.webp", b"again", "image/webp")  # never overwrites
        local.delete("uploaded/t/a.webp")
        local.delete("uploaded/t/a.webp")  # deleting what is not there is not an error
        assert not local.exists("uploaded/t/a.webp")


def test_s3_storage_puts_cacheable_objects_and_builds_public_urls():
    fake = FakeS3()
    bucket = storage.S3Storage("photos", "https://cdn.example.test", fake)
    bucket.save("uploaded/t/a.webp", b"abc", "image/webp")
    assert fake.objects["uploaded/t/a.webp"] == {
        "Bucket": "photos", "Key": "uploaded/t/a.webp", "Body": b"abc",
        "ContentType": "image/webp", "CacheControl": CACHE}
    assert bucket.exists("uploaded/t/a.webp") and not bucket.exists("uploaded/t/missing.webp")
    assert bucket.url("uploaded/t/a b.webp") == "https://cdn.example.test/uploaded/t/a%20b.webp"
    bucket.delete("uploaded/t/a.webp")
    assert not bucket.exists("uploaded/t/a.webp")
    with pytest.raises(storage.StorageError):
        storage.S3Storage("photos", "https://cdn.example.test", FakeS3(fail=True)).save("k", b"x", "image/webp")


def test_storage_and_asset_urls_follow_the_setting():
    assert isinstance(storage.get_storage(), storage.LocalStorage)
    assert catalog._asset_url("uploaded/t/a.webp") == "/uploads/uploaded/t/a.webp"
    with override_settings(**S3), fake_bucket(FakeS3()):
        chosen = storage.get_storage()
        assert isinstance(chosen, storage.S3Storage) and chosen.bucket == "photos"
        assert catalog._asset_url("uploaded/t/a.webp") == "https://cdn.example.test/uploaded/t/a.webp"
    # Keys that were never uploads keep using ASSET_BASE_URL.
    with override_settings(ASSET_BASE_URL="https://assets.example.test"):
        assert catalog._asset_url("seed/logo.png") == "https://assets.example.test/seed/logo.png"
    assert catalog._asset_url(None) is None


def test_an_upload_goes_to_the_bucket_when_configured(client, alpha):
    csrf = login(client, alpha.owner_email)
    fake = FakeS3()
    with override_settings(**S3), fake_bucket(fake):
        response = client.post(f"/api/v1/staff/items/{alpha.item_id}/images", {"images": png()},
                               HTTP_X_CSRFTOKEN=csrf)
    assert response.status_code == 201, response.content
    (key,) = fake.objects
    assert key.startswith(f"uploaded/{alpha.tenant_id}/") and key.endswith(".webp")
    assert fake.objects[key]["ContentType"] == "image/webp"
    assert response.json()["images"][0]["url"] == f"https://cdn.example.test/{key}"


def test_a_storage_failure_is_a_503_and_leaves_no_rows(client, alpha):
    csrf = login(client, alpha.owner_email)
    with override_settings(**S3), fake_bucket(FakeS3(fail=True)):
        response = client.post(f"/api/v1/staff/items/{alpha.item_id}/images", {"images": png()},
                               HTTP_X_CSRFTOKEN=csrf)
    assert response.status_code == 503 and response.json()["code"] == "PHOTO_STORAGE_UNAVAILABLE"
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM media_asset")["n"] == 0


def test_copy_media_to_bucket_copies_once_and_reports_what_is_missing(alpha, tmp_path):
    # In production the command runs as the owner and sees every tenant. Here it runs on the test
    # connection, so it sees the tenant in the context.
    present, lost = f"uploaded/{alpha.tenant_id}/photo.webp", f"uploaded/{alpha.tenant_id}/lost.webp"
    set_ctx(alpha.tenant_id)
    for key in (present, lost, "seed/logo.webp"):
        execute("""INSERT INTO media_asset(tenant_id, storage_key, mime_type, size_bytes, status)
                   VALUES (%s, %s, 'image/webp', 3, 'READY')""", [alpha.tenant_id, key])
    (tmp_path / present).parent.mkdir(parents=True)
    (tmp_path / present).write_bytes(b"abc")
    fake = FakeS3()
    overrides = {"MEDIA_ROOT": tmp_path, "S3_BUCKET": "photos", "MEDIA_PUBLIC_BASE_URL": "https://cdn.example.test"}
    with override_settings(**overrides), fake_bucket(fake):
        dry = io.StringIO()
        with pytest.raises(CommandError):
            call_command("copy_media_to_bucket", "--dry-run", stdout=dry, stderr=io.StringIO())
        assert fake.objects == {} and "1 would be copied" in dry.getvalue()

        with pytest.raises(CommandError):  # one key is in neither place
            call_command("copy_media_to_bucket", stdout=io.StringIO(), stderr=io.StringIO())
        assert list(fake.objects) == [present] and fake.objects[present]["Body"] == b"abc"

        execute("DELETE FROM media_asset WHERE storage_key = %s", [lost])
        again = io.StringIO()
        call_command("copy_media_to_bucket", stdout=again)
        assert "1 photos: 0 copied, 1 already in the bucket, 0 missing" in again.getvalue()

    with override_settings(S3_BUCKET=""), pytest.raises(CommandError):
        call_command("copy_media_to_bucket")


def test_both_stores_read_back_what_was_saved(tmp_path):
    with override_settings(MEDIA_ROOT=tmp_path):
        local = storage.LocalStorage()
        local.save("uploaded/t/logo.png", b"\x89PNG-bytes", "image/png")
        assert local.read("uploaded/t/logo.png") == b"\x89PNG-bytes"
    bucket = storage.S3Storage("photos", "https://cdn.example.test", FakeS3())
    bucket.save("uploaded/t/logo.webp", b"abc", "image/webp")
    assert bucket.read("uploaded/t/logo.webp") == b"abc"


def test_reading_a_missing_object_is_a_storage_error(tmp_path):
    with override_settings(MEDIA_ROOT=tmp_path), pytest.raises(storage.StorageError):
        storage.LocalStorage().read("uploaded/t/missing.png")
    with pytest.raises(storage.StorageError):
        storage.S3Storage("photos", "https://cdn.example.test", FakeS3()).read("uploaded/t/missing.webp")
