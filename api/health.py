"""Readiness for monitoring: database, Redis, and outbox delivery lag.

/healthz stays the container health check. Do not point a container health check at /readyz:
a stalled worker should alert a person, not restart the API.
"""
import logging

from django.conf import settings
from django.core.cache import cache

from api.db import one

logger = logging.getLogger(__name__)


def outbox_status():
    """Pending entries and the age of the oldest, across all tenants (definer function, 013)."""
    return one("SELECT pending, oldest_seconds FROM outbox_status()")


def readiness():
    """Returns (body, http_status)."""
    try:
        status = outbox_status()
    except Exception:
        logger.exception("readyz: database check failed")
        return {"status": "fail", "checks": {"database": "fail"}}, 503
    checks = {"database": "ok"}

    if not settings.REDIS_URL:
        checks["redis"] = "skipped"  # development without Redis: the cache is in-process
    else:
        try:
            cache.set("readyz", 1, 10)
            checks["redis"] = "ok"
        except Exception:
            logger.exception("readyz: Redis check failed")
            checks["redis"] = "fail"

    seconds = float(status["oldest_seconds"])
    if seconds >= settings.OUTBOX_LAG_FAIL_SECONDS:
        level = "fail"
    elif seconds >= settings.OUTBOX_LAG_WARN_SECONDS:
        level = "degraded"
    else:
        level = "ok"
    checks["outbox"] = {"status": level, "pending": status["pending"], "oldest_seconds": round(seconds, 1)}

    if settings.ONLINE_PAYMENTS_ENABLED:
        try:
            worker = cache.get("payment-jobs:health") if settings.REDIS_URL else None
        except Exception:
            worker = None
        checks["payments"] = worker if worker in ("ok", "degraded") else "fail"
        if checks["payments"] == "fail":
            level = "fail"
        elif worker == "degraded" and level == "ok":
            level = "degraded"
    if checks["redis"] == "fail" or level == "fail":
        return {"status": "fail", "checks": checks}, 503
    return {"status": level, "checks": checks}, 200
