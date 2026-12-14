from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from accounts.models import AdministrativeUser, AdminSession
from core.enums import AdminRole
from core.validators import validate_admin_pin


def _validate_pin_field(value: str) -> str:
    try:
        validate_admin_pin(value)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(exc.messages)
    return value.strip()


class AdminPasswordLoginSerializer(serializers.Serializer):
    """Layer 1 input: username or email plus password."""

    identifier = serializers.CharField(
        max_length=254,
        help_text="Administrative username or primary email address.",
    )
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    def to_internal_value(self, data):
        if isinstance(data, dict) and not data.get("identifier"):
            fallback = data.get("username") or data.get("email")
            if fallback:
                mutable = dict(data)
                mutable["identifier"] = fallback
                data = mutable
        return super().to_internal_value(data)


class AdminPasswordLoginResponseSerializer(serializers.Serializer):
    challenge_token = serializers.CharField()
    next_step = serializers.CharField()
    stage = serializers.CharField()
    masked_otp_email = serializers.CharField()
    expires_at = serializers.DateTimeField()


class AdminOTPResendSerializer(serializers.Serializer):
    challenge_token = serializers.CharField()


class AdminOTPVerifySerializer(serializers.Serializer):
    """Layer 2 input: challenge token from Layer 1 plus 6-digit Email OTP."""

    challenge_token = serializers.CharField()
    otp_code = serializers.RegexField(
        regex=r"^\d{6}$",
        error_messages={"invalid": "OTP code must be exactly 6 numeric digits."},
    )


class AdminOTPVerifyResponseSerializer(serializers.Serializer):
    challenge_token = serializers.CharField()
    next_step = serializers.CharField()
    stage = serializers.CharField()
    expires_at = serializers.DateTimeField()


class AdminPINVerifySerializer(serializers.Serializer):
    """Layer 3 input: challenge token verified through Layer 2 plus administrative PIN."""

    challenge_token = serializers.CharField()
    pin = serializers.CharField(write_only=True, validators=[_validate_pin_field])


class AdministrativeUserSerializer(serializers.ModelSerializer):
    """Read-only representation of an administrative account (never exposes password or pin_hash)."""

    effective_otp_email = serializers.EmailField(read_only=True)
    has_pin_configured = serializers.BooleanField(read_only=True)
    is_locked_out = serializers.BooleanField(read_only=True)
    created_by_username = serializers.CharField(source="created_by.username", read_only=True, default=None)
    updated_by_username = serializers.CharField(source="updated_by.username", read_only=True, default=None)

    class Meta:
        model = AdministrativeUser
        fields = [
            "id",
            "username",
            "email",
            "otp_email",
            "effective_otp_email",
            "first_name",
            "last_name",
            "role",
            "is_active",
            "has_pin_configured",
            "pin_updated_at",
            "is_locked_out",
            "locked_until",
            "last_login",
            "created_at",
            "updated_at",
            "created_by",
            "created_by_username",
            "updated_by",
            "updated_by_username",
        ]
        read_only_fields = fields


class AdminSessionSerializer(serializers.ModelSerializer):
    """Representation of a tracked administrative session (never exposes token_hash)."""

    username = serializers.CharField(source="user.username", read_only=True)
    is_active_session = serializers.BooleanField(read_only=True)

    class Meta:
        model = AdminSession
        fields = [
            "id",
            "user",
            "username",
            "issued_at",
            "last_activity_at",
            "access_expires_at",
            "expires_at",
            "revoked_at",
            "revocation_reason",
            "ip_address",
            "user_agent",
            "is_active_session",
        ]
        read_only_fields = fields


class AdminPINLoginResponseSerializer(serializers.Serializer):
    access_token = serializers.CharField()
    refresh_token = serializers.CharField()
    token_type = serializers.CharField()
    session_id = serializers.UUIDField()
    access_expires_at = serializers.DateTimeField()
    expires_at = serializers.DateTimeField()
    user = AdministrativeUserSerializer()


class AdminTokenRefreshSerializer(serializers.Serializer):
    """Refresh token input (optional when HttpOnly refresh cookie is sent)."""

    refresh_token = serializers.CharField(required=False, allow_blank=True, default="")


class AdminMeResponseSerializer(serializers.Serializer):
    user = AdministrativeUserSerializer()
    session = AdminSessionSerializer(allow_null=True)


class AdminSelfChangePINSerializer(serializers.Serializer):
    current_pin = serializers.CharField(write_only=True, validators=[_validate_pin_field])
    new_pin = serializers.CharField(write_only=True, validators=[_validate_pin_field])


class AdminRevokeAllSessionsSerializer(serializers.Serializer):
    include_current = serializers.BooleanField(default=False)


class AdminAccountCreateSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    otp_email = serializers.EmailField(required=False, allow_blank=True, default="")
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    role = serializers.ChoiceField(choices=AdminRole.choices)
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    pin = serializers.CharField(write_only=True, validators=[_validate_pin_field])
    is_active = serializers.BooleanField(required=False, default=True)

    def validate_username(self, value: str) -> str:
        cleaned = value.strip()
        if AdministrativeUser.objects.filter(username__iexact=cleaned).exists():
            raise serializers.ValidationError("An administrative account with this username already exists.")
        return cleaned

    def validate_email(self, value: str) -> str:
        cleaned = value.strip().lower()
        if AdministrativeUser.objects.filter(email__iexact=cleaned).exists():
            raise serializers.ValidationError("An administrative account with this email already exists.")
        return cleaned

    def validate_password(self, value: str) -> str:
        try:
            validate_password(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)
        return value


class AdminAccountUpdateSerializer(serializers.Serializer):
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    otp_email = serializers.EmailField(required=False, allow_blank=True)
    role = serializers.ChoiceField(choices=AdminRole.choices, required=False)
    is_active = serializers.BooleanField(required=False)


class AdminResetPINSerializer(serializers.Serializer):
    new_pin = serializers.CharField(write_only=True, validators=[_validate_pin_field])
    revoke_sessions = serializers.BooleanField(required=False, default=True)


class AdminActionStatusSerializer(serializers.Serializer):
    detail = serializers.CharField()
    revoked_sessions = serializers.IntegerField(required=False)


class AdminRoleCountSerializer(serializers.Serializer):
    role = serializers.CharField()
    label = serializers.CharField()
    count = serializers.IntegerField()


class AuditActionCountSerializer(serializers.Serializer):
    action = serializers.CharField()
    count = serializers.IntegerField()


class AdminDashboardSummarySerializer(serializers.Serializer):
    """Server-aggregated KPI & chart payload for the Admin Portal governance dashboard."""

    generated_at = serializers.DateTimeField()
    total_admins = serializers.IntegerField()
    active_admins = serializers.IntegerField()
    inactive_admins = serializers.IntegerField()
    locked_admins = serializers.IntegerField()
    active_sessions_count = serializers.IntegerField()
    failed_logins_last_24h = serializers.IntegerField()
    admins_by_role = AdminRoleCountSerializer(many=True)
    recent_audit_breakdown_24h = AuditActionCountSerializer(many=True)
