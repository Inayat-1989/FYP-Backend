from django.db import connections
from django.db.utils import OperationalError
from django.http import HttpRequest, HttpResponsePermanentRedirect, JsonResponse
from django.urls import Resolver404, resolve
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView


def _json_error_payload(
    *,
    request: HttpRequest,
    code: str,
    message: str,
    accessible_message: str,
    http_status: int,
) -> JsonResponse:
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
        status=http_status,
    )


def json_bad_request(request: HttpRequest, exception=None) -> JsonResponse:
    return _json_error_payload(
        request=request,
        code="BAD_REQUEST",
        message="The request could not be understood due to malformed syntax.",
        accessible_message="The request format is invalid. Please check your input and try again.",
        http_status=status.HTTP_400_BAD_REQUEST,
    )


def json_permission_denied(request: HttpRequest, exception=None) -> JsonResponse:
    return _json_error_payload(
        request=request,
        code="PERMISSION_DENIED",
        message="You do not have permission to access this resource.",
        accessible_message="You are not authorized to access this page or resource.",
        http_status=status.HTTP_403_FORBIDDEN,
    )


def json_page_not_found(request: HttpRequest, exception=None) -> JsonResponse:
    return _json_error_payload(
        request=request,
        code="NOT_FOUND",
        message=f"The requested resource '{request.path}' was not found.",
        accessible_message="The page or resource you requested does not exist.",
        http_status=status.HTTP_404_NOT_FOUND,
    )


def json_server_error(request: HttpRequest) -> JsonResponse:
    return _json_error_payload(
        request=request,
        code="INTERNAL_SERVER_ERROR",
        message="An unexpected internal server error occurred.",
        accessible_message="An unexpected system error occurred. Please try again shortly.",
        http_status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


class ServiceIndexView(APIView):
    """Safe direct-link landing response for /, /api/, and /api/v1/."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    @extend_schema(
        tags=["System"],
        summary="API service index",
        description="Returns non-sensitive service metadata and discovery links for health and OpenAPI docs.",
        responses={200: dict},
    )
    def get(self, request: Request) -> Response:
        return Response(
            {
                "service": "evoting-backend",
                "version": "1.0.0",
                "status": "ok",
                "links": {
                    "health": "/api/v1/health/",
                    "docs": "/api/docs/",
                    "schema": "/api/schema/",
                },
            },
            status=status.HTTP_200_OK,
        )


class ApiNotFoundView(APIView):
    """Global JSON 404 fallback so unknown routes never return Django HTML error pages (even in DEBUG=True)."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    schema = None

    def _maybe_redirect_trailing_slash(self, request: Request) -> HttpResponsePermanentRedirect | None:
        if request.method not in {"GET", "HEAD"} or request.path.endswith("/"):
            return None
        candidate_path = f"{request.path}/"
        try:
            match = resolve(candidate_path)
        except Resolver404:
            return None
        if match.url_name == "global-not-found":
            return None
        query = request.META.get("QUERY_STRING", "")
        target = f"{candidate_path}?{query}" if query else candidate_path
        return HttpResponsePermanentRedirect(target)

    def _not_found(self, request: Request) -> Response:
        raw_request = getattr(request, "_request", request)
        return Response(
            {
                "error": {
                    "code": "NOT_FOUND",
                    "message": f"The requested endpoint '{request.path}' does not exist.",
                    "accessible_message": "The requested page or API endpoint could not be found.",
                    "details": None,
                    "request_id": getattr(raw_request, "request_id", None),
                },
            },
            status=status.HTTP_404_NOT_FOUND,
        )

    def get(self, request: Request, *args, **kwargs):
        redirect_resp = self._maybe_redirect_trailing_slash(request)
        if redirect_resp is not None:
            return redirect_resp
        return self._not_found(request)

    def head(self, request: Request, *args, **kwargs):
        redirect_resp = self._maybe_redirect_trailing_slash(request)
        if redirect_resp is not None:
            return redirect_resp
        return self._not_found(request)

    def post(self, request: Request, *args, **kwargs) -> Response:
        return self._not_found(request)

    def put(self, request: Request, *args, **kwargs) -> Response:
        return self._not_found(request)

    def patch(self, request: Request, *args, **kwargs) -> Response:
        return self._not_found(request)

    def delete(self, request: Request, *args, **kwargs) -> Response:
        return self._not_found(request)


class HealthCheckView(APIView):
    """Readiness probe reporting database connectivity for local and Docker setups."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    @extend_schema(
        tags=["System"],
        summary="Service health check",
        description="Checks application responsiveness and primary database connectivity.",
        responses={200: dict, 503: dict},
    )
    def get(self, request: Request) -> Response:
        db_ok = True
        try:
            with connections["default"].cursor() as cursor:
                cursor.execute("SELECT 1")
        except OperationalError:
            db_ok = False

        http_status = status.HTTP_200_OK if db_ok else status.HTTP_503_SERVICE_UNAVAILABLE
        return Response(
            {
                "status": "ok" if db_ok else "degraded",
                "database": "connected" if db_ok else "unavailable",
                "service": "evoting-backend",
            },
            status=http_status,
        )
