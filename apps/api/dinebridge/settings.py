"""DineBridge API settings. SQL migrations in db/ own the business schema."""
import os
import re
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parents[3]
load_dotenv(BASE_DIR / ".env", override=False)

SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = [s.strip() for s in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if s.strip()]

INSTALLED_APPS = ["api", "corsheaders", "rest_framework"]
MIDDLEWARE = [
    "api.logs.request_log_middleware",
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "api.security.context.tenant_context_middleware",
]
ROOT_URLCONF = "dinebridge.urls"
ASGI_APPLICATION = "dinebridge.asgi.application"
WSGI_APPLICATION = "dinebridge.wsgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"
APPEND_SLASH = False

STAFF_LINK_DELIVERY = os.environ.get("STAFF_LINK_DELIVERY", "manual")
if STAFF_LINK_DELIVERY not in {"manual", "email"}:
    raise ImproperlyConfigured("STAFF_LINK_DELIVERY must be manual or email")
EMAIL_HOST = os.environ.get("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "1") == "1"
EMAIL_TIMEOUT = 5
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "DineBridge <staff@localhost>")

GUEST_EMAIL_RECEIPTS = os.environ.get("GUEST_EMAIL_RECEIPTS") == "1"
GUEST_WHATSAPP_RECEIPTS = os.environ.get("GUEST_WHATSAPP_RECEIPTS") == "1"
WHATSAPP_PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")
WHATSAPP_ACCESS_TOKEN = os.environ.get("WHATSAPP_ACCESS_TOKEN", "")
WHATSAPP_APP_SECRET = os.environ.get("WHATSAPP_APP_SECRET", "")
WHATSAPP_VERIFY_TOKEN = os.environ.get("WHATSAPP_VERIFY_TOKEN", "")
WHATSAPP_GRAPH_VERSION = os.environ.get("WHATSAPP_GRAPH_VERSION", "v25.0") or "v25.0"
WHATSAPP_TEMPLATE_NAME = os.environ.get("WHATSAPP_TEMPLATE_NAME", "bill_receipt_v1") or "bill_receipt_v1"
WHATSAPP_TEMPLATE_LANGUAGE = os.environ.get("WHATSAPP_TEMPLATE_LANGUAGE", "en") or "en"
ONLINE_PAYMENTS_ENABLED = os.environ.get("ONLINE_PAYMENTS_ENABLED") == "1"
ALLOW_TEST_GATEWAY = DEBUG and os.environ.get("ALLOW_TEST_GATEWAY") == "1"
RAZORPAY_SANDBOX_ENABLED = os.environ.get("RAZORPAY_SANDBOX_ENABLED") == "1"
SECRETS_KEYS = os.environ.get("SECRETS_KEYS", "")
RECEIPT_HASH_KEY = os.environ.get("RECEIPT_HASH_KEY", "")
if (GUEST_EMAIL_RECEIPTS or GUEST_WHATSAPP_RECEIPTS) and len(RECEIPT_HASH_KEY.encode()) < 32:
    raise ImproperlyConfigured("Guest receipts require a separate RECEIPT_HASH_KEY of at least 32 bytes")
if GUEST_WHATSAPP_RECEIPTS and not (
    re.fullmatch(r"[0-9]{1,64}", WHATSAPP_PHONE_NUMBER_ID)
    and WHATSAPP_ACCESS_TOKEN and WHATSAPP_APP_SECRET and WHATSAPP_VERIFY_TOKEN
    and re.fullmatch(r"v[1-9][0-9]{0,2}\.0", WHATSAPP_GRAPH_VERSION)
    and re.fullmatch(r"[a-z0-9_]{1,128}", WHATSAPP_TEMPLATE_NAME)
    and re.fullmatch(r"[a-z]{2,3}(?:_[A-Z]{2})?", WHATSAPP_TEMPLATE_LANGUAGE)
):
    raise ImproperlyConfigured("WhatsApp receipts require a Cloud API sender, access token, app secret, verification token and valid template settings")

# The web process connects as the restricted role. manage.py sets DINEBRIDGE_DB_OWNER=1 so
# management commands (bootstrap_tenant, seed_local_demo, staff_reset_link) connect as the owner.
OWNER_MODE = os.environ.get("DINEBRIDGE_DB_OWNER") == "1"
# /healthz answers 503 when the web process can bypass row-level security (APP_DB_USER left
# empty). Set to 1 only for the first deploy step, where this code runs before migration 009.
ALLOW_OWNER_DB_ROLE = os.environ.get("ALLOW_OWNER_DB_ROLE") == "1"


# No persistent connections. The API runs under ASGI, where every request gets a thread of its own:
# a connection kept open after the request belongs to a thread that is already gone, can never be
# reused, and stays open until the garbage collector finds it. A busy minute then uses up every
# connection PostgreSQL has (seen in the browser suite: "remaining connection slots are reserved").
# Django's documentation asks for the same under ASGI. If connection set-up ever costs too much,
# put a pooler (PgBouncer, or the provider's) in front of PostgreSQL rather than raising this.
DB_CONN_MAX_AGE = 0


def _database():
    url = (os.environ.get("OWNER_DATABASE_URL") if OWNER_MODE else None) or os.environ.get("DATABASE_URL")
    if url:
        return dj_database_url.parse(url, conn_max_age=DB_CONN_MAX_AGE)
    app_user = None if OWNER_MODE else os.environ.get("APP_DB_USER")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "dinebridge"),
        "USER": app_user or os.environ.get("POSTGRES_USER", "dinebridge"),
        "PASSWORD": os.environ.get("APP_DB_PASSWORD", "") if app_user else os.environ.get("POSTGRES_PASSWORD", ""),
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": DB_CONN_MAX_AGE,
    }


DATABASES = {"default": _database()}


# OPTIONS keys that are Django's own settings, not connection parameters.
_DJANGO_ONLY_DB_OPTIONS = {"pool", "isolation_level", "server_side_binding", "assume_role"}


def _worker_database(default):
    """psycopg options for the outbox worker (api/outbox.py). It never uses DATABASES.

    Without WORKER_DATABASE_URL it reaches the default database's server with the same connection
    OPTIONS (sslmode and the like, so the worker's TLS is never weaker), as its own role.
    """
    url = os.environ.get("WORKER_DATABASE_URL")
    if url:
        return {"conninfo": url}
    options = {key: value for key, value in (default.get("OPTIONS") or {}).items()
               if key not in _DJANGO_ONLY_DB_OPTIONS}
    options.update({"host": default.get("HOST"), "port": default.get("PORT"), "dbname": default.get("NAME"),
                    "user": os.environ.get("WORKER_DB_USER", "dinebridge_worker"),
                    "password": os.environ.get("WORKER_DB_PASSWORD", "")})
    return {key: value for key, value in options.items() if value not in ("", None)}


WORKER_DATABASE = _worker_database(DATABASES["default"])

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "EXCEPTION_HANDLER": "api.errors.exception_handler",
}

CORS_ALLOWED_ORIGINS = [s.strip() for s in os.environ.get("CORS_ALLOWED_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173").split(",") if s.strip()]
CORS_ALLOW_CREDENTIALS = True
CSRF_TRUSTED_ORIGINS = [s.strip() for s in os.environ.get("CSRF_TRUSTED_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173").split(",") if s.strip()]
CSRF_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SAMESITE = os.environ.get("COOKIE_SAMESITE", "Lax")
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "no-referrer"
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
FRONTEND_URL = os.environ.get("FRONTEND_URL", "http://127.0.0.1:5173").rstrip("/")
QR_PUBLIC_BASE_URL = os.environ.get("QR_PUBLIC_BASE_URL", "").rstrip("/")
# Defaults to SECRET_KEY so already-printed QR codes keep working. Set it explicitly (to the
# current SECRET_KEY value) before ever rotating DJANGO_SECRET_KEY.
QR_SIGNING_KEY = os.environ.get("QR_SIGNING_KEY") or SECRET_KEY
ASSET_BASE_URL = os.environ.get("ASSET_BASE_URL", "")
MEDIA_ROOT = Path(os.environ.get("MEDIA_ROOT", BASE_DIR / "uploads"))
# Where uploaded menu photos go: "local" (MEDIA_ROOT) or "s3" (any S3-compatible bucket).
MEDIA_STORAGE = os.environ.get("MEDIA_STORAGE") or "local"
S3_BUCKET = os.environ.get("S3_BUCKET", "")
S3_REGION = os.environ.get("S3_REGION", "")
S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL", "")
# Empty: boto3's default chain (for example an EC2 instance role).
S3_ACCESS_KEY_ID = os.environ.get("S3_ACCESS_KEY_ID", "")
S3_SECRET_ACCESS_KEY = os.environ.get("S3_SECRET_ACCESS_KEY", "")
# Public URL prefix of the bucket or its CDN; photos are read from there, never through the API.
MEDIA_PUBLIC_BASE_URL = os.environ.get("MEDIA_PUBLIC_BASE_URL", "").rstrip("/")
if MEDIA_STORAGE not in ("local", "s3"):
    raise ImproperlyConfigured("MEDIA_STORAGE must be 'local' or 's3'")
if MEDIA_STORAGE == "s3" and not (S3_BUCKET and MEDIA_PUBLIC_BASE_URL):
    raise ImproperlyConfigured("MEDIA_STORAGE=s3 needs S3_BUCKET and MEDIA_PUBLIC_BASE_URL")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "").strip()
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "qwen/qwen3.8-27b")

# How many reverse proxies we run in front of the API (Caddy = 1). 0 trusts only the socket address.
# Behind a proxy, 0 would put every client into one rate-limit bucket, so production must say.
if not DEBUG and "TRUSTED_PROXY_COUNT" not in os.environ:
    raise ImproperlyConfigured(
        "TRUSTED_PROXY_COUNT must be set explicitly when DJANGO_DEBUG=0 (0 only if the API is reached directly)")
TRUSTED_PROXY_COUNT = int(os.environ.get("TRUSTED_PROXY_COUNT", "0"))

REDIS_URL = os.environ.get("REDIS_URL", "")
if REDIS_URL:
    CACHES = {"default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
        # Without timeouts a stalled Redis would hang every request instead of failing open.
        "OPTIONS": {"socket_connect_timeout": 0.5, "socket_timeout": 0.5},
    }}
elif DEBUG:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
else:
    # A per-process cache would give every worker its own rate-limit counters.
    raise ImproperlyConfigured("REDIS_URL is required when DJANGO_DEBUG=0")

# /readyz: age of the oldest undelivered outbox entry. "degraded" still answers 200.
REPORTS_ENABLED = os.environ.get("REPORTS_ENABLED") == "1"

# Table games (phase 7). The outermost kill switch: off unless the deployment sets it. With it
# off every games route answers 404 and no outlet can offer games, whatever its own switch says.
GAMES_ENABLED = os.environ.get("GAMES_ENABLED", "0") == "1"

OUTBOX_LAG_WARN_SECONDS = float(os.environ.get("OUTBOX_LAG_WARN_SECONDS") or 10)
OUTBOX_LAG_FAIL_SECONDS = float(os.environ.get("OUTBOX_LAG_FAIL_SECONDS") or 60)

# Service flow. One set of values for every restaurant. /staff/outlets/{id}/tasks returns them, so
# the screens colour and unlock things exactly when the server does.
SERVICE_TIMINGS = {
    "CALL_WARN_SECONDS": 60,           # an unanswered call turns amber
    "CALL_ESCALATE_SECONDS": 120,      # red, on the manager's list; another waiter may take it
    "DELIVERY_WARN_SECONDS": 120,      # food standing at the pass turns amber
    "DELIVERY_ESCALATE_SECONDS": 240,  # red, on the manager's list; another waiter may take it
    "PENDING_WARN_SECONDS": 120,       # a table waiting to be confirmed turns amber
    "UNDO_OWN_SECONDS": 120,           # undo your own tap, no reason asked
    "UNDO_MANAGER_SECONDS": 900,       # a manager undoes anyone's tap, with a reason
    # Duty lasts this long from the moment it is switched on, and never past the end of the session
    # it was switched on from. It ends earlier when the person's last session ends (sign-out, new
    # password); a session that merely runs out leaves the duty to run out by itself.
    "DUTY_HOURS": 12,
    "MAX_HELD_ORDERS": 5,              # orders a table may send before staff confirm it
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "api.security.passwords.CharacterTypesValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

X_FRAME_OPTIONS = "DENY"
SECURE_HSTS_SECONDS = 0 if DEBUG else 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG

# One JSON object per line in production; readable text while developing.
LOG_FORMAT = os.environ.get("LOG_FORMAT") or ("text" if DEBUG else "json")
if LOG_FORMAT not in ("json", "text"):
    raise ImproperlyConfigured("LOG_FORMAT must be 'json' or 'text'")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "json": {"()": "api.logs.JsonFormatter"},
        "text": {"()": "api.logs.TextFormatter", "fmt": "%(asctime)s %(levelname)s %(name)s %(message)s"},
    },
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": LOG_FORMAT}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL") or "INFO"},
    # Django's own handlers would print everything a second time, unformatted.
    "loggers": {
        "django": {"handlers": [], "level": "INFO", "propagate": True},
        # uvicorn's access line holds the full path and query string; ours (api/logs.py) replaces it.
        "uvicorn.access": {"handlers": [], "level": "WARNING", "propagate": False},
    },
}

SENTRY_DSN = os.environ.get("SENTRY_DSN", "")
if SENTRY_DSN:
    import sentry_sdk

    from api.logs import scrub_event

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        environment=os.environ.get("SENTRY_ENVIRONMENT") or "production",
        send_default_pii=False,
        max_request_body_size="never",
        include_local_variables=False,  # stack frames hold tokens and passwords
        traces_sample_rate=0.0,
        before_send=scrub_event,
    )
