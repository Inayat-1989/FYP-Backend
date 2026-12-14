from rest_framework.request import Request
from rest_framework.response import Response

from audit.services import record_audit_event
from core.exceptions import ImmutabilityViolationError


def get_client_ip(request: Request) -> str | None:
    """Extract the client IP address from the incoming request headers or socket."""
    forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip() or None
    return request.META.get("REMOTE_ADDR") or None


def get_user_agent(request: Request) -> str:
    """Extract a bounded user-agent header string for audit logging."""
    return (request.META.get("HTTP_USER_AGENT") or "")[:512]


class AuditActorTrackingMixin:
    """Automatically populate created_by and updated_by on AuditTrackedModel viewsets."""

    def perform_create(self, serializer) -> None:
        user = self.request.user if getattr(self.request.user, "is_authenticated", False) else None
        serializer.save(created_by=user, updated_by=user)

    def perform_update(self, serializer) -> None:
        user = self.request.user if getattr(self.request.user, "is_authenticated", False) else None
        serializer.save(updated_by=user)


UUID_LOOKUP_REGEX = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


class NonDeletableViewSetMixin:
    """DRF ViewSet mixin that strictly blocks DELETE requests, enforces UUID pk format, and logs violations."""

    lookup_value_regex = UUID_LOOKUP_REGEX
    protected_resource_name: str = "ProtectedRecord"

    def _get_protected_resource_name(self) -> str:
        queryset = getattr(self, "queryset", None)
        if queryset is not None:
            return queryset.model.__name__
        return self.protected_resource_name

    def destroy(self, request: Request, *args, **kwargs) -> Response:
        resource_name = self._get_protected_resource_name()
        record_audit_event(
            action="IMMUTABLE_DELETE_BLOCKED",
            resource_type=resource_name,
            resource_id=str(kwargs.get("pk", "")),
            actor=request.user,
            reason=f"Attempted DELETE on non-deletable resource {resource_name}.",
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        raise ImmutabilityViolationError(
            detail=f"{resource_name} records cannot be deleted.",
            code="DELETE_FORBIDDEN",
            accessible_message=f"Deleting {resource_name} records is permanently disabled by system policy.",
        )


class ImmutableRecordViewSetMixin(NonDeletableViewSetMixin):
    """DRF ViewSet mixin blocking PUT, PATCH, and DELETE on append-only records."""

    def _block_mutation(self, request: Request, method_name: str, **kwargs) -> None:
        resource_name = self._get_protected_resource_name()
        record_audit_event(
            action="IMMUTABLE_MUTATION_BLOCKED",
            resource_type=resource_name,
            resource_id=str(kwargs.get("pk", "")),
            actor=request.user,
            reason=f"Attempted {method_name} on immutable resource {resource_name}.",
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        raise ImmutabilityViolationError(
            detail=f"{resource_name} records are immutable and cannot be modified.",
            code="IMMUTABLE_RECORD",
            accessible_message=f"Modifying {resource_name} records is permanently disabled.",
        )

    def update(self, request: Request, *args, **kwargs) -> Response:
        self._block_mutation(request, "PUT", **kwargs)
        raise ImmutabilityViolationError

    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        self._block_mutation(request, "PATCH", **kwargs)
        raise ImmutabilityViolationError
