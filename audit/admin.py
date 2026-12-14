from django.contrib import admin

from core.admin import ImmutableRecordAdminMixin

from .models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(ImmutableRecordAdminMixin):
    list_display = ("occurred_at", "action", "resource_type", "resource_id", "actor", "actor_role")
    list_filter = ("action", "resource_type", "actor_role")
    search_fields = ("resource_id", "action", "actor__username")
    readonly_fields = (
        "id",
        "actor",
        "actor_role",
        "action",
        "resource_type",
        "resource_id",
        "reason",
        "ip_address",
        "user_agent",
        "metadata",
        "occurred_at",
    )
