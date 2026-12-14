import hashlib

from django.conf import settings
from django.utils import timezone
from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.request import Request

from accounts.models import AdminSession
from core.exceptions import AuthenticationError, SessionExpiredError

AUTH_HEADER_PARTS = 2


def hash_session_token(raw_token: str) -> str:
    """Compute SHA-256 hex digest for an opaque admin session or challenge token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class AdminSessionAuthentication(BaseAuthentication):
    """Authenticate admin requests exclusively via 3-layer verified AdminSession tokens or cookies."""

    keyword = "Bearer"

    def _extract_raw_token(self, request: Request) -> str | None:
        auth_header = get_authorization_header(request).split()
        if auth_header:
            if len(auth_header) == AUTH_HEADER_PARTS and auth_header[0].lower() == self.keyword.lower().encode():
                try:
                    return auth_header[1].decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise AuthenticationError(
                        detail="Invalid authorization token encoding.",
                        code="INVALID_TOKEN_ENCODING",
                    ) from exc
            raise AuthenticationError(
                detail="Invalid Authorization header format. Expected 'Bearer <token>'.",
                code="INVALID_AUTH_HEADER",
            )

        cookie_name = getattr(settings, "ADMIN_SESSION_COOKIE_NAME", "evoting_admin_session")
        cookie_token = request.COOKIES.get(cookie_name)
        return cookie_token or None

    def authenticate(self, request: Request):
        raw_token = self._extract_raw_token(request)
        if not raw_token:
            return None

        session = (
            AdminSession.objects.select_related("user")
            .filter(token_hash=hash_session_token(raw_token))
            .first()
        )
        if session is None:
            raise AuthenticationError(
                detail="Invalid or unrecognized admin session.",
                code="INVALID_ADMIN_SESSION",
            )

        if session.is_revoked:
            raise SessionExpiredError(
                detail="Admin session has been revoked. Please log in again.",
                code="ADMIN_SESSION_REVOKED",
            )

        if session.is_expired:
            session.revoke(reason="Absolute session timeout exceeded.")
            raise SessionExpiredError(
                detail="Admin session has expired. Please log in again.",
                code="ADMIN_SESSION_EXPIRED",
            )

        if session.is_idle_expired:
            session.revoke(reason="Idle session timeout exceeded.")
            raise SessionExpiredError(
                detail="Admin session expired due to inactivity. Please log in again.",
                code="ADMIN_SESSION_IDLE_EXPIRED",
            )

        if session.is_access_expired:
            raise SessionExpiredError(
                detail="Admin access token has expired. Refresh your session to continue.",
                code="ADMIN_ACCESS_TOKEN_EXPIRED",
            )

        if not session.user.is_active or session.user.is_locked_out:
            session.revoke(reason="Administrative account is inactive or locked.")
            raise AuthenticationError(
                detail="Administrative account is inactive or locked.",
                code="ADMIN_ACCOUNT_INACTIVE_OR_LOCKED",
            )

        session.last_activity_at = timezone.now()
        session.save(update_fields=["last_activity_at", "updated_at"])
        return (session.user, session)

    def authenticate_header(self, request: Request) -> str:
        return f'{self.keyword} realm="evoting-admin-api"'


class AdminSessionAuthenticationScheme(OpenApiAuthenticationExtension):
    """Expose AdminSessionAuthentication cleanly in drf-spectacular OpenAPI docs."""

    target_class = "accounts.authentication.AdminSessionAuthentication"
    name = "AdminBearerAuth"

    def get_security_definition(self, auto_schema):
        return {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "OpaqueAdminSessionToken",
            "description": (
                "Issued only after completing 3-layer admin login "
                "(Password -> Mailpit/SMTP Email OTP -> PIN). "
                "Also accepted via HttpOnly cookie."
            ),
        }
