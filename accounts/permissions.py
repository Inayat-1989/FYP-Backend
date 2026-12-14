from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.request import Request

from accounts.models import AdministrativeUser
from core.enums import AdminRole
from core.exceptions import ImmutabilityViolationError


class IsAuthenticatedAdmin(BasePermission):
    """Require an active, authenticated AdministrativeUser."""

    message = "Active administrative authentication is required."

    def has_permission(self, request: Request, view) -> bool:
        user = request.user
        return bool(
            user
            and user.is_authenticated
            and isinstance(user, AdministrativeUser)
            and user.is_active
            and not user.is_locked_out,
        )


class HasAdminRole(IsAuthenticatedAdmin):
    """Base RBAC permission checking membership in allowed_roles."""

    allowed_roles: tuple[str, ...] = ()
    message = "Your administrative role does not have permission to perform this action."

    def has_permission(self, request: Request, view) -> bool:
        if not super().has_permission(request, view):
            return False
        roles = getattr(view, "allowed_roles", None) or self.allowed_roles
        return request.user.role in roles


class IsCreatorSuperuser(HasAdminRole):
    allowed_roles = (AdminRole.CREATOR_SUPERUSER,)
    message = "This action is restricted to CREATOR_SUPERUSER accounts."


class IsSuperAdminOrAbove(HasAdminRole):
    allowed_roles = (AdminRole.CREATOR_SUPERUSER, AdminRole.SUPER_ADMIN)
    message = "This action requires SUPER_ADMIN or CREATOR_SUPERUSER privileges."


class IsElectionManagerOrAbove(HasAdminRole):
    allowed_roles = (
        AdminRole.CREATOR_SUPERUSER,
        AdminRole.SUPER_ADMIN,
        AdminRole.ELECTION_MANAGER,
    )
    message = "This action requires ELECTION_MANAGER, SUPER_ADMIN, or CREATOR_SUPERUSER privileges."


class IsViewerOrAbove(HasAdminRole):
    allowed_roles = tuple(AdminRole.values)


class ReadOnlyForViewerPermission(IsViewerOrAbove):
    """Permit safe read-only requests for all 4 roles; restrict writes to ELECTION_MANAGER and above."""

    message = "VIEWER accounts have strictly read-only access and cannot modify electoral records."

    def has_permission(self, request: Request, view) -> bool:
        if not super().has_permission(request, view):
            return False
        if request.method in SAFE_METHODS:
            return True
        return request.user.role in {
            AdminRole.CREATOR_SUPERUSER,
            AdminRole.SUPER_ADMIN,
            AdminRole.ELECTION_MANAGER,
        }


class CanManageAdminAccount(IsSuperAdminOrAbove):
    """Enforce 4-tier hierarchy on administrative account management endpoints."""

    message = "You do not have sufficient role privileges to manage this administrative account."

    def has_object_permission(self, request: Request, view, obj: AdministrativeUser) -> bool:
        if request.method in SAFE_METHODS:
            return True
        return request.user.can_manage_user(obj)


class BlockDeletePermission(BasePermission):
    """Reusable guardrail blocking HTTP DELETE on non-deletable electoral models."""

    def has_permission(self, request: Request, view) -> bool:
        if request.method == "DELETE":
            raise ImmutabilityViolationError(
                detail="Deleting protected electoral records is strictly prohibited.",
                code="DELETE_FORBIDDEN",
                accessible_message="Deleting this record is not permitted.",
            )
        return True


class StrictlyImmutableResourcePermission(BasePermission):
    """Reusable guardrail blocking HTTP PUT, PATCH, and DELETE on immutable models (e.g., AnonymousBallot)."""

    def has_permission(self, request: Request, view) -> bool:
        if request.method in {"PUT", "PATCH", "DELETE"}:
            raise ImmutabilityViolationError(
                detail="This electoral record is strictly immutable and cannot be modified or deleted.",
                code="IMMUTABLE_RECORD",
                accessible_message="This record is permanently locked and cannot be altered or deleted.",
            )
        return True
