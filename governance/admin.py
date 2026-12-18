from django.contrib import admin

from governance.models import ChangeApprovalRequest


@admin.register(ChangeApprovalRequest)
class ChangeApprovalRequestAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "request_type",
        "target_model",
        "target_label",
        "status",
        "requested_by",
        "reviewed_by",
        "created_at",
    )
    list_filter = ("status", "request_type", "target_model")
    search_fields = ("target_label", "target_id", "reason", "requested_by__username")
    readonly_fields = (
        "id",
        "request_type",
        "target_model",
        "target_id",
        "proposed_payload",
        "before_snapshot",
        "requested_by",
        "reviewed_by",
        "reviewed_at",
        "executed_result",
        "created_at",
        "updated_at",
    )

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
