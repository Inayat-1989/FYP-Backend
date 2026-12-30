from django.conf import settings
from django.db import models

from core.models import NonDeletableManager, NonDeletableModel, UUIDTimeStampedModel


class ApprovalRequestType(models.TextChoices):
    ELECTION_TRANSITION = "ELECTION_TRANSITION", "Election Lifecycle Transition"
    CITIZEN_CREATE = "CITIZEN_CREATE", "NADRA Citizen Creation"
    CITIZEN_UPDATE = "CITIZEN_UPDATE", "NADRA Citizen Update"
    CITIZEN_SOFT_DELETE = "CITIZEN_SOFT_DELETE", "NADRA Citizen Soft-Delete"
    CSV_PROMOTE = "CSV_PROMOTE", "CSV Batch Promotion"
    MASTER_CREATE = "MASTER_CREATE", "Master Record Creation"
    MASTER_UPDATE = "MASTER_UPDATE", "Master Record Update"
    MASTER_SOFT_DELETE = "MASTER_SOFT_DELETE", "Master Record Soft-Delete"


class ApprovalStatus(models.TextChoices):
    PENDING = "PENDING", "Pending Review"
    APPROVED = "APPROVED", "Approved & Executed"
    REJECTED = "REJECTED", "Rejected"
    WITHDRAWN = "WITHDRAWN", "Withdrawn by Requester"


class ChangeApprovalRequest(NonDeletableModel, UUIDTimeStampedModel):
    """Maker-Checker (4-Eyes) approval queue item (F2-86 / EVOT-84). Never hard-deletable."""

    request_type = models.CharField(
        max_length=32,
        choices=ApprovalRequestType.choices,
        db_index=True,
    )
    target_model = models.CharField(max_length=64, db_index=True)
    target_id = models.CharField(max_length=64, blank=True, db_index=True)
    target_label = models.CharField(max_length=255, blank=True)
    proposed_payload = models.JSONField(default=dict, blank=True)
    before_snapshot = models.JSONField(default=dict, blank=True)
    reason = models.TextField()
    status = models.CharField(
        max_length=16,
        choices=ApprovalStatus.choices,
        default=ApprovalStatus.PENDING,
        db_index=True,
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="submitted_approval_requests",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reviewed_approval_requests",
    )
    review_note = models.TextField(blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    executed_result = models.JSONField(default=dict, blank=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "request_type"]),
            models.Index(fields=["target_model", "target_id"]),
        ]

    def __str__(self) -> str:
        return f"ApprovalRequest({self.request_type}, {self.target_model}:{self.target_id or 'NEW'}, {self.status})"
