from rest_framework.request import Request

from accounts.permissions import IsAuthenticatedAdmin
from core.enums import AdminRole


class IsSuperAdminOnlyElectoralChecker(IsAuthenticatedAdmin):
    """Strictly permits ONLY SUPER_ADMIN as Maker-Checker electoral approver (excludes CREATOR_SUPERUSER)."""

    message = (
        "Only a SUPER_ADMIN account may approve or reject electoral change requests "
        "(CREATOR_SUPERUSER and ELECTION_MANAGER accounts are not permitted to approve)."
    )

    def has_permission(self, request: Request, view) -> bool:
        if not super().has_permission(request, view):
            return False
        return request.user.role == AdminRole.SUPER_ADMIN


class IsElectoralOperator(IsAuthenticatedAdmin):
    """Permits ELECTION_MANAGER and SUPER_ADMIN for electoral operations (blocks VIEWER and CREATOR_SUPERUSER)."""

    message = "Only ELECTION_MANAGER or SUPER_ADMIN accounts may perform electoral setup operations."

    def has_permission(self, request: Request, view) -> bool:
        if not super().has_permission(request, view):
            return False
        return request.user.role in {AdminRole.ELECTION_MANAGER, AdminRole.SUPER_ADMIN}
