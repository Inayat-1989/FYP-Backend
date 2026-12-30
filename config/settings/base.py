from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env(
    DJANGO_DEBUG=(bool, False),
    MIN_ELECTION_LEAD_HOURS=(int, 24),
    VOTER_SESSION_IDLE_MINUTES=(int, 10),
    VOTER_SESSION_MAX_MINUTES=(int, 10),
)

for candidate_env in (BASE_DIR.parent / ".env", BASE_DIR / ".env"):
    if candidate_env.exists():
        environ.Env.read_env(candidate_env)

SECRET_KEY = env(
    "DJANGO_SECRET_KEY",
    default="django-insecure-change-me-in-env-before-production",
)
DEBUG = env("DJANGO_DEBUG")
EXPOSE_API_DOCS = env.bool("EXPOSE_API_DOCS", default=True)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third-party
    "corsheaders",
    "django_filters",
    "drf_spectacular",
    "rest_framework",
    # Local domain apps
    "core",
    "audit",
    "accounts",
    "constituencies",
    "elections",
    "candidates",
    "polling",
    "voters",
    "blind_crypto",
    "ballots",
    "voting",
    "results",
    "imports",
    "governance",
    "ai_assistant",
    "notifications",
]

MIDDLEWARE = [
    "core.middleware.RequestIDMiddleware",
    "core.middleware.JSONErrorResponseMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "voting.middleware.TimedVoterSessionMiddleware",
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
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

AUTH_USER_MODEL = "accounts.AdministrativeUser"

DATABASES = {
    "default": env.db(
        "DATABASE_URL",
        default="postgres://evoting:evoting_dev_password@db:5432/evoting",
    ),
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "media/"
MEDIA_ROOT = Path(env("MEDIA_ROOT", default=str(BASE_DIR / "media")))
PRIVATE_IMPORTS_ROOT = Path(env("PRIVATE_IMPORTS_ROOT", default=str(BASE_DIR / "private_imports")))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# CORS
CORS_ALLOWED_ORIGINS = env.list(
    "CORS_ALLOWED_ORIGINS",
    default=["http://localhost:5173", "http://127.0.0.1:5173"],
)
CORS_ALLOW_CREDENTIALS = True

# Security Headers
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"

# Django REST Framework
REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_CONTENT_NEGOTIATION_CLASS": "core.negotiation.FallbackJSONContentNegotiation",
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "accounts.authentication.AdminSessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ],
    "DEFAULT_PAGINATION_CLASS": "core.pagination.StandardResultsSetPagination",
    "PAGE_SIZE": 25,
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.ScopedRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "admin_auth": env("THROTTLE_ADMIN_AUTH_RATE", default="30/minute"),
        "admin_otp": env("THROTTLE_ADMIN_OTP_RATE", default="20/minute"),
        "voter_auth": env("THROTTLE_VOTER_AUTH_RATE", default="30/minute"),
        "voter_tts": env("THROTTLE_VOTER_TTS_RATE", default="240/minute"),
        "ballot_auth": env("THROTTLE_BALLOT_AUTH_RATE", default="30/minute"),
        "ballot_cast": env("THROTTLE_BALLOT_CAST_RATE", default="30/minute"),
        "ai_assistant": env("THROTTLE_AI_ASSISTANT_RATE", default="60/minute"),
    },
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "core.exceptions.custom_exception_handler",
}

SPECTACULAR_SETTINGS = {
    "TITLE": "E-Voting System for Visually Impaired Voters API",
    "DESCRIPTION": (
        "API-first electronic voting platform with WebAuthn biometrics, "
        "RSA blind-signed anonymous ballots, 3-layer admin auth, and CSV ingestion."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "ENUM_NAME_OVERRIDES": {
        "ElectionStatusEnum": "core.enums.ElectionStatus.choices",
        "AssemblyTypeEnum": "core.enums.AssemblyType.choices",
        "AdminRoleEnum": "core.enums.AdminRole.choices",
        "LanguageCodeEnum": (("en", "English"), ("ur", "Urdu")),
    },
}

# Redis, Cache & Celery
REDIS_URL = env("REDIS_URL", default="redis://redis:6379/0")
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
    },
}
CELERY_BROKER_URL = env("CELERY_BROKER_URL", default="redis://redis:6379/1")
CELERY_RESULT_BACKEND = env("CELERY_RESULT_BACKEND", default="redis://redis:6379/2")
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 300

# Structured Logging
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "structured": {
            "format": "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "structured",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": env("DJANGO_LOG_LEVEL", default="INFO"),
    },
    "loggers": {
        "evoting": {
            "handlers": ["console"],
            "level": env("EVOTING_LOG_LEVEL", default="INFO"),
            "propagate": False,
        },
    },
}

# Email (Mailpit locally; override via .env for SMTP)
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = env("EMAIL_HOST", default="mailpit")
EMAIL_PORT = env.int("EMAIL_PORT", default=1025)
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="noreply@evoting.local")

# Domain Rules & Security
MIN_ELECTION_LEAD_HOURS = env.int("MIN_ELECTION_LEAD_HOURS")
VOTER_SESSION_IDLE_MINUTES = env.int("VOTER_SESSION_IDLE_MINUTES")
VOTER_SESSION_MAX_MINUTES = env.int("VOTER_SESSION_MAX_MINUTES")
VOTER_SESSION_COOKIE_NAME = env("VOTER_SESSION_COOKIE_NAME", default="evoting_voter_session")
CNIC_HMAC_SECRET = env("CNIC_HMAC_SECRET", default="dev-cnic-hmac-secret-change-me")
CNIC_ENCRYPTION_KEY = env("CNIC_ENCRYPTION_KEY", default="")
BLIND_CRYPTO_ENCRYPTION_KEY = env("BLIND_CRYPTO_ENCRYPTION_KEY", default="")

# AI Voice Brain, Grounded LLM, Optional STT & Neural TTS (ADR-021 / EVOT-88)
AI_BRAIN_PROVIDER = env("AI_BRAIN_PROVIDER", default="deterministic")
AI_LLM_PROVIDER = env("AI_LLM_PROVIDER", default="none")
AI_LLM_FALLBACK_PROVIDER = env("AI_LLM_FALLBACK_PROVIDER", default="none")
AI_LLM_PRIMARY_TIMEOUT_SECONDS = env.float("AI_LLM_PRIMARY_TIMEOUT_SECONDS", default=8.0)
AI_LLM_FALLBACK_TIMEOUT_SECONDS = env.float("AI_LLM_FALLBACK_TIMEOUT_SECONDS", default=7.0)
GEMINI_API_KEY = env("GEMINI_API_KEY", default="")
GEMINI_MODEL = env("GEMINI_MODEL", default="gemini-3.5-flash-lite")
OPENAI_API_KEY = env("OPENAI_API_KEY", default="")
OPENAI_MODEL = env("OPENAI_MODEL", default="gpt-4o-mini")
OLLAMA_BASE_URL = env("OLLAMA_BASE_URL", default="http://host.docker.internal:11434")
OLLAMA_MODEL = env("OLLAMA_MODEL", default="qwen2.5:1.5b")
AI_STT_PROVIDER = env("AI_STT_PROVIDER", default="none")
FASTER_WHISPER_MODEL = env("FASTER_WHISPER_MODEL", default="base")
TTS_URDU_VOICE = env("TTS_URDU_VOICE", default="ur-PK-UzmaNeural")
TTS_ENGLISH_VOICE = env("TTS_ENGLISH_VOICE", default="en-GB-SoniaNeural")
TTS_CACHE_MAX_FILES = env.int("TTS_CACHE_MAX_FILES", default=1500)

# WebAuthn / Biometrics (ADR-011)
WEBAUTHN_RP_ID = env("WEBAUTHN_RP_ID", default="localhost")
WEBAUTHN_RP_NAME = env("WEBAUTHN_RP_NAME", default="E-Voting System for Visually Impaired Voters")
WEBAUTHN_ORIGIN = env("WEBAUTHN_ORIGIN", default="http://localhost:5173")
WEBAUTHN_CHALLENGE_TTL_SECONDS = env.int("WEBAUTHN_CHALLENGE_TTL_SECONDS", default=180)
ALLOW_SIMULATED_BIOMETRICS = env.bool("ALLOW_SIMULATED_BIOMETRICS", default=False)

# 3-Layer Admin Authentication & Session Policy (ADR-013)
ADMIN_OTP_EXPIRY_MINUTES = env.int("ADMIN_OTP_EXPIRY_MINUTES", default=5)
ADMIN_OTP_MAX_ATTEMPTS = env.int("ADMIN_OTP_MAX_ATTEMPTS", default=5)
ADMIN_OTP_RESEND_COOLDOWN_SECONDS = env.int("ADMIN_OTP_RESEND_COOLDOWN_SECONDS", default=30)
ADMIN_OTP_MAX_RESENDS = env.int("ADMIN_OTP_MAX_RESENDS", default=3)
ADMIN_PIN_MAX_ATTEMPTS = env.int("ADMIN_PIN_MAX_ATTEMPTS", default=5)
ADMIN_LOGIN_MAX_FAILED_ATTEMPTS = env.int("ADMIN_LOGIN_MAX_FAILED_ATTEMPTS", default=5)
ADMIN_LOGIN_LOCKOUT_MINUTES = env.int("ADMIN_LOGIN_LOCKOUT_MINUTES", default=15)
ADMIN_SESSION_IDLE_MINUTES = env.int("ADMIN_SESSION_IDLE_MINUTES", default=30)
ADMIN_ACCESS_TOKEN_TTL_MINUTES = env.int("ADMIN_ACCESS_TOKEN_TTL_MINUTES", default=15)
ADMIN_SESSION_MAX_HOURS = env.int("ADMIN_SESSION_MAX_HOURS", default=8)
ADMIN_SESSION_COOKIE_NAME = env("ADMIN_SESSION_COOKIE_NAME", default="evoting_admin_session")
ADMIN_REFRESH_COOKIE_NAME = env("ADMIN_REFRESH_COOKIE_NAME", default="evoting_admin_refresh")
