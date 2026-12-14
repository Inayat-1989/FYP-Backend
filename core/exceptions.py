import logging
from typing import Any

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.response import Response

logger = logging.getLogger("evoting.exceptions")


class DomainError(APIException):
    """Base domain exception producing a structured, accessible, machine-readable JSON error envelope."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "DOMAIN_ERROR"
    default_detail = "The requested operation could not be completed."
    accessible_detail = "The action could not be completed. Please review and try again."

    def __init__(
        self,
        detail: str | None = None,
        code: str | None = None,
        accessible_message: str | None = None,
        status_code: int | None = None,
        details: Any = None,
    ) -> None:
        """Initialize the domain error with optional detail, code, accessible_message, status, and details."""
        if status_code is not None:
            self.status_code = status_code
        self.error_code = code or self.default_code
        self.accessible_message = accessible_message or detail or self.accessible_detail
        self.error_details = details
        super().__init__(detail=detail or self.default_detail, code=self.error_code)


class AuthenticationError(DomainError):
    status_code = status.HTTP_401_UNAUTHORIZED
    default_code = "AUTHENTICATION_FAILED"
    default_detail = "Authentication credentials are invalid or missing."
    accessible_detail = "Sign-in failed. Please verify your credentials and try again."


class SessionExpiredError(AuthenticationError):
    default_code = "SESSION_EXPIRED"
    default_detail = "Your session has expired or been revoked. Please authenticate again."
    accessible_detail = "Your session has ended for security. Please sign in again."


class BiometricVerificationError(AuthenticationError):
    default_code = "BIOMETRIC_VERIFICATION_FAILED"
    default_detail = "Biometric fingerprint verification failed."
    accessible_detail = "Your fingerprint could not be verified. Please place your finger firmly and try again."


class AuthStageViolationError(DomainError):
    status_code = status.HTTP_403_FORBIDDEN
    default_code = "AUTH_STAGE_VIOLATION"
    default_detail = "Previous authentication step must be completed before proceeding."
    accessible_detail = "Please complete the previous sign-in step first."


class RolePrivilegeError(DomainError):
    status_code = status.HTTP_403_FORBIDDEN
    default_code = "INSUFFICIENT_ROLE_PRIVILEGE"
    default_detail = "Your administrative role does not permit this operation."
    accessible_detail = "You do not have permission to perform this action."


class VoterIneligibleError(DomainError):
    status_code = status.HTTP_403_FORBIDDEN
    default_code = "VOTER_INELIGIBLE"
    default_detail = "This citizen is not eligible to vote in the current election."
    accessible_detail = "You are not currently registered as eligible for this election."


class ResourceNotFoundError(DomainError):
    status_code = status.HTTP_404_NOT_FOUND
    default_code = "NOT_FOUND"
    default_detail = "The requested electoral resource could not be found."
    accessible_detail = "The requested record could not be found."


class ImmutabilityViolationError(DomainError):
    status_code = status.HTTP_405_METHOD_NOT_ALLOWED
    default_code = "IMMUTABLE_RECORD"
    default_detail = "This electoral record is immutable and cannot be modified or deleted."
    accessible_detail = "This record is protected and cannot be changed or removed."


class ConflictError(DomainError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "RESOURCE_CONFLICT"
    default_detail = "The requested operation conflicts with the current state of the resource."
    accessible_detail = "This action conflicts with an existing record. Please refresh and check."


class ConcurrentOpenElectionError(ConflictError):
    default_code = "CONCURRENT_OPEN_ELECTION"
    default_detail = "Another election is currently OPEN. Close or suspend it before opening a new one."
    accessible_detail = "Another election is currently open. Close it before opening a new election."


class OverlappingSerialRangeError(ConflictError):
    default_code = "OVERLAPPING_SERIAL_RANGE"
    default_detail = "The voter serial range overlaps an existing polling station serial range."
    accessible_detail = "The voter serial number range overlaps with another polling station range."


class PreconditionFailedError(DomainError):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "PRECONDITION_FAILED"
    default_detail = "Required domain preconditions have not been satisfied."
    accessible_detail = "A required prerequisite check failed before completing this step."


class ReconciliationMismatchError(PreconditionFailedError):
    default_code = "RECONCILIATION_MISMATCH"
    default_detail = "Strict NA vs PA voter reconciliation failed. Fix underlying constituency and block data first."
    accessible_detail = (
        "Election scheduling is blocked because National and Provincial constituency voter counts do not match."
    )


class ElectionFrozenError(PreconditionFailedError):
    default_code = "ELECTION_FROZEN"
    default_detail = "This election configuration is frozen and can no longer be edited."
    accessible_detail = "This election is locked and its configuration can no longer be edited."


class ElectionTransitionError(DomainError):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "INVALID_ELECTION_TRANSITION"
    default_detail = "The requested election status transition is not allowed."
    accessible_detail = "This election cannot move directly to the requested state."


class RateLimitExceededError(DomainError):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    default_code = "RATE_LIMIT_EXCEEDED"
    default_detail = "Too many requests. Please wait before trying again."
    accessible_detail = "Too many attempts were made. Please pause and try again shortly."


class AccountLockedError(RateLimitExceededError):
    default_code = "ACCOUNT_LOCKED"
    default_detail = "Account is temporarily locked due to repeated failed authentication attempts."
    accessible_detail = "This account is temporarily locked. Please wait or contact a Super Admin."


class ServiceUnavailableError(DomainError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_code = "SERVICE_UNAVAILABLE"
    default_detail = "A dependent service is temporarily unavailable. Please try again shortly."
    accessible_detail = "The system is temporarily busy. Please try again in a moment."


def _extract_request_id(context: dict) -> str | None:
    request = context.get("request")
    if request is None:
        return None
    raw_request = getattr(request, "_request", request)
    return getattr(raw_request, "request_id", None) or getattr(request, "request_id", None)


def _build_error_response(
    *,
    code: str,
    message: str,
    accessible_message: str,
    details: object,
    request_id: str | None,
    http_status: int,
) -> Response:
    return Response(
        {
            "error": {
                "code": code.upper(),
                "message": message,
                "accessible_message": accessible_message,
                "details": details,
                "request_id": request_id,
            },
        },
        status=http_status,
    )


def custom_exception_handler(exc: Exception, context: dict) -> Response | None:
    """Format DRF, Django, and DomainError exceptions into a uniform production error envelope."""
    request_id = _extract_request_id(context)

    if isinstance(exc, DjangoValidationError):
        details = exc.message_dict if hasattr(exc, "message_dict") else exc.messages
        return _build_error_response(
            code="VALIDATION_ERROR",
            message="Validation failed for one or more fields.",
            accessible_message="Some entered details are invalid. Please review and try again.",
            details=details,
            request_id=request_id,
            http_status=status.HTTP_400_BAD_REQUEST,
        )

    if isinstance(exc, DjangoPermissionDenied):
        msg = str(exc) or "Permission denied."
        return _build_error_response(
            code="PERMISSION_DENIED",
            message=msg,
            accessible_message=msg,
            details=None,
            request_id=request_id,
            http_status=status.HTTP_403_FORBIDDEN,
        )

    if isinstance(exc, IntegrityError):
        logger.warning("Database integrity conflict [request_id=%s]: %s", request_id, exc)
        return _build_error_response(
            code="RESOURCE_CONFLICT",
            message="The operation conflicted with an existing database constraint.",
            accessible_message="This action could not be saved because of a duplicate or conflicting record.",
            details=None,
            request_id=request_id,
            http_status=status.HTTP_409_CONFLICT,
        )

    from rest_framework.views import exception_handler  # noqa: PLC0415

    response = exception_handler(exc, context)
    if response is None:
        logger.exception("Unhandled server exception [request_id=%s]", request_id)
        return _build_error_response(
            code="INTERNAL_SERVER_ERROR",
            message="An unexpected internal server error occurred.",
            accessible_message="An unexpected system error occurred. Please try again or contact an administrator.",
            details=None,
            request_id=request_id,
            http_status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    error_code = getattr(exc, "error_code", None) or getattr(exc, "default_code", "API_ERROR")
    if isinstance(error_code, str):
        error_code = error_code.upper()

    explicit_details = getattr(exc, "error_details", None)
    if isinstance(response.data, dict) and "detail" in response.data:
        message = str(response.data["detail"])
        details = explicit_details
    elif isinstance(response.data, dict):
        message = "Validation failed for one or more fields."
        details = response.data
    elif isinstance(response.data, list):
        message = "; ".join(str(item) for item in response.data)
        details = response.data
    else:
        message = str(response.data)
        details = explicit_details

    accessible_message = getattr(exc, "accessible_message", None) or message
    response.data = {
        "error": {
            "code": error_code,
            "message": message,
            "accessible_message": accessible_message,
            "details": details,
            "request_id": request_id,
        },
    }
    return response
