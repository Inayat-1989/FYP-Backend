from django.db import models
from django.utils import timezone

from core.enums import AuthMethod, BiometricProvider, CivilStatus
from core.models import (
    AuditTrackedModel,
    NonDeletableManager,
    NonDeletableModel,
    SoftDeletableAuditModel,
    SoftDeletableManager,
    UUIDTimeStampedModel,
)


class VoterStatus(models.TextChoices):
    ELIGIBLE = "ELIGIBLE", "Eligible"
    SUSPENDED = "SUSPENDED", "Suspended"


class ParticipationStage(models.TextChoices):
    """Anonymous per-assembly voter progress stage (zero candidate linkage; EVOT-66 / ADR-012)."""

    DRAFT = "DRAFT", "Draft"
    CONFIRMED = "CONFIRMED", "Confirmed"
    CAST = "CAST", "Cast"


class WebAuthnChallengePurpose(models.TextChoices):
    REGISTRATION = "REGISTRATION", "Registration (Enrollment)"
    AUTHENTICATION = "AUTHENTICATION", "Authentication (Verification)"


class NadraCitizen(SoftDeletableAuditModel):
    """Permanent civil-registry record (CNIC encrypted at rest + HMAC lookup hash; never hard-deletable)."""

    cnic_encrypted = models.TextField()
    cnic_lookup_hash = models.CharField(max_length=64, db_index=True)
    cnic_last4 = models.CharField(max_length=4)
    full_name = models.CharField(max_length=255, db_index=True)
    full_name_ur = models.CharField(max_length=255, blank=True)
    civil_status = models.CharField(
        max_length=24,
        choices=CivilStatus.choices,
        default=CivilStatus.ACTIVE,
        db_index=True,
    )
    is_disabled = models.BooleanField(default=False, db_index=True)
    is_deceased = models.BooleanField(default=False, db_index=True)
    province = models.CharField(max_length=100, db_index=True)
    city = models.CharField(max_length=100, db_index=True)
    district = models.CharField(max_length=100, blank=True)
    block_code = models.ForeignKey(
        "constituencies.BlockCode",
        on_delete=models.PROTECT,
        related_name="citizens",
    )
    serial_number = models.PositiveIntegerField()
    preferred_language = models.CharField(max_length=8, default="en")
    last_import_reference = models.CharField(max_length=64, blank=True)

    objects = SoftDeletableManager()
    all_objects = NonDeletableManager()

    class Meta:
        ordering = ["full_name", "serial_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["cnic_lookup_hash"],
                condition=models.Q(is_deleted=False),
                name="uq_active_citizen_cnic_lookup_hash",
            ),
        ]
        indexes = [
            models.Index(fields=["block_code", "serial_number"]),
            models.Index(fields=["is_disabled", "is_deceased", "civil_status"]),
        ]

    def soft_delete(self, *, actor, reason: str) -> None:
        was_deleted = self.is_deleted
        super().soft_delete(actor=actor, reason=reason)
        if not was_deleted and self.is_deleted:
            BlockSerialAssignment.objects.filter(citizen=self).update(
                is_deleted=True,
                deleted_at=self.deleted_at,
                deleted_by=actor,
                deletion_reason=self.deletion_reason,
                updated_by=actor,
                updated_at=self.deleted_at,
                version=models.F("version") + 1,
            )

    @property
    def masked_cnic(self) -> str:
        tail = self.cnic_last4 or "****"
        return f"*****-***{tail[:3]}-{tail[-1]}"

    @property
    def is_eligible_for_mvp_voting(self) -> bool:
        return (
            self.civil_status == CivilStatus.ACTIVE
            and self.is_disabled
            and not self.is_deceased
        )

    def __str__(self) -> str:
        return f"{self.full_name} ({self.masked_cnic})"


class BlockSerialAssignment(SoftDeletableAuditModel):
    """Per-block unique serial number registry linking (block_code, serial_number) -> NadraCitizen (EVOT-90)."""

    block_code = models.ForeignKey(
        "constituencies.BlockCode",
        on_delete=models.PROTECT,
        related_name="serial_assignments",
    )
    serial_number = models.PositiveIntegerField()
    citizen = models.OneToOneField(
        NadraCitizen,
        on_delete=models.PROTECT,
        related_name="serial_assignment",
    )

    objects = SoftDeletableManager()
    all_objects = NonDeletableManager()

    class Meta:
        ordering = ["block_code", "serial_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["block_code", "serial_number"],
                condition=models.Q(is_deleted=False),
                name="uq_block_serial_assignment",
            ),
        ]
        indexes = [
            models.Index(fields=["block_code", "serial_number"], name="idx_block_serial_lookup"),
        ]

    def __str__(self) -> str:
        return f"{self.block_code.code} #{self.serial_number} -> {self.citizen.full_name}"


class BiometricCredential(NonDeletableModel, AuditTrackedModel):
    """WebAuthn/FIDO2 public-key credential linked permanently to NadraCitizen (ADR-011; zero raw images)."""

    citizen = models.ForeignKey(
        NadraCitizen,
        on_delete=models.PROTECT,
        related_name="biometric_credentials",
    )
    credential_id = models.CharField(max_length=512, unique=True, db_index=True)
    public_key = models.TextField()
    sign_count = models.PositiveIntegerField(default=0)
    aaguid = models.CharField(max_length=64, blank=True)
    device_label = models.CharField(max_length=128, blank=True)
    biometric_provider = models.CharField(
        max_length=24,
        choices=BiometricProvider.choices,
        default=BiometricProvider.WEBAUTHN,
        db_index=True,
    )
    revoked_at = models.DateTimeField(null=True, blank=True, db_index=True)
    revoked_by = models.ForeignKey(
        "accounts.AdministrativeUser",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="revoked_biometric_credentials",
    )
    revocation_reason = models.TextField(blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["citizen", "revoked_at"]),
        ]

    @property
    def is_active_credential(self) -> bool:
        return self.revoked_at is None

    def revoke(self, *, actor=None, reason: str = "") -> None:
        if self.revoked_at is None:
            self.revoked_at = timezone.now()
            self.revoked_by = actor
            self.revocation_reason = (reason or "").strip()
            if actor is not None:
                self.updated_by = actor
            self.save(
                update_fields=[
                    "revoked_at",
                    "revoked_by",
                    "revocation_reason",
                    "updated_by",
                    "updated_at",
                ],
            )

    def __str__(self) -> str:
        state = "active" if self.is_active_credential else "revoked"
        return f"Credential({self.citizen.full_name}, {self.biometric_provider}, {state})"


class WebAuthnChallenge(NonDeletableModel, UUIDTimeStampedModel):
    """Short-lived server-tracked WebAuthn challenge preventing replay across enrollment & dual voter login."""

    challenge_token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    challenge_b64 = models.CharField(max_length=255)
    purpose = models.CharField(
        max_length=24,
        choices=WebAuthnChallengePurpose.choices,
        db_index=True,
    )
    auth_method = models.CharField(
        max_length=24,
        choices=AuthMethod.choices,
        blank=True,
    )
    citizen = models.ForeignKey(
        NadraCitizen,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="webauthn_challenges",
    )
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["-created_at"]

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    @property
    def is_consumed(self) -> bool:
        return self.consumed_at is not None

    def __str__(self) -> str:
        return f"WebAuthnChallenge({self.purpose}, consumed={self.is_consumed})"


class Voter(NonDeletableModel, AuditTrackedModel):
    """Election-scoped voter materialized from NadraCitizen (unique per (election, citizen); DEC-005)."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="voters",
    )
    citizen = models.ForeignKey(
        NadraCitizen,
        on_delete=models.PROTECT,
        related_name="election_voters",
    )
    na_election_constituency = models.ForeignKey(
        "constituencies.ElectionConstituency",
        on_delete=models.PROTECT,
        related_name="na_voters",
    )
    pa_election_constituency = models.ForeignKey(
        "constituencies.ElectionConstituency",
        on_delete=models.PROTECT,
        related_name="pa_voters",
    )
    voter_status = models.CharField(
        max_length=24,
        choices=VoterStatus.choices,
        default=VoterStatus.ELIGIBLE,
        db_index=True,
    )
    na_participation_stage = models.CharField(  # noqa: DJ001
        max_length=16,
        choices=ParticipationStage.choices,
        null=True,
        blank=True,
        default=None,
        db_index=True,
        help_text="Anonymous NA progress stage (NULL/DRAFT/CONFIRMED/CAST). Zero candidate linkage.",
    )
    pa_participation_stage = models.CharField(  # noqa: DJ001
        max_length=16,
        choices=ParticipationStage.choices,
        null=True,
        blank=True,
        default=None,
        db_index=True,
        help_text="Anonymous PA progress stage (NULL/DRAFT/CONFIRMED/CAST). Zero candidate linkage.",
    )

    objects = NonDeletableManager()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "citizen"],
                name="uq_election_citizen_voter",
            ),
        ]
        indexes = [
            models.Index(fields=["election", "voter_status"]),
        ]

    def __str__(self) -> str:
        return f"{self.election.code}: {self.citizen.full_name} ({self.voter_status})"


class VoterPollingAssignment(NonDeletableModel, AuditTrackedModel):
    """Resolved NA and PA polling stations & serial ranges for an election-scoped Voter."""

    voter = models.OneToOneField(
        Voter,
        on_delete=models.PROTECT,
        related_name="polling_assignment",
    )
    na_serial_range = models.ForeignKey(
        "polling.PollingStationSerialRange",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="na_voter_assignments",
    )
    pa_serial_range = models.ForeignKey(
        "polling.PollingStationSerialRange",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="pa_voter_assignments",
    )
    na_polling_station = models.ForeignKey(
        "polling.ElectionPollingStation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="na_assigned_voters",
    )
    pa_polling_station = models.ForeignKey(
        "polling.ElectionPollingStation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="pa_assigned_voters",
    )

    objects = NonDeletableManager()

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"PollingAssignment({self.voter})"
