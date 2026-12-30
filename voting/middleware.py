from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone

from accounts.authentication import hash_session_token
from core.enums import AssemblyType, ElectionStatus
from voting.models import VoterSession, VotingParticipation

VOTER_SESSION_PROTECTED_PREFIXES = (
    "/api/v1/voters/session/",
    "/api/v1/voting/ballots/me/",
    "/api/v1/voting/authorizations/",
    "/api/v1/voting/progress/",
)
VOTING_ACTION_PREFIXES = (
    "/api/v1/voting/ballots/me/",
    "/api/v1/voting/authorizations/",
    "/api/v1/voting/progress/",
)
BEARER_PREFIX = "bearer "


def _extract_voter_token(request: HttpRequest) -> str | None:
    auth_header = (request.META.get("HTTP_AUTHORIZATION") or "").strip()
    if auth_header.lower().startswith(BEARER_PREFIX):
        return auth_header[len(BEARER_PREFIX) :].strip() or None
    cookie_name = getattr(settings, "VOTER_SESSION_COOKIE_NAME", "evoting_voter_session")
    return request.COOKIES.get(cookie_name) or None


def _expired_response(
    request: HttpRequest,
    *,
    code: str,
    message: str,
    accessible_message: str,
    accessible_message_ur: str,
) -> JsonResponse:
    return JsonResponse(
        {
            "error": {
                "code": code,
                "message": message,
                "accessible_message": accessible_message,
                "accessible_message_en": accessible_message,
                "accessible_message_ur": accessible_message_ur,
                "details": {
                    "accessible_message_en": accessible_message,
                    "accessible_message_ur": accessible_message_ur,
                },
                "request_id": getattr(request, "request_id", None),
            },
        },
        status=401,
    )


def _both_votes_already_cast_response(request: HttpRequest, session: VoterSession) -> JsonResponse | None:
    if not request.path.startswith(VOTING_ACTION_PREFIXES):
        return None
    cast_assemblies = set(
        VotingParticipation.objects.filter(
            election=session.voter.election,
            voter=session.voter,
        ).values_list("assembly_type", flat=True),
    )
    if AssemblyType.NATIONAL not in cast_assemblies or AssemblyType.PROVINCIAL not in cast_assemblies:
        return None
    session.revoke(reason="Both National and Provincial Assembly votes already cast.")
    en_msg = "You have already cast both your National Assembly and Provincial Assembly votes."
    ur_msg = "آپ قومی اور صوبائی اسمبلی دونوں کے ووٹ پہلے ہی کاسٹ کر چکے ہیں۔"
    return JsonResponse(
        {
            "error": {
                "code": "BOTH_VOTES_ALREADY_CAST",
                "message": "Both NA and PA votes have already been cast for this election.",
                "accessible_message": en_msg,
                "accessible_message_en": en_msg,
                "accessible_message_ur": ur_msg,
                "details": {
                    "accessible_message_en": en_msg,
                    "accessible_message_ur": ur_msg,
                },
                "request_id": getattr(request, "request_id", None),
            },
        },
        status=409,
    )


class TimedVoterSessionMiddleware:
    """Enforce idle and absolute time limits on active voter booth sessions (US-011)."""

    def __init__(self, get_response):
        """Store the next WSGI/ASGI callable."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request.voter_session = None
        request.active_voter = None

        if not request.path.startswith(VOTER_SESSION_PROTECTED_PREFIXES):
            return self.get_response(request)

        raw_token = _extract_voter_token(request)
        if not raw_token:
            return _expired_response(
                request,
                code="VOTER_SESSION_REQUIRED",
                message="An active biometric voter session is required.",
                accessible_message="Please scan your fingerprint on the pre-voting screen to enter the booth.",
                accessible_message_ur=(
                    "ووٹنگ بوتھ میں داخل ہونے کے لیے براہ کرم پہلے اسکرین پر اپنا فنگر پرنٹ اسکین کریں۔"
                ),
            )

        session = (
            VoterSession.objects.select_related(
                "voter",
                "voter__election",
                "voter__citizen",
                "voter__na_election_constituency__constituency",
                "voter__pa_election_constituency__constituency",
            )
            .filter(token_hash=hash_session_token(raw_token))
            .first()
        )
        if session is None:
            return _expired_response(
                request,
                code="VOTER_SESSION_INVALID",
                message="Unrecognized voter session token.",
                accessible_message="Your voting session is invalid. Please scan your fingerprint again.",
                accessible_message_ur="آپ کا ووٹنگ سیشن درست نہیں ہے۔ براہ کرم اپنا فنگر پرنٹ دوبارہ اسکین کریں۔",
            )

        if session.is_revoked:
            return _expired_response(
                request,
                code="VOTER_SESSION_EXPIRED",
                message="Your voting session has been closed or revoked.",
                accessible_message="Your voting session has ended. Please authenticate again if needed.",
                accessible_message_ur="آپ کا ووٹنگ سیشن ختم ہو چکا ہے۔ ضرورت ہو تو براہ کرم دوبارہ تصدیق کروائیں۔",
            )

        if session.is_expired:
            session.revoke(reason="Absolute voter session timeout exceeded.")
            return _expired_response(
                request,
                code="VOTER_SESSION_EXPIRED",
                message="Your voting session exceeded the maximum allowed duration.",
                accessible_message=(
                    "Your voting time limit has expired for security. Please scan your fingerprint again."
                ),
                accessible_message_ur=(
                    "حفاظت کی خاطر آپ کے ووٹنگ سیشن کا وقت ختم ہو گیا ہے۔ براہ کرم اپنا فنگر پرنٹ دوبارہ اسکین کریں۔"
                ),
            )

        if session.is_idle_expired:
            session.revoke(reason="Idle voter session timeout exceeded.")
            return _expired_response(
                request,
                code="VOTER_SESSION_EXPIRED",
                message="Your voting session expired due to inactivity.",
                accessible_message=(
                    "Your voting session timed out due to inactivity. Please scan your fingerprint again."
                ),
                accessible_message_ur=(
                    "کچھ دیر غیر فعال رہنے کی وجہ سے آپ کا ووٹنگ سیشن ختم ہو گیا ہے۔ "
                    "براہ کرم اپنا فنگر پرنٹ دوبارہ اسکین کریں۔"
                ),
            )

        if not session.voter.citizen.is_eligible_for_mvp_voting:
            session.revoke(reason="Citizen is no longer eligible to vote.")
            return _expired_response(
                request,
                code="VOTER_SESSION_EXPIRED",
                message="Voter eligibility changed; active session terminated.",
                accessible_message="Your voting session has been terminated due to an eligibility update.",
                accessible_message_ur="اہلیت کے ریکارڈ میں تبدیلی کی وجہ سے آپ کا ووٹنگ سیشن بند کر دیا گیا ہے۔",
            )

        if session.voter.election.status != ElectionStatus.OPEN:
            session.revoke(reason="Election is no longer OPEN.")
            return _expired_response(
                request,
                code="VOTER_SESSION_EXPIRED",
                message="The election is no longer open for voting.",
                accessible_message="Voting has closed for this election.",
                accessible_message_ur="اس الیکشن کے لیے ووٹنگ بند ہو چکی ہے۔",
            )

        both_cast_resp = _both_votes_already_cast_response(request, session)
        if both_cast_resp is not None:
            return both_cast_resp

        session.last_activity_at = timezone.now()
        session.save(update_fields=["last_activity_at", "updated_at"])
        request.voter_session = session
        request.active_voter = session.voter
        return self.get_response(request)
