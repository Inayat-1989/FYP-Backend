import os

from .base import *

DEBUG = False
SECRET_KEY = "test-only-insecure-secret-key-not-for-production"
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "testserver"]

if "DATABASE_URL" not in os.environ:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
        },
    }

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "evoting-test-cache",
    },
}

REST_FRAMEWORK = {
    **REST_FRAMEWORK,
    "DEFAULT_THROTTLE_RATES": {
        "admin_auth": "1000/minute",
        "admin_otp": "1000/minute",
        "voter_auth": "1000/minute",
        "voter_tts": "1000/minute",
        "ballot_auth": "1000/minute",
        "ballot_cast": "1000/minute",
        "ai_assistant": "1000/minute",
    },
}

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
MIN_ELECTION_LEAD_HOURS = 0
ALLOW_SIMULATED_BIOMETRICS = True
AI_BRAIN_PROVIDER = "deterministic"
AI_LLM_PROVIDER = "none"
AI_LLM_FALLBACK_PROVIDER = "none"
