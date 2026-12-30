from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework.authentication import BaseAuthentication
from rest_framework.request import Request

from core.exceptions import SessionExpiredError
from voting.models import VoterSession


class VoterSessionAuthentication(BaseAuthentication):
    """DRF authentication adapter reading the verified VoterSession attached by TimedVoterSessionMiddleware."""

    keyword = "Bearer"

    def authenticate(self, request: Request):
        raw_request = getattr(request, "_request", request)
        session = getattr(raw_request, "voter_session", None)
        if not isinstance(session, VoterSession):
            en_msg = "Your voting session has expired. Please scan your fingerprint again."
            ur_msg = "آپ کا ووٹنگ سیشن ختم ہو گیا ہے۔ براہ کرم اپنا فنگر پرنٹ دوبارہ اسکین کریں۔"
            raise SessionExpiredError(
                detail="An active timed voter session is required.",
                code="VOTER_SESSION_EXPIRED",
                accessible_message=en_msg,
                details={
                    "accessible_message_en": en_msg,
                    "accessible_message_ur": ur_msg,
                },
            )
        return (session.voter, session)

    def authenticate_header(self, request: Request) -> str:
        return f'{self.keyword} realm="evoting-voter-booth"'


class VoterSessionAuthenticationScheme(OpenApiAuthenticationExtension):
    target_class = "voting.authentication.VoterSessionAuthentication"
    name = "VoterBearerAuth"

    def get_security_definition(self, auto_schema):
        return {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "OpaqueVoterSessionToken",
            "description": (
                "Timed voting-booth session token issued strictly after WebAuthn fingerprint verification "
                "(Fingerprint-First or CNIC-First). Enforced by TimedVoterSessionMiddleware."
            ),
        }
