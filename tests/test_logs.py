"""Structured logs, request ids, and what must never be logged."""
import json
import logging
import os
import subprocess
import sys
from secrets import token_urlsafe

from api import logs
from api.security import limits
from tests.factory import PASSWORD, login, post


def access_records(caplog):
    return [record for record in caplog.records if record.name == "dinebridge.access"]


def test_json_formatter_writes_one_object_with_context_and_extras():
    record = logging.LogRecord("api.test", logging.WARNING, __file__, 1, "hello %s", ("there",), None)
    record.order_id = "o-1"
    token = logs._context.set({"request_id": "req-12345678"})
    try:
        logs.bind(tenant_id="t-1", staff_id=None)
        line = logs.JsonFormatter().format(record)
    finally:
        logs._context.reset(token)
    entry = json.loads(line)
    assert "\n" not in line
    assert (entry["level"], entry["logger"], entry["msg"]) == ("WARNING", "api.test", "hello there")
    assert (entry["request_id"], entry["tenant_id"], entry["order_id"]) == ("req-12345678", "t-1", "o-1")
    assert "staff_id" not in entry and entry["ts"].endswith("+00:00")


def test_json_formatter_includes_the_traceback():
    try:
        raise ValueError("broken")
    except ValueError:
        record = logging.LogRecord("api.test", logging.ERROR, __file__, 1, "failed", (), sys.exc_info())
    entry = json.loads(logs.JsonFormatter().format(record))
    assert "ValueError: broken" in entry["exc"]


def test_bind_outside_a_request_does_nothing():
    logs.bind(tenant_id="t-1")
    assert logs._context.get() is None


def test_every_response_carries_a_request_id(client):
    generated = client.get("/healthz")["X-Request-ID"]
    assert len(generated) == 32 and int(generated, 16) >= 0
    assert client.get("/healthz", HTTP_X_REQUEST_ID="trace-abc-12345")["X-Request-ID"] == "trace-abc-12345"
    replaced = client.get("/healthz", HTTP_X_REQUEST_ID="bad id with spaces!")["X-Request-ID"]
    assert replaced != "bad id with spaces!" and len(replaced) == 32


def test_a_request_id_ending_in_a_newline_is_replaced(client):
    """`$` also matches before a trailing newline; the id is echoed in a header and written to logs."""
    assert logs._REQUEST_ID.fullmatch("trace-abc-12345") and not logs._REQUEST_ID.fullmatch("trace-abc-12345\n")
    replaced = client.get("/healthz", HTTP_X_REQUEST_ID="trace-abc-12345\n")["X-Request-ID"]
    assert len(replaced) == 32 and "\n" not in replaced


def test_the_access_line_names_the_route_and_never_the_qr_token(client, alpha, caplog):
    caplog.set_level(logging.INFO, logger="dinebridge.access")
    caplog.clear()
    assert client.get(f"/q/{alpha.qr_raw}").status_code == 302
    (record,) = access_records(caplog)
    assert (record.method, record.route, record.status) == ("GET", "q/<str:token>", 302)
    assert record.tenant_id == str(alpha.tenant_id) and len(record.request_id) == 32
    assert record.duration_ms >= 0
    assert alpha.qr_raw not in json.dumps(record.__dict__, default=str)
    assert alpha.qr_raw not in logs.JsonFormatter().format(record)


def test_the_access_line_carries_the_staff_member(client, alpha, caplog):
    login(client, alpha.owner_email)
    caplog.set_level(logging.INFO, logger="dinebridge.access")
    caplog.clear()  # the sign-in requests were logged too
    assert client.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tables").status_code == 200
    (record,) = access_records(caplog)
    assert record.route == "api/v1/staff/outlets/<uuid:outlet_id>/tables"
    assert (record.tenant_id, record.staff_id) == (str(alpha.tenant_id), str(alpha.owner_id))


def test_health_checks_are_quiet_and_unknown_paths_are_not_recorded(client, caplog):
    caplog.set_level(logging.INFO, logger="dinebridge.access")
    caplog.clear()
    client.get("/healthz")
    assert access_records(caplog) == []
    assert client.get("/no-such/secret-looking-path").status_code == 404
    (record,) = access_records(caplog)
    assert (record.route, record.status) == ("unmatched", 404)
    assert "secret-looking-path" not in json.dumps(record.__dict__, default=str)


def test_formatters_redact_the_token_in_djangos_own_request_warnings(client, caplog):
    """Django logs "Not Found: <path>" for every 4xx and 5xx response, with the real path."""
    token = "t0ken" * 8
    caplog.set_level(logging.WARNING, logger="django.request")
    caplog.clear()
    assert client.get(f"/q/{token}").status_code == 404
    warnings = [record for record in caplog.records if record.name == "django.request"]
    assert warnings and token in warnings[0].getMessage()  # the raw record does hold the path
    for record in caplog.records:
        assert token not in logs.JsonFormatter().format(record)
        assert token not in logs.TextFormatter("%(levelname)s %(name)s %(message)s").format(record)
    as_json = logs.JsonFormatter().format(warnings[0])
    assert "/q/[redacted]" in as_json and json.loads(as_json)["level"] == "WARNING"  # still valid JSON
    assert token in logging.Formatter("%(message)s").format(warnings[0])  # a plain formatter would leak it


def test_sentry_events_are_scrubbed():
    event = {"request": {
        "url": "https://example.test/q/TABLE-SECRET-TOKEN?x=1",
        "query_string": "x=1", "cookies": {"db_staff": "session"}, "data": {"password": "pw"},
        "headers": {"Cookie": "db_staff=session", "X-CSRFToken": "csrf", "Authorization": "Bearer x",
                    "Idempotency-Key": "key", "User-Agent": "Safari"},
    }}
    event["logentry"] = {"message": "%s: %s", "params": ["Not Found", "/q/TABLE-SECRET-TOKEN"],
                         "formatted": "Not Found: /q/TABLE-SECRET-TOKEN"}
    event["breadcrumbs"] = {"values": [{"message": "Too Many Requests: /q/TABLE-SECRET-TOKEN"}, {"category": "query"}]}
    scrubbed = logs.scrub_event(event, {})
    assert scrubbed["request"] == {"url": "https://example.test/q/[redacted]",  # no query string
                                   "headers": {"User-Agent": "Safari"}}
    assert "TABLE-SECRET-TOKEN" not in json.dumps(scrubbed)
    assert scrubbed["logentry"]["params"] == ["Not Found", "/q/[redacted]"]
    assert logs.scrub_event({"message": "no request"}, {}) == {"message": "no request"}


ROW = "secret@example.invalid, pbkdf2_sha256$870000$salt$hash"
PG_ERROR = (f'null value in column "full_name" of relation "staff_user" violates not-null constraint\n'
            f"DETAIL:  Failing row contains ({ROW}).")


def test_formatters_cut_database_error_details_out_of_exceptions_and_messages():
    """PostgreSQL's DETAIL line quotes the row ("Failing row contains", "Key (email)=(...)")."""
    try:
        try:
            raise ValueError(PG_ERROR)  # stands in for the driver's error
        except ValueError as low:
            raise RuntimeError(PG_ERROR) from low  # Django re-raises it with the same text
    except RuntimeError as failure:
        record = logging.LogRecord("api.test", logging.ERROR, __file__, 1, "write failed: %s", (failure,),
                                   sys.exc_info())
    as_json = logs.JsonFormatter().format(record)
    as_text = logs.TextFormatter("%(levelname)s %(message)s").format(record)
    for line in (as_json, as_text):
        assert "secret@example.invalid" not in line and "pbkdf2_sha256" not in line and "Failing row" not in line
        assert "violates not-null constraint" in line  # what went wrong is still there
    entry = json.loads(as_json)
    assert entry["msg"].endswith("DETAIL: [redacted]")
    # Both exceptions of the chain are still reported, each without its row.
    assert entry["exc"].count("DETAIL: [redacted]") == 2
    assert "ValueError: null value" in entry["exc"] and "RuntimeError: null value" in entry["exc"]
    assert "direct cause" in entry["exc"] and entry["exc"].count("Traceback (most recent call last)") == 2


def test_sentry_events_lose_the_referer_and_database_error_details():
    event = {
        "exception": {"values": [{"type": "IntegrityError", "value": PG_ERROR},
                                 {"type": "UniqueViolation", "value": "duplicate key value violates unique "
                                  'constraint "staff_user_email_key"\nDETAIL:  Key (email)=(secret@example.invalid) '
                                  "already exists.\nCONTEXT:  SQL statement with secret@example.invalid"}]},
        "logentry": {"message": "failed: %s", "params": [PG_ERROR]},
        "request": {"url": "https://example.test/api/v1/staff/password/setup",
                    "headers": {"Referer": "https://example.test/staff/setup?token=SETUP-LINK-TOKEN-3390",
                                "referer": "https://example.test/staff/setup?token=SETUP-LINK-TOKEN-3390",
                                "User-Agent": "Safari"}},
    }
    scrubbed = logs.scrub_event(event, {})
    text = json.dumps(scrubbed)
    for secret in ("secret@example.invalid", "pbkdf2_sha256", "SETUP-LINK-TOKEN-3390", "Failing row", "Key (email)"):
        assert secret not in text
    assert scrubbed["request"]["headers"] == {"User-Agent": "Safari"}
    assert [value["value"].splitlines()[0] for value in scrubbed["exception"]["values"]] == [
        'null value in column "full_name" of relation "staff_user" violates not-null constraint',
        'duplicate key value violates unique constraint "staff_user_email_key"']


# --- Nothing secret reaches a log line, whichever logger wrote it -------------------------------

FORMATTERS = (logs.JsonFormatter(), logs.TextFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))


def emitted(caplog):
    """Every captured record as the configured handlers would write it, in both formats."""
    return [formatter.format(record) for record in caplog.records for formatter in FORMATTERS]


def test_no_logger_writes_a_table_token_for_4xx_and_429_responses(client, caplog, frozen_limit_clock):
    token = "T0ken-Secret_" * 4
    # The path is logged percent-decoded, so a pasted token can hold any character.
    odd = "odd token!half:two\"three\\four"
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    assert client.get(f"/q/{token}").status_code == 404
    assert client.get(f"/q/{token}/").status_code == 404  # no such route: still never logged
    assert client.get("/q/odd%20token%21half%3Atwo%22three%5Cfour").status_code == 404
    statuses = {client.get(f"/q/{token}").status_code for _ in range(limits.QR_SCAN.limit)}
    assert 429 in statuses
    names = {record.name for record in caplog.records}
    assert {"dinebridge.access", "django.request"} <= names
    assert any(record.name == "django.request" and record.getMessage().startswith("Too Many Requests")
               for record in caplog.records)
    for line in emitted(caplog):
        assert token not in line
        for piece in ("half", "two", "three", "four"):
            assert piece not in line, line
        assert odd not in line


def test_no_logger_writes_passwords_cookies_csrf_or_setup_tokens(client, alpha, caplog):
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    wrong_password = token_urlsafe(20)
    absent_user_password = token_urlsafe(20)
    csrf = login(client, alpha.owner_email)
    assert client.get("/api/v1/staff/me").status_code == 200
    assert post(client, "/api/v1/staff/login",
                {"email": alpha.owner_email, "password": wrong_password}, csrf).status_code == 401
    assert post(client, "/api/v1/staff/password/setup",
                {"token": "SETUP-BODY-TOKEN-7712-not-real", "password": absent_user_password},
                csrf).status_code >= 400
    assert client.get("/api/v1/staff/password/setup?token=SETUP-QUERY-TOKEN-6641").status_code == 405
    assert client.get("/staff/setup?token=SETUP-LINK-TOKEN-3390").status_code == 404
    assert client.get("/api/v1/staff/me?session=QUERY-STRING-VALUE-1208").status_code == 200
    secrets = [PASSWORD, wrong_password, "SETUP-BODY-TOKEN-7712", absent_user_password,
               "SETUP-QUERY-TOKEN-6641", "SETUP-LINK-TOKEN-3390", "QUERY-STRING-VALUE-1208", csrf]
    secrets += [morsel.value for morsel in client.cookies.values() if morsel.value]
    assert len(secrets) >= 10  # the staff session cookie and the CSRF cookie are in there
    assert {"dinebridge.access", "django.request"} <= {record.name for record in caplog.records}
    for line in emitted(caplog):
        for secret in secrets:
            assert secret not in line, line


def test_sentry_is_off_without_a_dsn():
    import sentry_sdk
    from django.conf import settings

    assert settings.SENTRY_DSN == "" and not sentry_sdk.is_initialized()


def test_sentry_when_enabled_sends_no_bodies_cookies_or_local_variables():
    """Reads the options of a client initialised by settings.py in a child process. The DSN host
    does not resolve and nothing is captured, so nothing is sent."""
    code = ("import json, sentry_sdk, dinebridge.settings_test; o = sentry_sdk.get_client().options; "
            "print(json.dumps({k: o[k] for k in ('send_default_pii', 'max_request_body_size', "
            "'include_local_variables', 'traces_sample_rate', 'environment')} | "
            "{'before_send': o['before_send'].__module__ + '.' + o['before_send'].__name__, "
            "'logs': bool(o.get('enable_logs'))}))")
    env = {**os.environ, "SENTRY_DSN": "https://public@sentry.invalid/1", "SENTRY_ENVIRONMENT": "test"}
    output = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    assert json.loads(output.stdout.strip().splitlines()[-1]) == {
        "send_default_pii": False, "max_request_body_size": "never", "include_local_variables": False,
        "traces_sample_rate": 0.0, "environment": "test", "before_send": "api.logs.scrub_event", "logs": False}


def test_sentry_scrubbing_reaches_every_part_of_an_event():
    event = {
        "exception": {"values": [{"type": "ValueError", "value": "bad path /q/TABLE-SECRET-TOKEN",
                                  "stacktrace": {"frames": [{"vars": {"path": "/q/TABLE-SECRET-TOKEN"}}]}}]},
        "extra": {"request": "<ASGIRequest: GET '/q/TABLE-SECRET-TOKEN'>"},
        "breadcrumbs": {"values": [{"message": "x", "data": {"url": "/q/TABLE-SECRET-TOKEN"}}]},
        "request": {"url": "https://example.test/api/v1/staff/login", "data": {"password": "pw"},
                    "cookies": {"db_staff": "session"}, "headers": {"cookie": "db_staff=session"}},
    }
    scrubbed = logs.scrub_event(event, {})
    assert "TABLE-SECRET-TOKEN" not in json.dumps(scrubbed)
    assert scrubbed["request"] == {"url": "https://example.test/api/v1/staff/login", "headers": {}}


def test_a_shared_bill_token_is_hidden_exactly_like_a_table_token(client, caplog, frozen_limit_clock):
    """The access line, Django's own 4xx line and the 429 line, for a plain token and for one with odd characters."""
    token = "Sh4red-Bill_Secret" * 3
    odd = "odd token!half:two\"three\\four"
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    assert client.get(f"/api/v1/shared-bills/{token}").status_code == 404
    assert client.get(f"/api/v1/shared-bills/{token}?template=A4").status_code == 404
    assert client.get(f"/api/v1/shared-bills/{token}/").status_code == 404   # no such route: still never logged
    assert client.get("/api/v1/shared-bills/odd%20token%21half%3Atwo%22three%5Cfour").status_code == 404
    statuses = {client.get(f"/api/v1/shared-bills/{token}").status_code for _ in range(limits.BILL_SHARE.limit)}
    assert statuses == {404, 429}
    assert any(record.name == "django.request" and record.getMessage().startswith("Too Many Requests")
               for record in caplog.records)
    (first, *_) = access_records(caplog)
    assert (first.route, first.status) == ("api/v1/shared-bills/<str:token>", 404)
    assert any("/api/v1/shared-bills/[redacted]" in line for line in emitted(caplog))
    for line in emitted(caplog):
        assert token not in line and odd not in line and "template=A4" not in line
        for piece in ("half", "two", "three", "four"):
            assert piece not in line, line


def test_sentry_events_lose_a_shared_bill_token_wherever_it_appears():
    secret = "SHARED-BILL-SECRET-TOKEN"
    event = {
        "request": {"url": f"https://example.test/api/v1/shared-bills/{secret}?template=A4", "query_string": "template=A4",
                    "headers": {"Referer": f"https://example.test/api/v1/shared-bills/{secret}", "User-Agent": "Safari"}},
        "logentry": {"message": "%s: %s", "params": ["Not Found", f"/api/v1/shared-bills/{secret}"],
                     "formatted": f"Not Found: /api/v1/shared-bills/{secret}"},
        "exception": {"values": [{"type": "OSError", "value": f"render failed for /api/v1/shared-bills/{secret}",
                                  "stacktrace": {"frames": [{"vars": {"path": f"/api/v1/shared-bills/{secret}"}}]}}]},
        "extra": {"request": f"<ASGIRequest: GET '/api/v1/shared-bills/{secret}?template=A4'>"},
        "breadcrumbs": {"values": [{"message": f"Too Many Requests: /api/v1/shared-bills/{secret}",
                                    "data": {"url": f"/api/v1/shared-bills/{secret}"}}]},
    }
    scrubbed = logs.scrub_event(event, {})
    assert secret not in json.dumps(scrubbed)
    assert scrubbed["request"] == {"url": "https://example.test/api/v1/shared-bills/[redacted]", "headers": {"User-Agent": "Safari"}}
    assert scrubbed["logentry"]["params"] == ["Not Found", "/api/v1/shared-bills/[redacted]"]
    assert logs.redact(f"/q/{secret} and /api/v1/shared-bills/{secret}#x") == "/q/[redacted] and /api/v1/shared-bills/[redacted]#x"
