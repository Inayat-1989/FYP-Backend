import uuid

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import AbstractUser, UserManager
from django.core.exceptions import PermissionDenied
from django.db import models
from django.utils import timezone

from core.enums import ADMIN_ROLE_RANK, AdminAuthStage, AdminRole
from core.models import NonDeletableManager, NonDeletableModel, NonDeletableQuerySet, UUIDTimeStampedModel
from core.validators import validate_admin_pin


class AdministrativeUserManager(UserManager.from_queryset(NonDeletableQuerySet)):
    """Custom user manager preventing bulk deletion and defaulting superusers to CREATOR_SUPERUSER."""

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("role", AdminRole.CREATOR_SUPERUSER)
        return super().create_superuser(username=username, email=email, password=password, **extra_fields)


class AdministrativeUser(AbstractUser):
    """Custom administrative user model with 4-tier RBAC, OTP email, hashed PIN, and lockout tracking."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)
    otp_email = models.EmailField(
        blank=True,
        help_text="Target email for Layer-2 OTP delivery; defaults to primary email when blank.",
    )
    role = models.CharField(
        max_length=32,
        choices=AdminRole.choices,
        default=AdminRole.VIEWER,
        db_index=True,
    )
    pin_hash = models.CharField(max_length=255, blank=True)
    pin_updated_at = models.DateTimeField(null=True, blank=True)
    failed_login_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True, db_index=True)
    created_by = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="created_admins",
    )
    updated_by = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="updated_admins",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = AdministrativeUserManager()

    REQUIRED_FIELDS = ["email"]

    @property
    def effective_otp_email(self) -> str:
        return self.otp_email or self.email

    @property
    def has_pin_configured(self) -> bool:
        return bool(self.pin_hash)

    @property
    def is_locked_out(self) -> bool:
        return bool(self.locked_until and self.locked_until > timezone.now())

    @property
    def role_rank(self) -> int:
        return ADMIN_ROLE_RANK.get(self.role, 0)

    def set_pin(self, raw_pin: str) -> None:
        validate_admin_pin(raw_pin)
        self.pin_hash = make_password(raw_pin.strip())
        self.pin_updated_at = timezone.now()

    def check_pin(self, raw_pin: str) -> bool:
        if not self.pin_hash or not raw_pin:
            return False
        return check_password(raw_pin.strip(), self.pin_hash)

    def can_manage_role(self, target_role: str) -> bool:
        if self.role == AdminRole.CREATOR_SUPERUSER:
            return target_role in AdminRole.values
        if self.role == AdminRole.SUPER_ADMIN:
            return target_role in {AdminRole.ELECTION_MANAGER, AdminRole.VIEWER}
        return False

    def can_manage_user(self, target_user: "AdministrativeUser") -> bool:
        if self.role == AdminRole.CREATOR_SUPERUSER:
            return True
        if self.role == AdminRole.SUPER_ADMIN:
            return target_user.role in {AdminRole.ELECTION_MANAGER, AdminRole.VIEWER}
        return False

    def delete(self, *args, **kwargs):
        raise PermissionDenied(
            "AdministrativeUser accounts cannot be deleted; deactivate the account instead.",
        )

    def __str__(self) -> str:
        return f"{self.username} ({self.role})"


class AdminOTPChallenge(NonDeletableModel, UUIDTimeStampedModel):
    """Tracks sequential 3-layer admin login state: Password -> Email OTP -> PIN."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="otp_challenges",
    )
    challenge_token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    otp_hash = models.CharField(max_length=255)
    delivery_email = models.EmailField()
    stage = models.CharField(
        max_length=32,
        choices=AdminAuthStage.choices,
        default=AdminAuthStage.PASSWORD_VERIFIED,
        db_index=True,
    )
    otp_attempts = models.PositiveSmallIntegerField(default=0)
    pin_attempts = models.PositiveSmallIntegerField(default=0)
    max_otp_attempts = models.PositiveSmallIntegerField(default=5)
    max_pin_attempts = models.PositiveSmallIntegerField(default=5)
    resend_count = models.PositiveSmallIntegerField(default=0)
    last_otp_sent_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(db_index=True)
    otp_verified_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "stage"]),
        ]

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    @property
    def is_access_expired(self) -> bool:
        return bool(self.access_expires_at and timezone.now() >= self.access_expires_at)

    def check_otp(self, raw_otp: str) -> bool:
        if not raw_otp:
            return False
        return check_password(raw_otp.strip(), self.otp_hash)

    def __str__(self) -> str:
        return f"AdminOTPChallenge({self.user.username}, stage={self.stage})"


class AdminSession(NonDeletableModel, UUIDTimeStampedModel):
    """Revocable server-tracked admin session issued strictly after completing all 3 auth layers."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="admin_sessions",
    )
    challenge = models.OneToOneField(
        AdminOTPChallenge,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="issued_session",
    )
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    refresh_token_hash = models.CharField(max_length=64, unique=True, null=True, blank=True, db_index=True)
    issued_at = models.DateTimeField(auto_now_add=True, db_index=True)
    last_activity_at = models.DateTimeField(default=timezone.now)
    access_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    revoked_at = models.DateTimeField(null=True, blank=True, db_index=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="revoked_admin_sessions",
    )
    revocation_reason = models.CharField(max_length=255, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["-issued_at"]
        indexes = [
            models.Index(fields=["user", "revoked_at"]),
        ]

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    @property
    def is_access_expired(self) -> bool:
        return bool(self.access_expires_at and timezone.now() >= self.access_expires_at)

    @property
    def is_idle_expired(self) -> bool:
        idle_minutes = getattr(settings, "ADMIN_SESSION_IDLE_MINUTES", 30)
        return (timezone.now() - self.last_activity_at).total_seconds() >= idle_minutes * 60

    @property
    def is_active_session(self) -> bool:
        return (
            not self.is_revoked
            and not self.is_expired
            and not self.is_idle_expired
            and self.user.is_active
            and not self.user.is_locked_out
        )

    def revoke(self, *, revoked_by: AdministrativeUser | None = None, reason: str = "") -> None:
        if self.revoked_at is None:
            self.revoked_at = timezone.now()
            self.revoked_by = revoked_by
            self.revocation_reason = reason[:255]
            self.save(update_fields=["revoked_at", "revoked_by", "revocation_reason", "updated_at"])

    def __str__(self) -> str:
        status_label = "revoked" if self.is_revoked else "active"
        return f"AdminSession({self.user.username}, {status_label})"
