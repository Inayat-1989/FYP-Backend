import logging
import re
import uuid

from django.http import HttpRequest, HttpResponse, JsonResponse

logger = logging.getLogger("evoting.middleware")

REQUEST_ID_HEADER = "HTTP_X_REQUEST_ID"
RESPONSE_ID_HEADER = "X-Request-ID"
SAFE_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
HTML_PASSTHROUGH_PREFIXES = ("/admin/", "/static/", "/media/")
NO_STORE_PATH_PREFIXES = (
    "/api/v1/accounts/auth/",
    "/api/v1/voters/auth/",
    "/api/v1/voters/session/",
)
CACHEABLE_AUTH_SUBPATHS = ("/api/v1/voters/auth/tts/",)
HTTP_ERROR_STATUS_FLOOR = 400

STATUS_CODE_DEFAULTS: dict[int, tuple[str, str, str]] = {
    400: (
        "BAD_REQUEST",
        "The request could not be processed due to invalid input.",
        "The request format is invalid. Please review and try again.",
    ),
    401: (
        "AUTHENTICATION_FAILED",
        "Authentication credentials were not provided or are invalid.",
        "Please sign in before accessing this resource.",
    ),
    403: (
        "PERMISSION_DENIED",
        "You do not have permission to access this resource.",
        "You are not authorized to perform this action.",
    ),
    404: (
        "NOT_FOUND",
        "The requested endpoint or resource does not exist.",
        "The requested page or API endpoint could not be found.",
    ),
    405: (
        "METHOD_NOT_ALLOWED",
        "The HTTP method is not allowed for this endpoint.",
        "This action is not supported on this endpoint.",
    ),
    500: (
        "INTERNAL_SERVER_ERROR",
        "An unexpected internal server error occurred.",
        "An unexpected system error occurred. Please try again shortly.",
    ),
}


class RequestIDMiddleware:
    """Attach a correlation X-Request-ID and auth no-store headers to every request/response."""

    def __init__(self, get_response):
        """Store the next ASGI/WSGI handler callable."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        incoming = (request.META.get(REQUEST_ID_HEADER) or "").strip()
        request_id = incoming if SAFE_REQUEST_ID_PATTERN.match(incoming) else str(uuid.uuid4())
        request.request_id = request_id
        response = self.get_response(request)
        response[RESPONSE_ID_HEADER] = request_id
        if request.path.startswith(NO_STORE_PATH_PREFIXES) and not request.path.startswith(CACHEABLE_AUTH_SUBPATHS):
            response["Cache-Control"] = "no-store"
            response["Pragma"] = "no-cache"
        return response


class JSONErrorResponseMiddleware:
    """Guarantee every 4xx/5xx error outside /admin/ returns our uniform JSON envelope (even in DEBUG=True)."""

    def __init__(self, get_response):
        """Store the next ASGI/WSGI handler callable."""
        self.get_response = get_response

    def _build_json_error(self, request: HttpRequest, status_code: int) -> JsonResponse:
        code, message, accessible_message = STATUS_CODE_DEFAULTS.get(
            status_code,
            (
                f"HTTP_{status_code}",
                f"Request failed with HTTP status {status_code}.",
                "The request could not be completed. Please try again.",
            ),
        )
        if status_code == 404:  # noqa: PLR2004
            message = f"The requested endpoint '{request.path}' does not exist."
        response = JsonResponse(
            {
                "error": {
                    "code": code,
                    "message": message,
                    "accessible_message": accessible_message,
                    "details": None,
                    "request_id": getattr(request, "request_id", None),
                },
            },
            status=status_code,
        )
        if getattr(request, "request_id", None):
            response[RESPONSE_ID_HEADER] = request.request_id
        return response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if request.path.startswith(HTML_PASSTHROUGH_PREFIXES):
            return self.get_response(request)

        try:
            response = self.get_response(request)
        except Exception:
            logger.exception(
                "Unhandled exception intercepted by JSONErrorResponseMiddleware [request_id=%s, path=%s]",
                getattr(request, "request_id", None),
                request.path,
            )
            return self._build_json_error(request, 500)

        content_type = (response.get("Content-Type") or "").lower()
        if response.status_code >= HTTP_ERROR_STATUS_FLOOR and "application/json" not in content_type:
            return self._build_json_error(request, response.status_code)
        return response
