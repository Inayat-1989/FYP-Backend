from django.db import models
from django.db.models import Q

from core.models import (
    AuditTrackedModel,
    NonDeletableManager,
    NonDeletableModel,
    SoftDeletableAuditModel,
    SoftDeletableManager,
)


class PoliticalParty(SoftDeletableAuditModel):
    """Registered political party or independent candidate grouping."""

    code = models.CharField(max_length=32, unique=True, db_index=True)
    name = models.CharField(max_length=255, unique=True)
    name_ur = models.CharField(max_length=255, blank=True)
    short_name = models.CharField(max_length=64, blank=True)
    flag_image = models.FileField(
        upload_to="party_flags/",
        blank=True,
        default="",
        help_text="Uploaded party flag image (PNG, JPEG, WEBP, or SVG).",
    )
    is_independent_group = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True, db_index=True)

    objects = SoftDeletableManager()
    all_objects = NonDeletableManager()

    class Meta:
        ordering = ["code"]
        verbose_name_plural = "political parties"

    def __str__(self) -> str:
        return f"{self.code} - {self.name}"


class ElectoralSymbol(SoftDeletableAuditModel):
    """Electoral ballot symbol with bilingual English + Urdu TTS metadata (ADR-019/ADR-021)."""

    code = models.CharField(max_length=64, unique=True, db_index=True)
    name = models.CharField(max_length=128, unique=True)
    name_ur = models.CharField(max_length=128, blank=True)
    party = models.ForeignKey(
        PoliticalParty,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="symbols",
    )
    image_path = models.CharField(
        max_length=512,
        blank=True,
        help_text="Local relative path under server media storage for symbol artwork.",
    )
    symbol_image = models.FileField(
        upload_to="electoral_symbols/",
        blank=True,
        default="",
        help_text="Uploaded electoral symbol artwork (PNG, JPEG, WEBP, or SVG).",
    )
    tts_label = models.CharField(
        max_length=255,
        help_text="English spoken symbol label for headphone TTS narration.",
    )
    tts_label_ur = models.CharField(
        max_length=255,
        blank=True,
        help_text="Urdu spoken symbol label for headphone TTS narration.",
    )
    accessible_description = models.TextField(
        help_text="Detailed English accessible description for visually impaired voters.",
    )
    accessible_description_ur = models.TextField(
        blank=True,
        help_text="Detailed Urdu accessible description for visually impaired voters.",
    )
    is_active = models.BooleanField(default=True, db_index=True)

    objects = SoftDeletableManager()
    all_objects = NonDeletableManager()

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} - {self.name}"


class Candidate(SoftDeletableAuditModel):
    """Master candidate profile reusable across elections."""

    full_name = models.CharField(max_length=255, db_index=True)
    full_name_ur = models.CharField(max_length=255, blank=True)
    cnic_lookup_hash = models.CharField(max_length=64, blank=True, db_index=True)
    party = models.ForeignKey(
        PoliticalParty,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="candidates",
    )
    biography = models.TextField(blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    objects = SoftDeletableManager()
    all_objects = NonDeletableManager()

    class Meta:
        ordering = ["full_name"]

    def __str__(self) -> str:
        return self.full_name


class ElectionCandidate(NonDeletableModel, AuditTrackedModel):
    """Election- and constituency-scoped candidate nomination with bilingual TTS & confirmation scripts."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="election_candidates",
    )
    election_constituency = models.ForeignKey(
        "constituencies.ElectionConstituency",
        on_delete=models.PROTECT,
        related_name="candidates",
    )
    candidate = models.ForeignKey(
        Candidate,
        on_delete=models.PROTECT,
        related_name="nominations",
    )
    party = models.ForeignKey(
        PoliticalParty,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="election_nominations",
    )
    symbol = models.ForeignKey(
        ElectoralSymbol,
        on_delete=models.PROTECT,
        related_name="election_nominations",
    )
    ballot_position = models.PositiveSmallIntegerField()
    is_approved = models.BooleanField(default=True, db_index=True)
    tts_label = models.CharField(max_length=300, blank=True)
    tts_label_ur = models.CharField(max_length=300, blank=True)
    accessible_description = models.TextField(blank=True)
    accessible_description_ur = models.TextField(blank=True)
    confirmation_prompt = models.CharField(max_length=400, blank=True)
    confirmation_prompt_ur = models.CharField(max_length=400, blank=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["election_constituency", "ballot_position"]
        constraints = [
            models.UniqueConstraint(
                fields=["election_constituency", "candidate"],
                name="uq_ec_candidate",
            ),
            models.UniqueConstraint(
                fields=["election_constituency", "symbol"],
                name="uq_ec_symbol",
            ),
            models.UniqueConstraint(
                fields=["election_constituency", "ballot_position"],
                name="uq_ec_ballot_position",
            ),
            models.CheckConstraint(
                condition=Q(ballot_position__gte=1),
                name="chk_ballot_position_gte_1",
            ),
        ]
        indexes = [
            models.Index(fields=["election", "election_constituency"]),
        ]

    def __str__(self) -> str:
        return (
            f"#{self.ballot_position} {self.candidate.full_name} "
            f"({self.election_constituency.constituency.code})"
        )
