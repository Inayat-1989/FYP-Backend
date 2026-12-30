import logging
from typing import Any

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.response import Response

logger = logging.getLogger("evoting.exceptions")

# Single Source of Truth for Bilingual Voter-Safe Error Messages (EN + UR).
# Guarantees Urdu TTS NEVER receives an untranslated English error message.
BILINGUAL_ERROR_CATALOG: dict[str, tuple[str, str]] = {
    "CITIZEN_NOT_FOUND": (
        "This CNIC number was not found in the voter register. Please check your 13 digits and try again.",
        "یہ شناختی کارڈ نمبر ووٹر ریکارڈ میں موجود نہیں ہے۔ براہ کرم اپنا تیرہ ہندسوں کا نمبر چیک کر کے دوبارہ درج کریں۔",  # noqa: E501
    ),
    "CITIZEN_NOT_DISABLED_MVP": (
        "Sorry, this CNIC is not registered as a visually impaired or eligible voter for this booth.",
        "معذرت، آپ کا شناختی کارڈ بصارت سے محروم یا معذور ووٹر کے طور پر درج نہیں ہے، اس لیے آپ لاگ ان نہیں کر سکتے۔",
    ),
    "CITIZEN_DECEASED": (
        "This CNIC record is marked deceased and cannot be used to sign in.",
        "یہ شناختی کارڈ ریکارڈ وفات شدہ کے طور پر درج ہے، اس لیے لاگ ان ممکن نہیں۔",
    ),
    "CITIZEN_CIVIL_STATUS_INACTIVE": (
        "This CNIC record is currently inactive or suspended and cannot be used to sign in.",
        "یہ شناختی کارڈ ریکارڈ فی الحال غیر فعال یا معطل ہے، اس لیے لاگ ان ممکن نہیں۔",
    ),
    "CNIC_REQUIRED": (
        "Please enter your 13-digit CNIC number before continuing.",
        "آگے بڑھنے سے پہلے براہ کرم اپنا تیرہ ہندسوں کا شناختی کارڈ نمبر درج کریں۔",
    ),
    "BOTH_VOTES_ALREADY_CAST": (
        "You have already cast both your National Assembly and Provincial Assembly votes in this election.",
        "آپ اس الیکشن میں قومی اور صوبائی اسمبلی دونوں کے ووٹ پہلے ہی ڈال چکے ہیں۔",
    ),
    "BIOMETRIC_NOT_ENROLLED": (
        "Your fingerprint is not enrolled on this booth yet. Please ask the polling officer to enroll it.",
        "آپ کا فنگر پرنٹ ابھی رجسٹر نہیں ہوا۔ براہ کرم پولنگ افسر سے اپنا فنگر پرنٹ رجسٹر کروائیں۔",
    ),
    "BIOMETRIC_CREDENTIAL_NOT_FOUND": (
        "Your enrolled fingerprint credential was not found. Please ask the polling officer for assistance.",
        "آپ کا رجسٹرڈ فنگر پرنٹ ریکارڈ نہیں مل سکا۔ براہ کرم پولنگ افسر سے مدد لیں۔",
    ),
    "BIOMETRIC_CREDENTIAL_REQUIRED": (
        "Fingerprint verification is required to sign in. Please place your finger on the sensor.",
        "لاگ ان کے لیے فنگر پرنٹ کی تصدیق ضروری ہے۔ براہ کرم اپنی انگلی سینسر پر رکھیں۔",
    ),
    "BIOMETRIC_VERIFICATION_FAILED": (
        "Your fingerprint could not be verified. Please place your finger firmly and try again.",
        "آپ کے فنگر پرنٹ کی تصدیق نہ ہو سکی۔ براہ کرم اپنی انگلی اچھی طرح رکھ کر دوبارہ کوشش کریں۔",
    ),
    "BIOMETRIC_ASSERTION_FAILED": (
        "Your fingerprint could not be verified. Please place your finger firmly and try again.",
        "آپ کے فنگر پرنٹ کی تصدیق نہ ہو سکی۔ براہ کرم اپنی انگلی اچھی طرح رکھ کر دوبارہ کوشش کریں۔",
    ),
    "WEBAUTHN_ASSERTION_FAILED": (
        "Your fingerprint scan could not be verified. Please place your finger firmly and try again.",
        "آپ کے فنگر پرنٹ اسکین کی تصدیق نہ ہو سکی۔ براہ کرم اپنی انگلی اچھی طرح رکھ کر دوبارہ کوشش کریں۔",
    ),
    "WEBAUTHN_ATTESTATION_FAILED": (
        "Fingerprint enrollment could not be verified. Please try scanning the fingerprint again.",
        "فنگر پرنٹ کی رجسٹریشن کی تصدیق نہ ہو سکی۔ براہ کرم دوبارہ اسکین کریں۔",
    ),
    "BIOMETRIC_REPLAY_DETECTED": (
        "A biometric security anomaly was detected. Please contact the polling officer immediately.",
        "فنگر پرنٹ کی حفاظت میں مسئلہ پایا گیا ہے۔ براہ کرم فوراً پولنگ افسر سے رابطہ کریں۔",
    ),
    "BALLOT_TOKEN_REPLAY": (
        "This anonymous ballot token has already been used and cannot be submitted again.",
        "یہ خفیہ ووٹ ٹوکن پہلے ہی استعمال ہو چکا ہے اور دوبارہ جمع نہیں کیا جا سکتا۔",
    ),
    "CANDIDATE_CONSTITUENCY_MISMATCH": (
        "The selected candidate does not belong to your assigned constituency.",
        "منتخب امیدوار آپ کے مقررہ حلقے سے تعلق نہیں رکھتا۔",
    ),
    "EMPTY_AUDIO": (
        "No speech was detected in the audio clip. Please speak clearly and try again.",
        "آڈیو کلپ میں کوئی آواز ریکارڈ نہیں ہوئی۔ براہ کرم واضح آواز میں دوبارہ بولیں۔",
    ),
    "AUDIO_TOO_LARGE": (
        "The voice recording was too long. Please speak a shorter command and try again.",
        "آواز کی ریکارڈنگ بہت طویل تھی۔ براہ کرم مختصر جملہ بول کر دوبارہ کوشش کریں۔",
    ),
    "NO_OPEN_ELECTION": (
        "No election is currently open for voting. Please wait for the polling officer.",
        "اس وقت کوئی الیکشن ووٹنگ کے لیے کھلا نہیں ہے۔ براہ کرم پولنگ افسر کا انتظار کریں۔",
    ),
    "ELECTION_NOT_OPEN": (
        "Voting is not currently open for this election.",
        "اس الیکشن میں فی الحال ووٹنگ کھلی نہیں ہے۔",
    ),
    "VOTER_INELIGIBLE": (
        "You are not currently registered as eligible for this election.",
        "آپ فی الحال اس الیکشن کے لیے اہل ووٹر کے طور پر درج نہیں ہیں۔",
    ),
    "SESSION_EXPIRED": (
        "Your voting session has ended for security. Please sign in again.",
        "حفاظت کی خاطر آپ کا ووٹنگ سیشن ختم ہو گیا ہے۔ براہ کرم دوبارہ لاگ ان کریں۔",
    ),
    "AUTHENTICATION_FAILED": (
        "Sign-in failed. Please verify your details and try again.",
        "لاگ ان ناکام ہو گیا۔ براہ کرم اپنی معلومات چیک کر کے دوبارہ کوشش کریں۔",
    ),
    "NOT_AUTHENTICATED": (
        "Please sign in first before continuing.",
        "آگے بڑھنے سے پہلے براہ کرم لاگ ان کریں۔",
    ),
    "AUTH_STAGE_VIOLATION": (
        "Please complete the previous sign-in step first.",
        "براہ کرم پہلے پچھلا تصدیقی مرحلہ مکمل کریں۔",
    ),
    "ALREADY_VOTED": (
        "Your vote has already been recorded for this assembly.",
        "اس اسمبلی کے لیے آپ کا ووٹ پہلے ہی درج ہو چکا ہے۔",
    ),
    "BALLOT_ALREADY_AUTHORIZED": (
        "Your ballot for this assembly has already been issued.",
        "اس اسمبلی کے لیے آپ کا بیلٹ پہلے ہی جاری ہو چکا ہے۔",
    ),
    "BALLOT_ALREADY_CAST": (
        "This ballot has already been cast.",
        "یہ ووٹ پہلے ہی کاسٹ کیا جا چکا ہے۔",
    ),
    "INVALID_BLIND_SIGNATURE": (
        "Ballot security verification failed. Please retry casting your vote.",
        "ووٹ کی حفاظتی تصدیق ناکام ہو گئی۔ براہ کرم دوبارہ کوشش کریں۔",
    ),
    "VALIDATION_ERROR": (
        "Some entered details are invalid. Please review and try again.",
        "درج کی گئی معلومات درست نہیں ہیں۔ براہ کرم چیک کر کے دوبارہ کوشش کریں۔",
    ),
    "RATE_LIMIT_EXCEEDED": (
        "Too many attempts were made. Please pause a moment and try again.",
        "بہت زیادہ کوششیں کی گئی ہیں۔ براہ کرم تھوڑا انتظار کر کے دوبارہ کوشش کریں۔",
    ),
    "THROTTLED": (
        "Too many attempts were made. Please pause a moment and try again.",
        "بہت زیادہ کوششیں کی گئی ہیں۔ براہ کرم تھوڑا انتظار کر کے دوبارہ کوشش کریں۔",
    ),
    "ACCOUNT_LOCKED": (
        "This account is temporarily locked. Please wait or contact a polling officer.",
        "یہ اکاؤنٹ عارضی طور پر بند ہے۔ براہ کرم انتظار کریں یا پولنگ افسر سے رابطہ کریں۔",
    ),
    "PERMISSION_DENIED": (
        "You do not have permission to perform this action.",
        "آپ کو اس عمل کی اجازت نہیں ہے۔",
    ),
    "INSUFFICIENT_ROLE_PRIVILEGE": (
        "You do not have permission to perform this action.",
        "آپ کو اس عمل کی اجازت نہیں ہے۔",
    ),
    "NOT_FOUND": (
        "The requested record could not be found.",
        "مطلوبہ ریکارڈ نہیں مل سکا۔",
    ),
    "RESOURCE_CONFLICT": (
        "This action conflicts with an existing record. Please refresh and check.",
        "یہ عمل موجودہ ریکارڈ سے متصادم ہے۔ براہ کرم دوبارہ چیک کریں۔",
    ),
    "IMMUTABLE_RECORD": (
        "This record is protected and cannot be changed or removed.",
        "یہ ریکارڈ محفوظ ہے اور اسے تبدیل یا حذف نہیں کیا جا سکتا۔",
    ),
    "ELECTION_FROZEN": (
        "This election is locked and cannot be edited.",
        "یہ الیکشن مقفل ہے اور اس میں تبدیلی ممکن نہیں۔",
    ),
    "TTS_SYNTHESIS_UNAVAILABLE": (
        "Voice audio is temporarily busy. Please try again in a moment.",
        "آواز کا نظام عارضی طور پر مصروف ہے۔ براہ کرم لمحے بعد دوبارہ کوشش کریں۔",
    ),
    "SERVICE_UNAVAILABLE": (
        "The system is temporarily busy. Please try again in a moment.",
        "نظام عارضی طور پر مصروف ہے۔ براہ کرم لمحے بعد دوبارہ کوشش کریں۔",
    ),
    "INTERNAL_SERVER_ERROR": (
        "An unexpected system error occurred. Please try again or ask the polling officer.",
        "نظام میں غیر متوقع خرابی پیش آئی ہے۔ براہ کرم دوبارہ کوشش کریں یا پولنگ افسر سے مدد لیں۔",
    ),
}

DEFAULT_URDU_ERROR_FALLBACK = "معذرت، یہ عمل مکمل نہ ہو سکا۔ براہ کرم دوبارہ کوشش کریں یا پولنگ افسر سے مدد لیں۔"


def _resolve_bilingual_messages(
    *,
    code: str,
    accessible_message: str,
    details: object,
) -> tuple[str, str]:
    normalized = code.upper()
    explicit_en = (
        details.get("accessible_message_en").strip()
        if isinstance(details, dict) and isinstance(details.get("accessible_message_en"), str)
        else ""
    )
    explicit_ur = (
        details.get("accessible_message_ur").strip()
        if isinstance(details, dict) and isinstance(details.get("accessible_message_ur"), str)
        else ""
    )
    catalog_entry = BILINGUAL_ERROR_CATALOG.get(normalized)
    en_msg = explicit_en or (catalog_entry[0] if catalog_entry else accessible_message) or accessible_message
    ur_msg = explicit_ur or (catalog_entry[1] if catalog_entry else DEFAULT_URDU_ERROR_FALLBACK)
    return en_msg, ur_msg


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
    accessible_en, accessible_ur = _resolve_bilingual_messages(
        code=code,
        accessible_message=accessible_message,
        details=details,
    )
    return Response(
        {
            "error": {
                "code": code.upper(),
                "message": message,
                "accessible_message": accessible_message,
                "accessible_message_en": accessible_en,
                "accessible_message_ur": accessible_ur,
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
    accessible_en, accessible_ur = _resolve_bilingual_messages(
        code=str(error_code),
        accessible_message=accessible_message,
        details=details,
    )
    response.data = {
        "error": {
            "code": error_code,
            "message": message,
            "accessible_message": accessible_message,
            "accessible_message_en": accessible_en,
            "accessible_message_ur": accessible_ur,
            "details": details,
            "request_id": request_id,
        },
    }
    return response
