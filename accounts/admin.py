from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from accounts.models import AdministrativeUser, AdminOTPChallenge, AdminSession
from core.admin import AuditTrackedAdminMixin, ImmutableRecordAdminMixin, NonDeletableAdminMixin


@admin.register(AdministrativeUser)
class AdministrativeUserAdmin(NonDeletableAdminMixin, AuditTrackedAdminMixin, UserAdmin):
    list_display = (
        "username",
        "email",
        "role",
        "is_active",
        "is_staff",
        "failed_login_attempts",
        "locked_until",
        "created_at",
    )
    list_filter = ("role", "is_active", "is_staff")
    fieldsets = (
        *UserAdmin.fieldsets,
        (
            "E-Voting Role & Layer-2/3 Auth",
            {
                "fields": (
                    "role",
                    "otp_email",
                    "pin_updated_at",
                    "failed_login_attempts",
                    "locked_until",
                ),
            },
        ),
        (
            "Audit Tracking",
            {"fields": ("created_at", "created_by", "updated_at", "updated_by")},
        ),
    )
    readonly_fields = (
        "pin_updated_at",
        "created_at",
        "created_by",
        "updated_at",
        "updated_by",
    )


@admin.register(AdminOTPChallenge)
class AdminOTPChallengeAdmin(ImmutableRecordAdminMixin):
    list_display = (
        "user",
        "stage",
        "delivery_email",
        "otp_attempts",
        "pin_attempts",
        "expires_at",
        "created_at",
    )
    list_filter = ("stage",)
    search_fields = ("user__username", "delivery_email")
    exclude = ("challenge_token_hash", "otp_hash")
    readonly_fields = (
        "id",
        "user",
        "delivery_email",
        "stage",
        "otp_attempts",
        "pin_attempts",
        "max_otp_attempts",
        "max_pin_attempts",
        "resend_count",
        "last_otp_sent_at",
        "expires_at",
        "otp_verified_at",
        "completed_at",
        "ip_address",
        "user_agent",
        "created_at",
        "updated_at",
    )


@admin.register(AdminSession)
class AdminSessionAdmin(ImmutableRecordAdminMixin):
    list_display = (
        "user",
        "issued_at",
        "last_activity_at",
        "expires_at",
        "revoked_at",
        "ip_address",
    )
    list_filter = ("revoked_at",)
    search_fields = ("user__username", "ip_address")
    exclude = ("token_hash",)
    readonly_fields = (
        "id",
        "user",
        "challenge",
        "issued_at",
        "last_activity_at",
        "expires_at",
        "revoked_at",
        "revoked_by",
        "revocation_reason",
        "ip_address",
        "user_agent",
        "created_at",
        "updated_at",
    )
