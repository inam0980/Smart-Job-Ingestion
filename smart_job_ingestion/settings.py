"""
Django settings for smart_job_ingestion.

Everything that changes between environments (secret key, debug, hosts) and
everything that controls how aggressively we hit external APIs (timeout,
retries, delay) is read from environment variables, so a deployed instance can
be tuned without a code change. See .env.example for the full list.
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Load .env if present. In production (Render) the platform injects real
# environment variables instead, and load_dotenv simply finds no file.
load_dotenv(BASE_DIR / ".env")


def env_bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def env_int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def env_list(name, default=""):
    raw = os.getenv(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


# --------------------------------------------------------------------------
# Core
# --------------------------------------------------------------------------

# Dev fallback only. Deployments must set SECRET_KEY; the guard below refuses
# to start with the insecure default once DEBUG is off.
SECRET_KEY = os.getenv("SECRET_KEY", "django-insecure-dev-only-do-not-use-in-production")

DEBUG = env_bool("DEBUG", False)

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "localhost,127.0.0.1")

# Render exposes the public hostname at runtime, so add it automatically and a
# deploy will not break just because ALLOWED_HOSTS was not updated by hand.
RENDER_HOSTNAME = os.getenv("RENDER_EXTERNAL_HOSTNAME")
if RENDER_HOSTNAME:
    ALLOWED_HOSTS.append(RENDER_HOSTNAME)

# CSRF needs the scheme-qualified origin for the POST /api/ingest/ call.
CSRF_TRUSTED_ORIGINS = [
    f"https://{host}" for host in ALLOWED_HOSTS if host not in {"localhost", "127.0.0.1", "*"}
]

if not DEBUG and SECRET_KEY.startswith("django-insecure-"):
    raise RuntimeError(
        "SECRET_KEY must be set to a real value when DEBUG=False. "
        "Copy .env.example to .env and set it."
    )


# --------------------------------------------------------------------------
# Applications
# --------------------------------------------------------------------------

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "jobs",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # WhiteNoise serves static files in production without a separate web
    # server, which is what the Render free tier gives us.
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "smart_job_ingestion.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "smart_job_ingestion.wsgi.application"
ASGI_APPLICATION = "smart_job_ingestion.asgi.application"


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.getenv("SQLITE_PATH", BASE_DIR / "db.sqlite3"),
        "OPTIONS": {
            # SQLite locks the whole database on write. Ingestion writes in bulk
            # while a user may be browsing, so wait instead of failing at once.
            "timeout": 20,
        },
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# --------------------------------------------------------------------------
# Auth / i18n
# --------------------------------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True


# --------------------------------------------------------------------------
# Static files
# --------------------------------------------------------------------------

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Hashed, compressed static files are only useful in production, and they
# require `collectstatic` to have run. The test runner does not run it, so tests
# and local development use the plain storage instead of failing to render a
# template because no manifest exists yet.
RUNNING_TESTS = "test" in sys.argv

STATICFILES_STORAGE_BACKEND = (
    "django.contrib.staticfiles.storage.StaticFilesStorage"
    if DEBUG or RUNNING_TESTS
    else "smart_job_ingestion.storage.ForgivingManifestStaticFilesStorage"
)

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": STATICFILES_STORAGE_BACKEND},
}


# --------------------------------------------------------------------------
# Ingestion configuration
#
# These are the knobs that make ingestion responsible: every outbound request is
# bounded by REQUEST_TIMEOUT, retried at most MAX_RETRIES times with exponential
# backoff, and paced by REQUEST_DELAY between calls.
# --------------------------------------------------------------------------

REQUEST_TIMEOUT = env_int("REQUEST_TIMEOUT", 10)            # seconds per HTTP request
MAX_RETRIES = env_int("MAX_RETRIES", 3)                     # total attempts per source
REQUEST_DELAY = env_float("REQUEST_DELAY", 1.0)             # seconds between requests
RETRY_BACKOFF_FACTOR = env_float("RETRY_BACKOFF_FACTOR", 2.0)
INGESTION_PAGE_LIMIT = env_int("INGESTION_PAGE_LIMIT", 2)   # pages fetched per run

# Identifies this app to the APIs we call, as a courtesy so their operators can
# see where the traffic comes from. This is not fingerprint spoofing.
USER_AGENT = os.getenv("USER_AGENT", "SmartJobIngestion/1.0 (technical assessment project)")

ARBEITNOW_API_URL = os.getenv("ARBEITNOW_API_URL", "https://www.arbeitnow.com/api/job-board-api")
REMOTIVE_API_URL = os.getenv("REMOTIVE_API_URL", "https://remotive.com/api/remote-jobs")

# Greenhouse publishes one JSON feed per company board, so the source needs a
# list of boards rather than a single endpoint.
GREENHOUSE_API_URL = os.getenv(
    "GREENHOUSE_API_URL", "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
)
GREENHOUSE_BOARDS = env_list("GREENHOUSE_BOARDS", "gitlab,figma,duolingo,robinhood,dropbox")

# Order of the fallback chain, first entry is primary. Overridable so a host
# that cannot reach one of the sources can put a reachable one first without a
# code change - see README section 15b.
INGESTION_SOURCES = env_list("INGESTION_SOURCES", "arbeitnow,greenhouse,remotive")


# --------------------------------------------------------------------------
# Logging
#
# Ingestion failures must be visible: a source that quietly returns nothing is
# the hardest kind of bug to notice, so every source error is logged.
# --------------------------------------------------------------------------

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {"format": "[{asctime}] {levelname} {name}: {message}", "style": "{"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "standard"},
    },
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {
        "jobs": {
            "handlers": ["console"],
            "level": os.getenv("LOG_LEVEL", "INFO"),
            "propagate": False,
        },
    },
}


# --------------------------------------------------------------------------
# Production hardening (only applied when DEBUG is off)
# --------------------------------------------------------------------------

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", True)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"
    # One hour rather than a year: HSTS is hard to undo, and a short max-age
    # still protects real users while letting a misconfiguration self-heal.
    SECURE_HSTS_SECONDS = env_int("SECURE_HSTS_SECONDS", 3600)
