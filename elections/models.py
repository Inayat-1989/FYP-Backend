from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from core.enums import AssemblyType, ElectionStatus
from core.models import (
    ImmutableManager,
    ImmutableModel,
    NonDeletableManager,
    SoftDeletableAuditModel,
    SoftDeletableManager,
    UUIDTimeStampedModel,
)


class Election(SoftDeletableAuditModel):
    """Electoral event governed by strict lifecycle state machine, approval-triggered freeze, and single-OPEN lock."""

    code = models.CharField(max_length=64, unique=True, db_index=True)
    title = models.CharField(max_length=255)
    title_ur = models.CharField(max_length=255, blank=True)
    description = models.TextField(blank=True)
    status = models.CharField(
        max_length=24,
        choices=ElectionStatus.choices,
        default=ElectionStatus.DRAFT,
        db_index=True,
    )
    timezone_name = models.CharField(max_length=64, default="Asia/Karachi")
    scheduled_start_at = models.DateTimeField(db_index=True)
    scheduled_end_at = models.DateTimeField(db_index=True)
    opened_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    frozen_at = models.DateTimeField(null=True, blank=True)
    certified_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    reconciliation_verified_at = models.DateTimeField(null=True, blank=True)

    objects = SoftDeletableManager()
    all_objects = NonDeletableManager()

    class Meta:
        ordering = ["-scheduled_start_at", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(scheduled_end_at__gt=F("scheduled_start_at")),
                name="chk_election_end_after_start",
            ),
            models.UniqueConstraint(
                fields=["status"],
                condition=Q(status=ElectionStatus.OPEN),
                name="uq_single_open_election",
            ),
        ]

    @property
    def is_configuration_frozen(self) -> bool:
        return self.status != ElectionStatus.DRAFT

    @property
    def is_within_schedule_window(self) -> bool:
        now = timezone.now()
        return self.scheduled_start_at <= now <= self.scheduled_end_at

    def __str__(self) -> str:
        return f"{self.code} - {self.title} ({self.status})"


class ElectionEvent(ImmutableModel, UUIDTimeStampedModel):
    """Append-only lifecycle history for every election creation and state transition."""

    election = models.ForeignKey(
        Election,
        on_delete=models.PROTECT,
        related_name="events",
    )
    from_status = models.CharField(
        max_length=24,
        choices=ElectionStatus.choices,
        blank=True,
    )
    to_status = models.CharField(
        max_length=24,
        choices=ElectionStatus.choices,
        db_index=True,
    )
    actor = models.ForeignKey(
        "accounts.AdministrativeUser",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="election_events",
    )
    reason = models.TextField(blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = ImmutableManager()

    class Meta:
        ordering = ["-occurred_at"]
        indexes = [
            models.Index(fields=["election", "occurred_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.election.code}: {self.from_status or 'INIT'} -> {self.to_status}"


class EligibleVoterSnapshot(ImmutableModel, UUIDTimeStampedModel):
    """Frozen per-constituency eligible disabled citizen count captured at Approval-Triggered Seal (F2-86 / ADR-024)."""

    election = models.ForeignKey(
        Election,
        on_delete=models.PROTECT,
        related_name="eligible_voter_snapshots",
    )
    election_constituency = models.ForeignKey(
        "constituencies.ElectionConstituency",
        on_delete=models.PROTECT,
        related_name="eligible_voter_snapshots",
    )
    assembly_type = models.CharField(
        max_length=16,
        choices=AssemblyType.choices,
        db_index=True,
    )
    eligible_disabled_citizens_count = models.PositiveIntegerField(default=0)
    snapshot_hash_sha256 = models.CharField(
        max_length=64,
        help_text="SHA-256 commitment over sorted eligible citizen IDs at freeze time (zero PII exposed).",
    )
    captured_by = models.ForeignKey(
        "accounts.AdministrativeUser",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="captured_voter_snapshots",
    )
    captured_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = ImmutableManager()

    class Meta:
        ordering = ["election", "assembly_type", "election_constituency__constituency__code"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "election_constituency"],
                name="uq_eligible_voter_snapshot_ec",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"Snapshot({self.election.code}, {self.election_constituency.constituency.code}: "
            f"{self.eligible_disabled_citizens_count})"
        )
