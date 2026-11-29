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
