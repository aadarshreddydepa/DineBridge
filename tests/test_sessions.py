from api.security.context import TenantContext
from api.security.sessions import SessionStore
from api.db import execute, one
from tests.factory import PASSWORD, login, post, scan_and_order, set_ctx


def test_order_submissions_are_limited_per_table_browser(client, alpha, frozen_limit_clock):
    scan_and_order(client, alpha)  # the first of ten allowed submissions this minute
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    statuses = [post(client, "/api/v1/orders", {"lines": []}, csrf, HTTP_IDEMPOTENCY_KEY=f"key-number-{n}").status_code
                for n in range(10)]
    assert statuses == [400] * 9 + [429]


def test_login_sets_opaque_session_cookie(client, alpha):
    login(client, alpha.owner_email)
    raw = client.cookies["db_staff"].value
    TenantContext.set(staff_id=alpha.owner_id)
    assert SessionStore.resolve(raw).id == alpha.owner_id
    assert client.get("/api/v1/staff/me").json()["email"] == alpha.owner_email


def test_logout_revokes_the_session_server_side(client, alpha):
    csrf = login(client, alpha.owner_email)
    raw = client.cookies["db_staff"].value
    assert post(client, "/api/v1/staff/logout", {}, csrf).status_code == 200
    client.cookies["db_staff"] = raw  # replay the stolen cookie
    assert client.get("/api/v1/staff/me").status_code == 401


def test_wrong_password_is_rejected_and_rate_limited(client, alpha, frozen_limit_clock):
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    body = {"email": alpha.owner_email, "password": "wrong-password"}
    for _ in range(10):
        assert post(client, "/api/v1/staff/login", body, csrf).status_code == 401
    blocked = post(client, "/api/v1/staff/login", {"email": alpha.owner_email, "password": PASSWORD}, csrf)
    assert blocked.status_code == 429 and blocked["Retry-After"]


def test_login_lockout_is_per_address_so_an_attacker_cannot_lock_the_owner_out(client, alpha, frozen_limit_clock):
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    attacker, owner = "198.51.100.7", "203.0.113.9"
    wrong = {"email": alpha.owner_email, "password": "wrong-password"}
    for _ in range(10):
        assert post(client, "/api/v1/staff/login", wrong, csrf, REMOTE_ADDR=attacker).status_code == 401
    assert post(client, "/api/v1/staff/login", wrong, csrf, REMOTE_ADDR=attacker).status_code == 429
    signed_in = post(client, "/api/v1/staff/login", {"email": alpha.owner_email, "password": PASSWORD}, csrf,
                     REMOTE_ADDR=owner)
    assert signed_in.status_code == 200


def test_expired_session_does_not_resolve(client, alpha):
    login(client, alpha.owner_email)
    raw = client.cookies["db_staff"].value
    assert SessionStore.resolve(raw).id == alpha.owner_id
    set_ctx(staff_id=alpha.owner_id)
    changed = one("""UPDATE staff_session SET created_at = now() - interval '2 days',
                                             expires_at = now() - interval '1 day'
                     WHERE user_id = %s RETURNING id""", [alpha.owner_id])
    assert changed is not None
    assert SessionStore.resolve(raw) is None


def test_session_of_a_deactivated_user_does_not_resolve(client, alpha):
    login(client, alpha.owner_email)
    raw = client.cookies["db_staff"].value
    assert SessionStore.resolve(raw).id == alpha.owner_id
    set_ctx(staff_id=alpha.owner_id)
    changed = one("UPDATE staff_user SET is_active = false WHERE id = %s RETURNING id", [alpha.owner_id])
    assert changed is not None
    assert SessionStore.resolve(raw) is None
