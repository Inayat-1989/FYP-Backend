from django.conf import settings
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import generics, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import AdminSession
from accounts.permissions import (
    BlockDeletePermission,
    CanManageAdminAccount,
    IsAuthenticatedAdmin,
    IsSuperAdminOrAbove,
)
from accounts.selectors import (
    get_admin_accounts_queryset,
    get_admin_dashboard_summary,
    get_user_sessions_queryset,
)
from accounts.serializers import (
    AdminAccountCreateSerializer,
    AdminAccountUpdateSerializer,
    AdminActionStatusSerializer,
    AdminDashboardSummarySerializer,
    AdministrativeUserSerializer,
    AdminMeResponseSerializer,
    AdminOTPResendSerializer,
    AdminOTPVerifyResponseSerializer,
    AdminOTPVerifySerializer,
    AdminPasswordLoginResponseSerializer,
    AdminPasswordLoginSerializer,
    AdminPINLoginResponseSerializer,
    AdminPINVerifySerializer,
    AdminResetPINSerializer,
    AdminRevokeAllSessionsSerializer,
    AdminSelfChangePINSerializer,
    AdminSessionSerializer,
    AdminTokenRefreshSerializer,
)
from accounts.services import (
    change_own_pin,
    create_admin_account,
    initiate_password_login,
    refresh_admin_session,
    resend_otp_challenge,
    reset_admin_pin,
    revoke_user_sessions,
    unlock_admin_account,
    update_admin_account,
    verify_otp_challenge,
    verify_pin_and_issue_session,
)
from audit.services import record_audit_event
from core.exceptions import DomainError
from core.mixins import NonDeletableViewSetMixin, get_client_ip, get_user_agent


class AdminPasswordLoginView(APIView):
    """Layer 1 of 3-layer admin login: verify password and send Email OTP (Mailpit/SMTP)."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_scope = "admin_auth"

    @extend_schema(
        tags=["Admin Auth (3-Layer)"],
        summary="Layer 1: Admin Password Verification & Email OTP Dispatch",
        request=AdminPasswordLoginSerializer,
        responses={200: AdminPasswordLoginResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = AdminPasswordLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = initiate_password_login(
            identifier=serializer.validated_data["identifier"],
            password=serializer.validated_data["password"],
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(
            AdminPasswordLoginResponseSerializer(payload).data,
            status=status.HTTP_200_OK,
        )


class AdminOTPResendView(APIView):
    """Resend Layer-2 Email OTP with cooldown and resend cap."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_scope = "admin_otp"

    @extend_schema(
        tags=["Admin Auth (3-Layer)"],
        summary="Layer 2 Helper: Resend Email OTP",
        request=AdminOTPResendSerializer,
        responses={200: AdminPasswordLoginResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = AdminOTPResendSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = resend_otp_challenge(
            challenge_token=serializer.validated_data["challenge_token"],
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(
            AdminPasswordLoginResponseSerializer(payload).data,
            status=status.HTTP_200_OK,
        )


class AdminOTPVerifyView(APIView):
    """Layer 2 of 3-layer admin login: verify time-limited Email OTP."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_scope = "admin_otp"

    @extend_schema(
        tags=["Admin Auth (3-Layer)"],
        summary="Layer 2: Verify Email OTP",
        request=AdminOTPVerifySerializer,
        responses={200: AdminOTPVerifyResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = AdminOTPVerifySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = verify_otp_challenge(
            challenge_token=serializer.validated_data["challenge_token"],
            otp_code=serializer.validated_data["otp_code"],
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(
            AdminOTPVerifyResponseSerializer(payload).data,
            status=status.HTTP_200_OK,
        )


def _attach_admin_auth_cookies(
    response: Response,
    *,
    raw_access_token: str,
    raw_refresh_token: str,
) -> Response:
    access_cookie = getattr(settings, "ADMIN_SESSION_COOKIE_NAME", "evoting_admin_session")
    refresh_cookie = getattr(settings, "ADMIN_REFRESH_COOKIE_NAME", "evoting_admin_refresh")
    access_max_age = getattr(settings, "ADMIN_ACCESS_TOKEN_TTL_MINUTES", 15) * 60
    refresh_max_age = getattr(settings, "ADMIN_SESSION_MAX_HOURS", 8) * 3600
    response.set_cookie(
        key=access_cookie,
        value=raw_access_token,
        max_age=access_max_age,
        httponly=True,
        secure=not settings.DEBUG,
        samesite="Lax",
    )
    response.set_cookie(
        key=refresh_cookie,
        value=raw_refresh_token,
        max_age=refresh_max_age,
        httponly=True,
        secure=not settings.DEBUG,
        samesite="Lax",
    )
    response["Cache-Control"] = "no-store"
    return response


class AdminPINVerifyView(APIView):
    """Layer 3 of 3-layer admin login: verify PIN and issue active revocable AdminSession."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_scope = "admin_auth"

    @extend_schema(
        tags=["Admin Auth (3-Layer)"],
        summary="Layer 3: Verify Admin PIN & Issue Access (15m) + Refresh (8h) Tokens",
        request=AdminPINVerifySerializer,
        responses={200: AdminPINLoginResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = AdminPINVerifySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        session, raw_access_token, raw_refresh_token = verify_pin_and_issue_session(
            challenge_token=serializer.validated_data["challenge_token"],
            pin=serializer.validated_data["pin"],
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        response_data = {
            "access_token": raw_access_token,
            "refresh_token": raw_refresh_token,
            "token_type": "Bearer",
            "session_id": session.id,
            "access_expires_at": session.access_expires_at or session.expires_at,
            "expires_at": session.expires_at,
            "user": session.user,
        }
        response = Response(
            AdminPINLoginResponseSerializer(response_data).data,
            status=status.HTTP_200_OK,
        )
        return _attach_admin_auth_cookies(
            response,
            raw_access_token=raw_access_token,
            raw_refresh_token=raw_refresh_token,
        )


class AdminTokenRefreshView(APIView):
    """Rotate short-lived admin access token (15m) using revocable refresh token or cookie (EVOT-65)."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_scope = "admin_auth"

    @extend_schema(
        tags=["Admin Auth (3-Layer)"],
        summary="Rotate Admin Access & Refresh Tokens",
        request=AdminTokenRefreshSerializer,
        responses={200: AdminPINLoginResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = AdminTokenRefreshSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        refresh_cookie = getattr(settings, "ADMIN_REFRESH_COOKIE_NAME", "evoting_admin_refresh")
        raw_refresh = serializer.validated_data.get("refresh_token") or request.COOKIES.get(refresh_cookie, "")
        session, new_access_token, new_refresh_token = refresh_admin_session(
            raw_refresh_token=raw_refresh,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        response_data = {
            "access_token": new_access_token,
            "refresh_token": new_refresh_token,
            "token_type": "Bearer",
            "session_id": session.id,
            "access_expires_at": session.access_expires_at or session.expires_at,
            "expires_at": session.expires_at,
            "user": session.user,
        }
        response = Response(
            AdminPINLoginResponseSerializer(response_data).data,
            status=status.HTTP_200_OK,
        )
        return _attach_admin_auth_cookies(
            response,
            raw_access_token=new_access_token,
            raw_refresh_token=new_refresh_token,
        )


class AdminLogoutView(APIView):
    """Revoke current administrative session and clear HttpOnly session cookie."""

    permission_classes = [IsAuthenticatedAdmin]

    @extend_schema(
        tags=["Admin Auth (3-Layer)"],
        summary="Logout current admin session",
        request=None,
        responses={200: AdminActionStatusSerializer},
    )
    def post(self, request: Request) -> Response:
        session = request.auth if isinstance(request.auth, AdminSession) else None
        if session is not None:
            session.revoke(revoked_by=request.user, reason="Admin initiated logout.")
            record_audit_event(
                action="ADMIN_LOGOUT",
                resource_type="AdminSession",
                resource_id=str(session.id),
                actor=request.user,
                reason="Admin logged out and revoked active session.",
                ip_address=get_client_ip(request),
                user_agent=get_user_agent(request),
            )
        response = Response({"detail": "Logged out successfully."}, status=status.HTTP_200_OK)
        cookie_name = getattr(settings, "ADMIN_SESSION_COOKIE_NAME", "evoting_admin_session")
        refresh_cookie = getattr(settings, "ADMIN_REFRESH_COOKIE_NAME", "evoting_admin_refresh")
        response.delete_cookie(cookie_name)
        response.delete_cookie(refresh_cookie)
        response["Cache-Control"] = "no-store"
        return response


class AdminMeView(APIView):
    """Return profile and active session details for the currently authenticated admin."""

    permission_classes = [IsAuthenticatedAdmin]

    @extend_schema(
        tags=["Admin Auth (3-Layer)"],
        summary="Get authenticated admin profile",
        responses={200: AdminMeResponseSerializer},
    )
    def get(self, request: Request) -> Response:
        session = request.auth if isinstance(request.auth, AdminSession) else None
        payload = {"user": request.user, "session": session}
        return Response(AdminMeResponseSerializer(payload).data, status=status.HTTP_200_OK)


class AdminSelfChangePINView(APIView):
    """Allow any authenticated admin to change their own PIN inside the dashboard."""

    permission_classes = [IsAuthenticatedAdmin]

    @extend_schema(
        tags=["Admin Auth (3-Layer)"],
        summary="Change own administrative PIN",
        request=AdminSelfChangePINSerializer,
        responses={200: AdminActionStatusSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = AdminSelfChangePINSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        current_session = request.auth if isinstance(request.auth, AdminSession) else None
        revoked_count = change_own_pin(
            user=request.user,
            current_pin=serializer.validated_data["current_pin"],
            new_pin=serializer.validated_data["new_pin"],
            current_session=current_session,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(
            {
                "detail": "Your administrative PIN has been updated.",
                "revoked_sessions": revoked_count,
            },
            status=status.HTTP_200_OK,
        )


class AdminOwnSessionListView(generics.ListAPIView):
    """List sessions belonging to the authenticated admin."""

    permission_classes = [IsAuthenticatedAdmin]
    serializer_class = AdminSessionSerializer
    queryset = AdminSession.objects.none()

    @extend_schema(
        tags=["Admin Auth (3-Layer)"],
        summary="List own administrative sessions",
    )
    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return AdminSession.objects.none()
        return get_user_sessions_queryset(self.request.user)


class AdminSessionRevokeView(APIView):
    """Revoke a specific AdminSession (self or managed subordinate)."""

    permission_classes = [IsAuthenticatedAdmin]

    @extend_schema(
        tags=["Admin Auth (3-Layer)"],
        summary="Revoke a specific admin session",
        request=None,
        responses={200: AdminActionStatusSerializer},
    )
    def post(self, request: Request, session_id) -> Response:
        session = get_object_or_404(AdminSession.objects.select_related("user"), id=session_id)
        is_owner = session.user_id == request.user.id
        if not is_owner and not request.user.can_manage_user(session.user):
            raise DomainError(
                detail="You are not permitted to revoke another administrator's session.",
                code="INSUFFICIENT_ROLE_PRIVILEGE",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        session.revoke(
            revoked_by=request.user,
            reason="Revoked via admin session endpoint.",
        )
        record_audit_event(
            action="ADMIN_SESSION_REVOKED",
            resource_type="AdminSession",
            resource_id=str(session.id),
            actor=request.user,
            reason=f"Revoked session for '{session.user.username}'.",
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response({"detail": "Session revoked successfully."}, status=status.HTTP_200_OK)


class AdminRevokeAllOwnSessionsView(APIView):
    """Revoke all active sessions for the current admin (optionally keeping current session)."""

    permission_classes = [IsAuthenticatedAdmin]

    @extend_schema(
        tags=["Admin Auth (3-Layer)"],
        summary="Revoke all own active sessions",
        request=AdminRevokeAllSessionsSerializer,
        responses={200: AdminActionStatusSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = AdminRevokeAllSessionsSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        include_current = serializer.validated_data["include_current"]
        current_session = request.auth if isinstance(request.auth, AdminSession) else None
        exclude_id = None if include_current or current_session is None else current_session.id

        revoked_count = revoke_user_sessions(
            target_user=request.user,
            revoked_by=request.user,
            reason="Admin revoked all active sessions.",
            exclude_session_id=exclude_id,
        )
        record_audit_event(
            action="ADMIN_SESSIONS_REVOKED_ALL",
            resource_type="AdministrativeUser",
            resource_id=str(request.user.id),
            actor=request.user,
            reason="Admin revoked own active sessions.",
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
            metadata={"revoked_sessions": revoked_count, "include_current": include_current},
        )
        return Response(
            {
                "detail": "Active sessions revoked successfully.",
                "revoked_sessions": revoked_count,
            },
            status=status.HTTP_200_OK,
        )


class AdminDashboardSummaryView(APIView):
    """Return chart-ready PostgreSQL-aggregated governance metrics for the Admin Portal."""

    permission_classes = [IsSuperAdminOrAbove]

    @extend_schema(
        tags=["Admin Analytics"],
        summary="Get aggregated admin governance KPIs and chart series",
        responses={200: AdminDashboardSummarySerializer},
    )
    def get(self, request: Request) -> Response:
        summary = get_admin_dashboard_summary()
        return Response(
            AdminDashboardSummarySerializer(summary).data,
            status=status.HTTP_200_OK,
        )


class AdministrativeUserViewSet(NonDeletableViewSetMixin, viewsets.ModelViewSet):
    """4-tier RBAC admin management API (CREATOR_SUPERUSER & SUPER_ADMIN only; DELETE blocked)."""

    queryset = get_admin_accounts_queryset()
    serializer_class = AdministrativeUserSerializer
    permission_classes = [CanManageAdminAccount, BlockDeletePermission]
    filterset_fields = ["role", "is_active"]
    search_fields = ["username", "email", "otp_email", "first_name", "last_name"]
    ordering_fields = ["username", "role", "created_at", "last_login"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "AdministrativeUser"

    def get_serializer_class(self):
        if self.action == "create":
            return AdminAccountCreateSerializer
        if self.action == "partial_update":
            return AdminAccountUpdateSerializer
        if self.action == "reset_pin":
            return AdminResetPINSerializer
        return AdministrativeUserSerializer

    @extend_schema(
        tags=["Admin RBAC Management"],
        summary="Create an administrative account (role-hierarchy enforced)",
        request=AdminAccountCreateSerializer,
        responses={201: AdministrativeUserSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = AdminAccountCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        admin_user = create_admin_account(
            actor=request.user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(
            AdministrativeUserSerializer(admin_user).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(
        tags=["Admin RBAC Management"],
        summary="Update an administrative account (OTP email, role, active state)",
        request=AdminAccountUpdateSerializer,
        responses={200: AdministrativeUserSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        target_user = self.get_object()
        serializer = AdminAccountUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updated_user = update_admin_account(
            actor=request.user,
            target_user=target_user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(
            AdministrativeUserSerializer(updated_user).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=["Admin RBAC Management"],
        summary="Reset a managed admin's Layer-3 PIN",
        request=AdminResetPINSerializer,
        responses={200: AdminActionStatusSerializer},
    )
    @action(detail=True, methods=["post"], url_path="reset-pin")
    def reset_pin(self, request: Request, pk=None) -> Response:
        target_user = self.get_object()
        serializer = AdminResetPINSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        revoked_count = reset_admin_pin(
            actor=request.user,
            target_user=target_user,
            new_pin=serializer.validated_data["new_pin"],
            revoke_sessions=serializer.validated_data["revoke_sessions"],
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(
            {
                "detail": f"PIN reset successfully for '{target_user.username}'.",
                "revoked_sessions": revoked_count,
            },
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=["Admin RBAC Management"],
        summary="Unlock a locked administrative account",
        request=None,
        responses={200: AdminActionStatusSerializer},
    )
    @action(detail=True, methods=["post"], url_path="unlock")
    def unlock(self, request: Request, pk=None) -> Response:
        target_user = self.get_object()
        unlock_admin_account(
            actor=request.user,
            target_user=target_user,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(
            {"detail": f"Account '{target_user.username}' unlocked."},
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=["Admin RBAC Management"],
        summary="Revoke all active sessions for a managed admin",
        request=None,
        responses={200: AdminActionStatusSerializer},
    )
    @action(detail=True, methods=["post"], url_path="revoke-sessions")
    def revoke_sessions(self, request: Request, pk=None) -> Response:
        target_user = self.get_object()
        revoked_count = revoke_user_sessions(
            target_user=target_user,
            revoked_by=request.user,
            reason=f"Sessions revoked by {request.user.username}.",
        )
        record_audit_event(
            action="ADMIN_SESSIONS_REVOKED_BY_ADMIN",
            resource_type="AdministrativeUser",
            resource_id=str(target_user.id),
            actor=request.user,
            reason=f"Revoked all active sessions for '{target_user.username}'.",
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
            metadata={"revoked_sessions": revoked_count},
        )
        return Response(
            {
                "detail": f"Revoked active sessions for '{target_user.username}'.",
                "revoked_sessions": revoked_count,
            },
            status=status.HTTP_200_OK,
        )
