"""/readyz: database, Redis and outbox lag, with thresholds. Other tests leave pending outbox
rows in the shared test database, so the lag itself is supplied by a patch."""
from unittest.mock import patch

from django.test import override_settings

from api import health
from api.security import limits


def lag(pending=0, oldest_seconds=0.0):
    return patch("api.health.outbox_status", return_value={"pending": pending, "oldest_seconds": oldest_seconds})


def test_ready_reports_each_check(client):
    with lag():
        response = client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok" and body["checks"]["database"] == "ok"
    assert body["checks"]["redis"] in ("ok", "skipped")  # skipped without TEST_REDIS_URL
    assert body["checks"]["outbox"] == {"status": "ok", "pending": 0, "oldest_seconds": 0.0}


def test_outbox_lag_degrades_and_then_fails(client):
    with lag(3, 12.34):
        degraded = client.get("/readyz")
    assert degraded.status_code == 200 and degraded.json()["status"] == "degraded"
    assert degraded.json()["checks"]["outbox"] == {"status": "degraded", "pending": 3, "oldest_seconds": 12.3}
    with lag(40, 75.0):
        failed = client.get("/readyz")
    assert failed.status_code == 503 and failed.json()["status"] == "fail"
    assert failed.json()["checks"]["outbox"]["status"] == "fail"


def test_thresholds_come_from_settings(client):
    with override_settings(OUTBOX_LAG_WARN_SECONDS=1, OUTBOX_LAG_FAIL_SECONDS=2), lag(1, 1.5):
        assert client.get("/readyz").json()["status"] == "degraded"
    with override_settings(OUTBOX_LAG_WARN_SECONDS=1, OUTBOX_LAG_FAIL_SECONDS=2), lag(1, 2.5):
        assert client.get("/readyz").status_code == 503


def test_unreachable_redis_fails_readiness(client):
    with override_settings(REDIS_URL="redis://unreachable.invalid:6379/0"), lag(), \
            patch("api.health.cache.set", side_effect=ConnectionError("redis down")):
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"]["redis"] == "fail" and response.json()["checks"]["database"] == "ok"


def test_a_failing_database_check_fails_readiness(client):
    with patch("api.health.outbox_status", side_effect=RuntimeError("function outbox_status() does not exist")):
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "fail", "checks": {"database": "fail"}}


def test_the_real_lag_query_runs_as_the_api_role():
    status = health.outbox_status()
    assert set(status) == {"pending", "oldest_seconds"}
    assert status["pending"] >= 0 and status["oldest_seconds"] >= 0


def test_healthz_is_unchanged(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_ready_is_anonymous_rate_limited_and_says_nothing_about_the_inside(client, alpha):
    with patch.object(limits.Limit, "hit", autospec=True) as hit, lag(2, 3.0):
        assert client.get("/readyz").status_code == 200  # no session, no table access
    assert [call.args[0] for call in hit.call_args_list] == [limits.PUBLIC_DEFAULT]
    with override_settings(REDIS_URL="redis://:hunter2@cache.internal.invalid:6379/0"), lag(2, 3.0), \
            patch("api.health.cache.set", side_effect=ConnectionError("cache.internal.invalid refused hunter2")):
        failed = client.get("/readyz")
    assert failed.status_code == 503
    assert failed.json() == {"status": "fail", "checks": {
        "database": "ok", "redis": "fail", "outbox": {"status": "ok", "pending": 2, "oldest_seconds": 3.0}}}
    for inside in ("internal", "hunter2", str(alpha.tenant_id), str(alpha.outlet_id)):
        assert inside not in failed.content.decode()


@override_settings(ONLINE_PAYMENTS_ENABLED=True, REDIS_URL="redis://local")
def test_payment_worker_heartbeat(client):
    with lag(), patch("api.health.cache.set"), patch("api.health.cache.get", side_effect=[None, "degraded", "ok"]):
        assert client.get("/readyz").status_code == 503
        assert client.get("/readyz").json()["status"] == "degraded"
        assert client.get("/readyz").json()["checks"]["payments"] == "ok"


def test_worker_can_read_payment_queue_level(worker_db):
    level = worker_db.execute("SELECT payment_queue_health() AS level").fetchone()
    assert level["level"] in ("ok", "degraded", "fail")
