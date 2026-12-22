"""Minimal Django settings for the funcache test suite."""
import os

SECRET_KEY = "funcache-tests"
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "funcache",
    "tests",
]

DATABASES = {
    "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"},
    "other": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"},
}

# Overridable so that a subprocess can share a cache with the test process.
CACHES = {
    "default": {
        "BACKEND": os.environ.get(
            "FUNCACHE_TEST_CACHE_BACKEND",
            "django.core.cache.backends.locmem.LocMemCache",
        ),
        "LOCATION": os.environ.get("FUNCACHE_TEST_CACHE_LOCATION", "funcache-tests"),
    }
}
