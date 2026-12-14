from django.contrib import admin


class AuditTrackedAdminMixin(admin.ModelAdmin):
    """Populate created_by/updated_by automatically in Django Admin."""

    def get_readonly_fields(self, request, obj=None):
        base = tuple(super().get_readonly_fields(request, obj))
        extra = tuple(
            field
            for field in ("created_at", "created_by", "updated_at", "updated_by")
            if field not in base
        )
        return base + extra

    def save_model(self, request, obj, form, change) -> None:
        if request.user.is_authenticated:
            if not change and hasattr(obj, "created_by") and obj.created_by_id is None:
                obj.created_by = request.user
            if hasattr(obj, "updated_by"):
                obj.updated_by = request.user
        super().save_model(request, obj, form, change)


class NonDeletableAdminMixin(admin.ModelAdmin):
    """Block record deletion and bulk delete_selected action in Django Admin."""

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions


class ImmutableRecordAdminMixin(NonDeletableAdminMixin):
    """Enforce strictly read-only inspection in Django Admin for immutable tables."""

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False
