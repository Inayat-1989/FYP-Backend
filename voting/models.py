import hashlib
from datetime import datetime

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.enums import AssemblyType, AuthMethod
from core.models import (
    AuditTrackedModel,
    ImmutableManager,
    ImmutableModel,
    NonDeletableManager,
    NonDeletableModel,
    UUIDTimeStampedModel,
)


class VoterSession(NonDeletableModel, UUIDTimeStampedModel):
    """Timed, revocable voting-booth session enforcing idle and absolute timeouts (US-011 / ADR-011)."""

    voter = models.ForeignKey(
        "voters.Voter",
        on_delete=models.PROTECT,
        related_name="sessions",
    )
    auth_method = models.CharField(
        max_length=24,
        choices=AuthMethod.choices,
        db_index=True,
    )
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    ballot_shuffle_seed = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text=(
            "Ephemeral per-session seed for randomized NA/PA candidate numbering (EVOT-67). "
            "Never linked to AnonymousBallot."
        ),
    )
    issued_at = models.DateTimeField(auto_now_add=True, db_index=True)
    last_activity_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(db_index=True)
    revoked_at = models.DateTimeField(null=True, blank=True, db_index=True)
    revocation_reason = models.CharField(max_length=255, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["-issued_at"]
        indexes = [
            models.Index(fields=["voter", "revoked_at"]),
        ]

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    @property
    def is_idle_expired(self) -> bool:
        idle_minutes = getattr(settings, "VOTER_SESSION_IDLE_MINUTES", 10)
        return (timezone.now() - self.last_activity_at).total_seconds() >= idle_minutes * 60

    @property
    def remaining_seconds(self) -> int:
        if self.is_revoked:
            return 0
        now = timezone.now()
        abs_left = int((self.expires_at - now).total_seconds())
        idle_minutes = getattr(settings, "VOTER_SESSION_IDLE_MINUTES", 10)
        idle_left = int((idle_minutes * 60) - (now - self.last_activity_at).total_seconds())
        return max(0, min(abs_left, idle_left))

    @property
    def is_active_session(self) -> bool:
        return (
            not self.is_revoked
            and not self.is_expired
            and not self.is_idle_expired
            and self.voter.citizen.is_eligible_for_mvp_voting
        )

    def revoke(self, *, reason: str = "") -> None:
        if self.revoked_at is None:
            self.revoked_at = timezone.now()
            self.revocation_reason = reason[:255]
            self.save(update_fields=["revoked_at", "revocation_reason", "updated_at"])

    def __str__(self) -> str:
        state = "revoked" if self.is_revoked else "active"
        return f"VoterSession({self.voter.citizen.full_name}, {self.auth_method}, {state})"


class BallotStyle(NonDeletableModel, AuditTrackedModel):
    """Per-constituency ballot metadata and bilingual voice instructions."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="ballot_styles",
    )
    election_constituency = models.ForeignKey(
        "constituencies.ElectionConstituency",
        on_delete=models.PROTECT,
        related_name="ballot_styles",
    )
    title = models.CharField(max_length=255)
    title_ur = models.CharField(max_length=255, blank=True)
    instructions_en = models.TextField(blank=True)
    instructions_ur = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["election", "election_constituency"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "election_constituency"],
                name="uq_ballot_style_election_constituency",
            ),
        ]

    def __str__(self) -> str:
        return f"BallotStyle({self.election.code} / {self.election_constituency.constituency.code})"


class VotingParticipation(NonDeletableModel, AuditTrackedModel):
    """Atomic double-vote lock per (election, voter, assembly_type). NEVER linked to AnonymousBallot."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="participations",
    )
    voter = models.ForeignKey(
        "voters.Voter",
        on_delete=models.PROTECT,
        related_name="participations",
    )
    election_constituency = models.ForeignKey(
        "constituencies.ElectionConstituency",
        on_delete=models.PROTECT,
        related_name="participations",
    )
    assembly_type = models.CharField(
        max_length=16,
        choices=AssemblyType.choices,
        db_index=True,
    )
    authorized_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["-authorized_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "voter", "assembly_type"],
                name="uq_participation_election_voter_assembly",
            ),
        ]
        indexes = [
            models.Index(fields=["election", "election_constituency"]),
        ]

    def __str__(self) -> str:
        return f"Participation({self.election.code}, {self.voter_id}, {self.assembly_type})"


class BallotIssuance(ImmutableModel, UUIDTimeStampedModel):
    """Unlinked blind-signature issuance counter. ZERO FK to Voter, NadraCitizen, or AnonymousBallot."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="ballot_issuances",
    )
    election_constituency = models.ForeignKey(
        "constituencies.ElectionConstituency",
        on_delete=models.PROTECT,
        related_name="ballot_issuances",
    )
    assembly_type = models.CharField(
        max_length=16,
        choices=AssemblyType.choices,
        db_index=True,
    )
    key_fingerprint = models.CharField(max_length=64, db_index=True)
    issued_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = ImmutableManager()

    class Meta:
        ordering = ["-issued_at"]

    def __str__(self) -> str:
        return f"BallotIssuance({self.election.code}, {self.assembly_type})"


GENESIS_BALLOT_HASH = "0" * 64


def minute_bucket_now() -> datetime:
    """Return current UTC timestamp truncated to the minute to prevent timing correlation (ADR-024)."""
    return timezone.now().replace(second=0, microsecond=0)


def compute_anonymous_ballot_hash(
    *,
    previous_ballot_hash: str,
    chain_sequence: int,
    election_id: str,
    election_constituency_id: str,
    assembly_type: str,
    election_candidate_id: str,
    token_hash: str,
    receipt_code: str,
) -> str:
    """Deterministic SHA-256 ballot chain link (ADR-024; zero voter PII)."""
    payload = "|".join(
        [
            previous_ballot_hash or GENESIS_BALLOT_HASH,
            str(chain_sequence),
            str(election_id),
            str(election_constituency_id),
            str(assembly_type),
            str(election_candidate_id),
            str(token_hash),
            str(receipt_code),
        ],
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class AnonymousBallot(ImmutableModel, UUIDTimeStampedModel):
    """Strictly anonymous, append-only cast ballot with SHA-256 tamper-evident chain (ADR-012 / ADR-024)."""

    created_at = models.DateTimeField(default=minute_bucket_now, editable=False, db_index=True)
    updated_at = models.DateTimeField(default=minute_bucket_now, editable=False)
    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="anonymous_ballots",
    )
    election_constituency = models.ForeignKey(
        "constituencies.ElectionConstituency",
        on_delete=models.PROTECT,
        related_name="anonymous_ballots",
    )
    assembly_type = models.CharField(
        max_length=16,
        choices=AssemblyType.choices,
        db_index=True,
    )
    election_candidate = models.ForeignKey(
        "candidates.ElectionCandidate",
        on_delete=models.PROTECT,
        related_name="anonymous_ballots",
    )
    token_hash = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
        help_text="Unique SHA-256 hash of unblinded one-time token blocking ballot replays.",
    )
    receipt_code = models.CharField(max_length=24, unique=True, db_index=True)
    signature_verified = models.BooleanField(default=True)
    chain_sequence = models.PositiveIntegerField(
        default=0,
        db_index=True,
        help_text="Monotonic per-(election, election_constituency) ballot sequence number (ADR-024).",
    )
    previous_ballot_hash = models.CharField(
        max_length=64,
        default=GENESIS_BALLOT_HASH,
        help_text="SHA-256 hash of the preceding AnonymousBallot in this constituency chain.",
    )
    ballot_hash = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
        help_text="Tamper-evident SHA-256 commitment linking this ballot to the prior chain entry.",
    )
    cast_at = models.DateTimeField(default=minute_bucket_now, db_index=True)

    objects = ImmutableManager()

    class Meta:
        ordering = ["-cast_at"]
        indexes = [
            models.Index(fields=["election", "election_constituency"]),
            models.Index(fields=["election", "election_candidate"]),
            models.Index(fields=["election", "election_constituency", "chain_sequence"]),
        ]

    def save(self, *args, **kwargs) -> None:
        if self._state.adding:
            bucket = (
                self.cast_at.replace(second=0, microsecond=0)
                if self.cast_at is not None
                else minute_bucket_now()
            )
            self.cast_at = bucket
            self.created_at = bucket
            self.updated_at = bucket
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"AnonymousBallot({self.election.code}, {self.assembly_type}, {self.receipt_code})"
