from django.contrib import admin

from core.admin import AuditTrackedAdminMixin, ImmutableRecordAdminMixin, NonDeletableAdminMixin
from elections.models import Election, ElectionEvent


@admin.register(Election)
class ElectionAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin):
    list_display = (
        "code",
        "title",
        "status",
        "timezone_name",
        "scheduled_start_at",
        "scheduled_end_at",
        "frozen_at",
    )
    list_filter = ("status", "timezone_name")
    search_fields = ("code", "title", "title_ur")
    readonly_fields = (
        "opened_at",
        "closed_at",
        "frozen_at",
        "certified_at",
        "cancelled_at",
        "reconciliation_verified_at",
    )


@admin.register(ElectionEvent)
class ElectionEventAdmin(ImmutableRecordAdminMixin):
    list_display = ("occurred_at", "election", "from_status", "to_status", "actor")
    list_filter = ("to_status", "from_status")
    search_fields = ("election__code", "reason", "actor__username")
    readonly_fields = (
        "id",
        "election",
        "from_status",
        "to_status",
        "actor",
        "reason",
        "metadata",
        "occurred_at",
    )
