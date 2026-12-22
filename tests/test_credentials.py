from urllib.parse import parse_qs, urlsplit

import pytest

from django.test import Client

from api.security.context import TenantContext
from api.security.credentials import CredentialService
from tests.factory import PASSWORD, login, make_staff, post

NEW_PASSWORD = "New!9key"


@pytest.mark.parametrize("weak", ["Abc!123", "abc!1234", "ABC!1234", "Abc!abcd", "Abcd1234", "Abc 1234"])
def test_staff_password_requirements(weak):
    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError):
        validate_password(weak)


def _token(url):
    return parse_qs(urlsplit(url).query)["token"][0]


def test_setup_link_sets_a_password_exactly_once(client, alpha):
    user_id, _ = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    TenantContext.set(tenant_id=alpha.tenant_id, staff_id=alpha.owner_id)
    token = _token(CredentialService.issue(user_id, "SETUP", alpha.owner_id))
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]

    weak = post(client, "/api/v1/staff/password/setup", {"token": token, "password": "short"}, csrf)
    assert weak.status_code == 422 and weak.json()["code"] == "WEAK_PASSWORD"
    done = post(client, "/api/v1/staff/password/setup", {"token": token, "password": NEW_PASSWORD}, csrf)
    assert done.status_code == 200, done.content
    again = post(client, "/api/v1/staff/password/setup", {"token": token, "password": NEW_PASSWORD}, csrf)
    assert again.status_code == 410 and again.json()["code"] == "LINK_INVALID"
    login(client, "waiter@alpha.invalid", NEW_PASSWORD)


def test_a_newer_link_invalidates_the_older_one(client, alpha):
    TenantContext.set(tenant_id=alpha.tenant_id, staff_id=alpha.owner_id)
    old = _token(CredentialService.issue(alpha.owner_id, "RESET"))
    CredentialService.issue(alpha.owner_id, "RESET")
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    assert post(client, "/api/v1/staff/password/setup", {"token": old, "password": NEW_PASSWORD}, csrf).status_code == 410


def test_changing_password_signs_out_every_device(alpha):
    laptop, phone = Client(), Client()
    csrf = login(laptop, alpha.owner_email)
    login(phone, alpha.owner_email)
    wrong = post(laptop, "/api/v1/staff/password/change", {"current": "not-it", "new": NEW_PASSWORD}, csrf)
    assert wrong.status_code == 403
    weak = post(laptop, "/api/v1/staff/password/change", {"current": PASSWORD, "new": "lowercase!1"}, csrf)
    assert weak.status_code == 422 and weak.json()["code"] == "WEAK_PASSWORD"
    changed = post(laptop, "/api/v1/staff/password/change", {"current": PASSWORD, "new": NEW_PASSWORD}, csrf)
    assert changed.status_code == 200, changed.content
    assert phone.get("/api/v1/staff/me").status_code == 401
    assert laptop.get("/api/v1/staff/me").status_code == 401
    login(phone, alpha.owner_email, NEW_PASSWORD)


def test_list_sessions_and_sign_out_everywhere(alpha):
    laptop, phone = Client(), Client()
    login(laptop, alpha.owner_email)
    login(phone, alpha.owner_email)
    assert len(laptop.get("/api/v1/staff/sessions").json()["sessions"]) == 2
    assert laptop.delete("/api/v1/staff/sessions").status_code == 200
    assert phone.get("/api/v1/staff/me").status_code == 401


def test_password_change_attempts_are_limited(alpha, frozen_limit_clock):
    """A stolen session must not be able to guess the current password quickly."""
    client = Client()
    csrf = login(client, alpha.owner_email)
    body = {"current": "not-the-password", "new": NEW_PASSWORD}
    for _ in range(10):
        assert post(client, "/api/v1/staff/password/change", body, csrf).status_code == 403
    limited = post(client, "/api/v1/staff/password/change", body, csrf)
    assert limited.status_code == 429 and limited.json()["code"] == "RATE_LIMITED", limited.content


def test_changing_password_voids_an_outstanding_reset_link(client, alpha):
    """A link a manager issued earlier must not undo the password the person has just chosen."""
    TenantContext.set(tenant_id=alpha.tenant_id, staff_id=alpha.owner_id)
    token = _token(CredentialService.issue(alpha.owner_id, "RESET"))
    csrf = login(client, alpha.owner_email)
    changed = post(client, "/api/v1/staff/password/change", {"current": PASSWORD, "new": NEW_PASSWORD}, csrf)
    assert changed.status_code == 200, changed.content
    stale = post(client, "/api/v1/staff/password/setup", {"token": token, "password": "Another-long-passphrase9"}, csrf)
    assert stale.status_code == 410 and stale.json()["code"] == "LINK_INVALID", stale.content
    login(Client(), alpha.owner_email, NEW_PASSWORD)
