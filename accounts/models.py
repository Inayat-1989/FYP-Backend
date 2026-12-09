import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models

from core.enums import AdminRole


class AdministrativeUser(AbstractUser):
    """Custom administrative user model with 4-tier RBAC, OTP email, and hashed PIN."""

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
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    REQUIRED_FIELDS = ["email"]

    @property
    def effective_otp_email(self) -> str:
        return self.otp_email or self.email

    def __str__(self) -> str:
        return f"{self.username} ({self.role})"
