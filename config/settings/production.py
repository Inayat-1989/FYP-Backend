from django.core.exceptions import ImproperlyConfigured

from .base import *

DEBUG = False
EXPOSE_API_DOCS = env.bool("EXPOSE_API_DOCS", default=False)
MIN_ELECTION_LEAD_HOURS = env.int("MIN_ELECTION_LEAD_HOURS", default=24)

SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
X_FRAME_OPTIONS = "DENY"
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=True)
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")


def _validate_production_secrets() -> None:
    """Fail fast at startup if required production cryptographic secrets are missing or insecure."""
    secret_key = (SECRET_KEY or "").strip()
    if not secret_key or secret_key.lower().startswith(("django-insecure", "change-me")):
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY must be set to a strong non-default secret in production.",
        )

    cnic_hmac = (CNIC_HMAC_SECRET or "").strip()
    if not cnic_hmac or cnic_hmac == "dev-cnic-hmac-secret-change-me":
        raise ImproperlyConfigured(
            "CNIC_HMAC_SECRET must be set to a non-default production secret.",
        )

    if not (CNIC_ENCRYPTION_KEY or "").strip():
        raise ImproperlyConfigured(
            "CNIC_ENCRYPTION_KEY must be configured in production.",
        )

    if not (BLIND_CRYPTO_ENCRYPTION_KEY or "").strip():
        raise ImproperlyConfigured(
            "BLIND_CRYPTO_ENCRYPTION_KEY must be configured in production.",
        )


_validate_production_secrets()
