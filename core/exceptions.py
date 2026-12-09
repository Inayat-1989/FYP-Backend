from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from rest_framework.views import exception_handler


class DomainError(APIException):
    """Base domain exception producing a structured, accessible API error envelope."""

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
    ) -> None:
        """Initialize the domain error with optional custom detail, code, and status."""
        if status_code is not None:
            self.status_code = status_code
        self.error_code = code or self.default_code
        self.accessible_message = accessible_message or detail or self.accessible_detail
        super().__init__(detail=detail or self.default_detail, code=self.error_code)


class ImmutabilityViolationError(DomainError):
    status_code = status.HTTP_405_METHOD_NOT_ALLOWED
    default_code = "IMMUTABLE_RECORD"
    default_detail = "This electoral record is immutable and cannot be modified or deleted."
    accessible_detail = "This record is protected and cannot be changed or removed."


def custom_exception_handler(exc: Exception, context: dict) -> Response | None:
    """Format DRF and DomainError exceptions into a standard JSON error envelope."""
    response = exception_handler(exc, context)
    if response is None:
        return None

    error_code = getattr(exc, "error_code", None) or getattr(exc, "default_code", "API_ERROR")
    if isinstance(error_code, str):
        error_code = error_code.upper()

    if isinstance(response.data, dict) and "detail" in response.data:
        message = str(response.data["detail"])
        details = None
    elif isinstance(response.data, dict):
        message = "Validation failed for one or more fields."
        details = response.data
    elif isinstance(response.data, list):
        message = "; ".join(str(item) for item in response.data)
        details = response.data
    else:
        message = str(response.data)
        details = None

    accessible_message = getattr(exc, "accessible_message", None) or message
    response.data = {
        "error": {
            "code": error_code,
            "message": message,
            "accessible_message": accessible_message,
            "details": details,
        },
    }
    return response
