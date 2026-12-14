from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import viewsets

from accounts.permissions import IsSuperAdminOrAbove, StrictlyImmutableResourcePermission
from audit.models import AuditEvent
from audit.serializers import AuditEventSerializer
from core.mixins import ImmutableRecordViewSetMixin


@extend_schema_view(
    list=extend_schema(tags=["Audit Trail"], summary="List immutable audit events"),
    retrieve=extend_schema(tags=["Audit Trail"], summary="Retrieve a single audit event"),
)
class AuditEventViewSet(ImmutableRecordViewSetMixin, viewsets.ReadOnlyModelViewSet):
    """Strictly read-only endpoint for inspecting append-only AuditEvent logs."""

    queryset = AuditEvent.objects.select_related("actor").order_by("-occurred_at")
    serializer_class = AuditEventSerializer
    permission_classes = [IsSuperAdminOrAbove, StrictlyImmutableResourcePermission]
    filterset_fields = ["action", "resource_type", "resource_id", "actor_role"]
    search_fields = ["action", "resource_type", "resource_id", "reason", "actor__username"]
    ordering_fields = ["occurred_at", "action"]
    http_method_names = ["get", "put", "patch", "delete", "head", "options"]
    protected_resource_name = "AuditEvent"
