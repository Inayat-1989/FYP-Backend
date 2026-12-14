import uuid

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import models

from core.models import ImmutableManager


class AuditEvent(models.Model):
    """Append-only audit record for sensitive administrative and system actions."""

    objects = ImmutableManager()

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="audit_events",
    )
    actor_role = models.CharField(max_length=32, blank=True)
    action = models.CharField(max_length=128, db_index=True)
    resource_type = models.CharField(max_length=128, db_index=True)
    resource_id = models.CharField(max_length=64, blank=True, db_index=True)
    reason = models.TextField(blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-occurred_at"]
        indexes = [
            models.Index(fields=["resource_type", "resource_id"]),
        ]

    def save(self, *args, **kwargs) -> None:
        if not self._state.adding:
            raise PermissionDenied("AuditEvent records are immutable and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionDenied("AuditEvent records are append-only and cannot be deleted.")

    def __str__(self) -> str:
        return f"{self.action} on {self.resource_type}:{self.resource_id} at {self.occurred_at}"
