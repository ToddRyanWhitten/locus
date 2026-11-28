"""
Django settings for Locus Backend.

Database: PostgreSQL + PostGIS via GeoDjango (`django.contrib.gis`).
GeoDjango needs the native GDAL and GEOS libraries. If Django can't find them
(common with Homebrew on Apple Silicon), set GDAL_LIBRARY_PATH / GEOS_LIBRARY_PATH.
"""

import os
from datetime import timedelta
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR.parent / ".env")

DEBUG = os.getenv("DJANGO_DEBUG", "True").lower() in ("true", "1", "yes")

_DEV_SECRET_KEY = "locus-dev-secret-key-change-in-production-9f8d7a6b5c4e3f2a1"
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY") or _DEV_SECRET_KEY
if not DEBUG and SECRET_KEY == _DEV_SECRET_KEY:
    raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is off.")

_DEFAULT_ALLOWED_HOSTS = "localhost,127.0.0.1,10.0.2.2" if DEBUG else ""
ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("DJANGO_ALLOWED_HOSTS", _DEFAULT_ALLOWED_HOSTS).split(",")
    if host.strip()
]

# Optional explicit paths to the native GDAL/GEOS libraries for GeoDjango.
if os.getenv("GDAL_LIBRARY_PATH"):
    GDAL_LIBRARY_PATH = os.getenv("GDAL_LIBRARY_PATH")
if os.getenv("GEOS_LIBRARY_PATH"):
    GEOS_LIBRARY_PATH = os.getenv("GEOS_LIBRARY_PATH")

INSTALLED_APPS = [
    "django.contrib.gis",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third-party apps
    "rest_framework",
    "rest_framework_simplejwt",
    "corsheaders",
    # Locus core app
    "core.apps.CoreConfig",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "locus_backend.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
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

WSGI_APPLICATION = "locus_backend.wsgi.application"
ASGI_APPLICATION = "locus_backend.asgi.application"

# Database Configuration (PostgreSQL + PostGIS)
# In the cloud (Fly.io) a single DATABASE_URL is provided; locally the POSTGRES_* vars are used.
if os.getenv("DATABASE_URL"):
    DATABASES = {
        "default": dj_database_url.parse(
            os.environ["DATABASE_URL"],
            engine="django.contrib.gis.db.backends.postgis",
            conn_max_age=60,
            conn_health_checks=True,
        )
    }
    # Safe default if a connection pooler (PgBouncer, transaction mode) is ever
    # put in front of the database; it doesn't support server-side cursors.
    DATABASES["default"]["DISABLE_SERVER_SIDE_CURSORS"] = True
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.contrib.gis.db.backends.postgis",
            "NAME": os.getenv("POSTGRES_DB", "locus"),
            "USER": os.getenv("POSTGRES_USER", "locus_user"),
            "PASSWORD": os.getenv("POSTGRES_PASSWORD", "locus_password"),
            "HOST": os.getenv("POSTGRES_HOST", "localhost"),
            "PORT": os.getenv("POSTGRES_PORT", "5432"),
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "America/New_York"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

MEDIA_URL = "/media/"
# On Fly.io this points at the persistent volume (e.g. /data/media).
MEDIA_ROOT = Path(os.getenv("MEDIA_ROOT", BASE_DIR / "media"))
# Let Django serve uploaded media when DEBUG is off (single-server deploy with a volume).
SERVE_MEDIA = os.getenv("DJANGO_SERVE_MEDIA", "False").lower() in ("true", "1", "yes")

# Behind a TLS-terminating proxy (Fly.io): trust X-Forwarded-Proto so absolute
# media URLs are built as https:// and secure cookies work.
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# CORS settings for End-User Web Portal (mobile clients use JWT without CORS).
# Never combine CORS_ALLOW_ALL_ORIGINS with CORS_ALLOW_CREDENTIALS.
_DEFAULT_CORS_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173" if DEBUG else ""
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOW_CREDENTIALS = False
CORS_ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("DJANGO_CORS_ALLOWED_ORIGINS", _DEFAULT_CORS_ORIGINS).split(",")
    if origin.strip()
]

# Django REST Framework + JWT
_DRF_AUTH_CLASSES = [
    "rest_framework_simplejwt.authentication.JWTAuthentication",
]
if DEBUG:
    _DRF_AUTH_CLASSES.append("rest_framework.authentication.SessionAuthentication")

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": tuple(_DRF_AUTH_CLASSES),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.ScopedRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {
        "anon": "60/minute",
        "user": "300/minute",
        "auth": "10/minute",
        "invite_join": "10/minute",
    },
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(days=7),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=30),
    "ROTATE_REFRESH_TOKENS": True,
}

# Storage Quota Default (MB), Signed Media TTL, and Per-File Upload Cap
DEFAULT_STORAGE_QUOTA_MB = int(os.getenv("DEFAULT_STORAGE_QUOTA_MB", "500"))
MEDIA_URL_TTL_SECONDS = int(os.getenv("MEDIA_URL_TTL_SECONDS", "3600"))
MAX_UPLOAD_SIZE_MB = int(os.getenv("MAX_UPLOAD_SIZE_MB", "50"))

# Application & Audit Logging:
# - All workers emit structured logs to stdout/stderr (captured by Fly.io / Docker).
# - The `locus` logger also persists audit events into PostgreSQL (`core.AuditLog`),
#   which is multiprocess-safe and viewable in the Django Admin Operations Log Viewer.
AUDIT_LOG_DB_ENABLED = True
AUDIT_LOG_MAX_ROWS = int(os.getenv("AUDIT_LOG_MAX_ROWS", "5000"))

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "[{asctime}] {levelname:<8} [{name}] {message}",
            "style": "{",
            "datefmt": "%Y-%m-%d %H:%M:%S",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
        "audit_db": {
            "class": "core.audit_logging.DatabaseAuditLogHandler",
            "max_rows": AUDIT_LOG_MAX_ROWS,
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "locus": {
            "handlers": ["console", "audit_db"],
            "level": "INFO",
            "propagate": False,
        },
        "django": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}
