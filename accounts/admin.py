from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import AdministrativeUser


@admin.register(AdministrativeUser)
class AdministrativeUserAdmin(UserAdmin):
    list_display = ("username", "email", "role", "is_active", "is_staff", "created_at")
    list_filter = ("role", "is_active", "is_staff")
    fieldsets = (
        *UserAdmin.fieldsets,
        (
            "E-Voting Role & Layer-2/3 Auth",
            {"fields": ("role", "otp_email", "pin_updated_at")},
        ),
    )
    readonly_fields = ("pin_updated_at", "created_at", "updated_at")
