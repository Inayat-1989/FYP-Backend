from django.urls import include, path
from rest_framework.routers import SimpleRouter

from accounts.views import (
    AdminDashboardSummaryView,
    AdministrativeUserViewSet,
    AdminLogoutView,
    AdminMeView,
    AdminOTPResendView,
    AdminOTPVerifyView,
    AdminOwnSessionListView,
    AdminPasswordLoginView,
    AdminPINVerifyView,
    AdminRevokeAllOwnSessionsView,
    AdminSelfChangePINView,
    AdminSessionRevokeView,
    AdminTokenRefreshView,
)

app_name = "accounts"

router = SimpleRouter()
router.register("admins", AdministrativeUserViewSet, basename="admin-account")

urlpatterns = [
    path("auth/login/password/", AdminPasswordLoginView.as_view(), name="admin-login-password"),
    path("auth/login/otp/", AdminOTPVerifyView.as_view(), name="admin-login-otp"),
    path("auth/login/otp/resend/", AdminOTPResendView.as_view(), name="admin-login-otp-resend"),
    path("auth/login/pin/", AdminPINVerifyView.as_view(), name="admin-login-pin"),
    path("auth/refresh/", AdminTokenRefreshView.as_view(), name="admin-token-refresh"),
    path("auth/logout/", AdminLogoutView.as_view(), name="admin-logout"),
    path("auth/me/", AdminMeView.as_view(), name="admin-me"),
    path("auth/change-pin/", AdminSelfChangePINView.as_view(), name="admin-change-pin"),
    path("auth/sessions/", AdminOwnSessionListView.as_view(), name="admin-session-list"),
    path(
        "auth/sessions/revoke-all/",
        AdminRevokeAllOwnSessionsView.as_view(),
        name="admin-session-revoke-all",
    ),
    path(
        "auth/sessions/<uuid:session_id>/revoke/",
        AdminSessionRevokeView.as_view(),
        name="admin-session-revoke",
    ),
    path("dashboard/summary/", AdminDashboardSummaryView.as_view(), name="admin-dashboard-summary"),
    path("", include(router.urls)),
]
