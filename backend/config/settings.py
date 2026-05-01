"""
Django settings for Payout Engine.

Supports both local development (docker-compose) and Render production.
Set IS_PRODUCTION=1 to enable production security settings.
"""
import os
import sys
from pathlib import Path
from datetime import timedelta

BASE_DIR = Path(__file__).resolve().parent.parent

# ── Core ────────────────────────────────────────────────────────────

SECRET_KEY = os.environ.get(
    "DJANGO_SECRET_KEY",
    "django-insecure-change-me-in-production-use-env-var",
)

DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
IS_PRODUCTION = os.environ.get("IS_PRODUCTION", "0") == "1"

ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "*").split(",")
# Render sets RENDER_EXTERNAL_HOSTNAME automatically
if os.environ.get("RENDER_EXTERNAL_HOSTNAME"):
    ALLOWED_HOSTS.append(os.environ["RENDER_EXTERNAL_HOSTNAME"])

# Trust Render's proxy for HTTPS detection
if IS_PRODUCTION:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "corsheaders",
    "django_celery_results",
    "accounts",
    "payout",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# ── Database ────────────────────────────────────────────────────────
# Supports DATABASE_URL (Render format) or individual env vars (docker-compose)

import re

def _parse_db_url(url: str) -> dict:
    """Parse a DATABASE_URL into Django DB config."""
    # Format: postgres://USER:PASSWORD@HOST:PORT/NAME
    m = re.match(
        r"postgres(?:ql)?://(?P<USER>[^:]+):(?P<PASSWORD>[^@]+)"
        r"@(?P<HOST>[^:/]+):?(?P<PORT>\d+)?/(?P<NAME>.+)",
        url,
    )
    if not m:
        raise ValueError(f"Invalid DATABASE_URL: {url}")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": m.group("NAME"),
        "USER": m.group("USER"),
        "PASSWORD": m.group("PASSWORD"),
        "HOST": m.group("HOST"),
        "PORT": m.group("PORT") or "5432",
    }

_db_url = os.environ.get("DATABASE_URL")
if _db_url:
    DATABASES = {
        "default": {
            **_parse_db_url(_db_url),
            "CONN_MAX_AGE": 60,
            "CONN_HEALTH_CHECKS": True,
            "OPTIONS": {},
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("POSTGRES_DB", "playto"),
            "USER": os.environ.get("POSTGRES_USER", "playto"),
            "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "playto"),
            "HOST": os.environ.get("POSTGRES_HOST", "localhost"),
            "PORT": os.environ.get("POSTGRES_PORT", "5432"),
            "CONN_MAX_AGE": 60,
            "CONN_HEALTH_CHECKS": True,
            "OPTIONS": {},
        }
    }

# ── Auth ────────────────────────────────────────────────────────────

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ── Internationalization ────────────────────────────────────────────

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = False
USE_TZ = True

# ── Static Files ────────────────────────────────────────────────────

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ── Celery ──────────────────────────────────────────────────────────
# Supports REDIS_URL (Render/Upstash format) or individual env vars

# Celery: Redis locally, PostgreSQL on Render.
# Kombu SQLAlchemy transport queues tasks in PostgreSQL, avoiding
# the need for an external Redis service on free-tier hosting.
_redis_url = os.environ.get("REDIS_URL", "")
if IS_PRODUCTION:
    # Use PostgreSQL as both broker and result backend
    _db_url = os.environ.get("DATABASE_URL", "")
    CELERY_BROKER_URL = _db_url.replace("postgresql://", "sqla+postgresql://", 1)
    CELERY_RESULT_BACKEND = "django-db"
else:
    CELERY_BROKER_URL = _redis_url or "redis://localhost:6379/0"
    CELERY_RESULT_BACKEND = _redis_url or "redis://localhost:6379/0"

CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "Asia/Kolkata"
CELERY_TASK_TIME_LIMIT = 300
CELERY_RESULT_EXTENDED = True
CELERY_TASK_SOFT_TIME_LIMIT = 240
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True

# ── DRF ─────────────────────────────────────────────────────────────

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "EXCEPTION_HANDLER": "config.exceptions.custom_exception_handler",
}

# ── CORS ────────────────────────────────────────────────────────────

CORS_ALLOWED_ORIGINS = [
    o.strip().rstrip("/")
    for o in os.environ.get(
        "CORS_ALLOWED_ORIGINS",
        "http://localhost:5173,http://localhost:3000",
    ).split(",")
    if o.strip()
]

# ── Security ────────────────────────────────────────────────────────

SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_HSTS_SECONDS = 31536000 if IS_PRODUCTION else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = IS_PRODUCTION
SECURE_HSTS_PRELOAD = IS_PRODUCTION
SESSION_COOKIE_SECURE = IS_PRODUCTION
CSRF_COOKIE_SECURE = IS_PRODUCTION
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True

# ── Application ─────────────────────────────────────────────────────

IDEMPOTENCY_KEY_TTL = timedelta(hours=24)
PAYOUT_MAX_RETRIES = 3
PAYOUT_STUCK_THRESHOLD_SECONDS = 30
