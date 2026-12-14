from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone

from accounts.authentication import hash_session_token
from core.enums import ElectionStatus
from voting.models import VoterSession

VOTER_SESSION_PROTECTED_PREFIXES = (
    "/api/v1/voters/session/",
    "/api/v1/voting/ballots/me/",
    "/api/v1/voting/authorizations/",
)
BEARER_PREFIX = "bearer "


def _extract_voter_token(request: HttpRequest) -> str | None:
    auth_header = (request.META.get("HTTP_AUTHORIZATION") or "").strip()
    if auth_header.lower().startswith(BEARER_PREFIX):
        return auth_header[len(BEARER_PREFIX) :].strip() or None
    cookie_name = getattr(settings, "VOTER_SESSION_COOKIE_NAME", "evoting_voter_session")
    return request.COOKIES.get(cookie_name) or None


def _expired_response(request: HttpRequest, *, code: str, message: str, accessible_message: str) -> JsonResponse:
    return JsonResponse(
        {
            "error": {
                "code": code,
                "message": message,
                "accessible_message": accessible_message,
                "details": None,
                "request_id": getattr(request, "request_id", None),
            },
        },
        status=401,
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
            )

        if session.is_revoked:
            return _expired_response(
                request,
                code="VOTER_SESSION_EXPIRED",
                message="Your voting session has been closed or revoked.",
                accessible_message="Your voting session has ended. Please authenticate again if needed.",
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
            )

        if not session.voter.citizen.is_eligible_for_mvp_voting:
            session.revoke(reason="Citizen is no longer eligible to vote.")
            return _expired_response(
                request,
                code="VOTER_SESSION_EXPIRED",
                message="Voter eligibility changed; active session terminated.",
                accessible_message="Your voting session has been terminated due to an eligibility update.",
            )

        if session.voter.election.status != ElectionStatus.OPEN:
            session.revoke(reason="Election is no longer OPEN.")
            return _expired_response(
                request,
                code="VOTER_SESSION_EXPIRED",
                message="The election is no longer open for voting.",
                accessible_message="Voting has closed for this election.",
            )

        session.last_activity_at = timezone.now()
        session.save(update_fields=["last_activity_at", "updated_at"])
        request.voter_session = session
        request.active_voter = session.voter
        return self.get_response(request)
