"""Settings for pytest. The database name must end in _test; conftest rebuilds it."""
import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-secret-key-not-for-production")
os.environ.setdefault("DJANGO_DEBUG", "1")

from dinebridge.settings import *  # noqa: E402,F401,F403
from dinebridge.settings import DATABASES  # noqa: E402

DATABASES["default"]["NAME"] = os.environ.get("TEST_POSTGRES_DB", "dinebridge_test")
DATABASES["default"]["CONN_MAX_AGE"] = 0
DATABASES["default"]["USER"] = "dinebridge_app"
DATABASES["default"]["PASSWORD"] = os.environ.get("APP_DB_PASSWORD", "local-test-app-password")

# The test fixtures call cache.clear(), which is FLUSHDB on Redis: never inherit REDIS_URL from .env.
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "")
if TEST_REDIS_URL:
    CACHES = {"default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": TEST_REDIS_URL,
        "OPTIONS": {"socket_connect_timeout": 0.5, "socket_timeout": 0.5},
    }}
else:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# On for the suite, whatever .env says; tests of the deployment switch turn it off themselves.
GAMES_ENABLED = True
STAFF_LINK_DELIVERY = "manual"

# Never WORKER_DATABASE_URL here: tests must only ever reach the _test database.
WORKER_DATABASE = {
    "host": DATABASES["default"]["HOST"], "port": DATABASES["default"]["PORT"],
    "dbname": DATABASES["default"]["NAME"], "user": "dinebridge_worker",
    "password": os.environ.get("WORKER_DB_PASSWORD", "local-test-worker-password"),
}
# Streams and the worker read this. Like the cache above, never the Redis from .env.
REDIS_URL = TEST_REDIS_URL
