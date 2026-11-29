import uuid

from django.test import override_settings

from api.table_qr import table_qr_token


def test_qr_tokens_use_the_dedicated_key():
    table_id, nonce = uuid.uuid4(), b"n" * 32
    with override_settings(SECRET_KEY="django-secret", QR_SIGNING_KEY="qr-key"):
        original = table_qr_token(table_id, nonce)
    with override_settings(SECRET_KEY="rotated-django-secret", QR_SIGNING_KEY="qr-key"):
        assert table_qr_token(table_id, nonce) == original
    with override_settings(SECRET_KEY="django-secret", QR_SIGNING_KEY="other-qr-key"):
        assert table_qr_token(table_id, nonce) != original


def test_responses_forbid_framing(client):
    assert client.get("/healthz")["X-Frame-Options"] == "DENY"
