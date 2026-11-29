import logging
import uuid
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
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


def test_health_is_ok_as_the_restricted_role(client):
    with override_settings(DEBUG=False, ALLOW_OWNER_DB_ROLE=False):
        response = client.get("/healthz")
    assert response.status_code == 200 and response.json() == {"status": "ok"}


def test_health_refuses_a_role_that_bypasses_row_level_security(client, caplog):
    """APP_DB_USER left empty: the API would run as the table owner with RLS bypassed."""
    override_warning = ("API is connected as a database role that bypasses row-level security; "
                        "ALLOW_OWNER_DB_ROLE is set")

    def warnings():
        found = [r for r in caplog.records if r.name == "api.views" and r.getMessage() == override_warning]
        assert all(r.levelno == logging.WARNING for r in found)
        return len(found)

    caplog.set_level(logging.WARNING, logger="api.views")
    with patch("api.views.one", return_value={"unrestricted": True}):
        with override_settings(DEBUG=False, ALLOW_OWNER_DB_ROLE=False):
            refused = client.get("/healthz")
        assert warnings() == 0
        with override_settings(DEBUG=False, ALLOW_OWNER_DB_ROLE=True):
            allowed = client.get("/healthz")
            assert warnings() == 1
            client.get("/healthz")
            assert warnings() == 2  # every time, not once per process
        with override_settings(DEBUG=True, ALLOW_OWNER_DB_ROLE=False):
            debug = client.get("/healthz")
        assert warnings() == 2
    with override_settings(DEBUG=False, ALLOW_OWNER_DB_ROLE=True):
        client.get("/healthz")  # the restricted role with the flag left behind: nothing to warn about
    assert warnings() == 2
    assert refused.status_code == 503 and refused.json() == {"status": "unsafe_database_role"}
    assert allowed.status_code == 200 and allowed.json() == {"status": "ok"}
    assert debug.status_code == 200


def test_the_api_keeps_no_database_connection_after_a_request():
    """Under ASGI a connection kept after its request is never used again and is closed only by the
    garbage collector: the browser suite ran PostgreSQL out of connections with CONN_MAX_AGE=60."""
    from django.conf import settings
    from dinebridge import settings as project_settings
    assert settings.DATABASES["default"]["CONN_MAX_AGE"] == 0
    assert project_settings.DB_CONN_MAX_AGE == 0  # what a DATABASE_URL is parsed with as well


@pytest.mark.parametrize("command", ["seed_e2e_tenant", "seed_local_demo"])
def test_seed_commands_refuse_to_run_outside_debug(settings, command):
    """Both create a restaurant and staff accounts; neither may ever touch a production database.
    The refusal comes before any query: this test has no database access to give them."""
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DJANGO_DEBUG=0"):
        call_command(command)


def test_seeding_the_browser_suite_must_be_asked_for_by_name(settings, monkeypatch):
    """DEBUG alone is not enough: the command runs as the database owner and prints working credentials."""
    settings.DEBUG = True
    monkeypatch.delenv("E2E_SEED", raising=False)
    with pytest.raises(CommandError, match="E2E_SEED=1"):
        call_command("seed_e2e_tenant")


@pytest.mark.parametrize("host", ["db.example.com", "10.0.0.7", "postgres"])
def test_seeding_the_browser_suite_refuses_a_database_that_is_not_local(settings, monkeypatch, host):
    """Both refusals come before any query: these tests have no database access to give the command."""
    settings.DEBUG = True
    monkeypatch.setenv("E2E_SEED", "1")
    monkeypatch.delenv("E2E_SEED_REMOTE", raising=False)
    monkeypatch.setitem(settings.DATABASES["default"], "HOST", host)
    with pytest.raises(CommandError, match="E2E_SEED_REMOTE=1"):
        call_command("seed_e2e_tenant")


@pytest.mark.parametrize("host,local", [
    ("127.0.0.1", True), ("localhost", True), ("::1", True), ("db", True), ("/var/run/postgresql", True), ("", True),
    ("db.example.com", False), ("10.0.0.7", False), ("localhost.example.com", False),
])
def test_which_database_hosts_count_as_local_for_seeding(host, local):
    from api.management.commands.seed_e2e_tenant import is_local_host
    assert is_local_host(host) is local
