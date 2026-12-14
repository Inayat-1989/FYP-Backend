from datetime import timedelta
from typing import Any

from django.db.models import Count, Q, QuerySet
from django.utils import timezone

from accounts.models import AdministrativeUser, AdminSession
from audit.models import AuditEvent
from core.enums import AdminRole

FAILED_LOGIN_AUDIT_ACTIONS = (
    "ADMIN_LOGIN_PASSWORD_FAILED",
    "ADMIN_LOGIN_OTP_FAILED",
    "ADMIN_LOGIN_PIN_FAILED",
    "ADMIN_LOGIN_STAGE_BYPASS_ATTEMPT",
)


def get_admin_user_by_identifier(identifier: str) -> AdministrativeUser | None:
    """Resolve an administrative account case-insensitively by username or primary email."""
    normalized = (identifier or "").strip()
    if not normalized:
        return None
    return AdministrativeUser.objects.filter(
        Q(username__iexact=normalized) | Q(email__iexact=normalized),
    ).first()


def get_admin_accounts_queryset() -> QuerySet[AdministrativeUser]:
    """Optimized read queryset for paginated administrative account listings."""
    return AdministrativeUser.objects.select_related("created_by", "updated_by").order_by("username")


def get_user_sessions_queryset(user: AdministrativeUser) -> QuerySet[AdminSession]:
    """Optimized read queryset for an admin's session history."""
    return AdminSession.objects.select_related("user").filter(user=user).order_by("-issued_at")


def get_admin_dashboard_summary() -> dict[str, Any]:
    """Return server-aggregated governance KPIs and chart datasets for the Admin Portal."""
    now = timezone.now()
    last_24h = now - timedelta(hours=24)

    admin_agg = AdministrativeUser.objects.aggregate(
        total_admins=Count("id"),
        active_admins=Count("id", filter=Q(is_active=True)),
        inactive_admins=Count("id", filter=Q(is_active=False)),
        locked_admins=Count("id", filter=Q(locked_until__gt=now)),
    )

    role_counts_raw = {
        row["role"]: row["total"]
        for row in AdministrativeUser.objects.values("role").annotate(total=Count("id"))
    }
    admins_by_role = [
        {"role": role_value, "label": role_label, "count": role_counts_raw.get(role_value, 0)}
        for role_value, role_label in AdminRole.choices
    ]

    active_sessions_count = AdminSession.objects.filter(
        revoked_at__isnull=True,
        expires_at__gt=now,
    ).count()

    failed_logins_last_24h = AuditEvent.objects.filter(
        occurred_at__gte=last_24h,
        action__in=FAILED_LOGIN_AUDIT_ACTIONS,
    ).count()

    recent_audit_breakdown_24h = list(
        AuditEvent.objects.filter(occurred_at__gte=last_24h)
        .values("action")
        .annotate(count=Count("id"))
        .order_by("-count", "action")[:10],
    )

    return {
        "generated_at": now,
        "total_admins": admin_agg["total_admins"] or 0,
        "active_admins": admin_agg["active_admins"] or 0,
        "inactive_admins": admin_agg["inactive_admins"] or 0,
        "locked_admins": admin_agg["locked_admins"] or 0,
        "active_sessions_count": active_sessions_count,
        "failed_logins_last_24h": failed_logins_last_24h,
        "admins_by_role": admins_by_role,
        "recent_audit_breakdown_24h": recent_audit_breakdown_24h,
    }
