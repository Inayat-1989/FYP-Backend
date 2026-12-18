from django.db import models
from django.db.models import Q

from core.enums import AssemblyType
from core.models import (
    AuditTrackedModel,
    NonDeletableManager,
    NonDeletableModel,
    SoftDeletableAuditModel,
    SoftDeletableManager,
)


class Constituency(SoftDeletableAuditModel):
    """National Assembly (NA) or Provincial Assembly (PA) electoral constituency."""

    code = models.CharField(max_length=32, unique=True, db_index=True)
    name = models.CharField(max_length=255)
    name_ur = models.CharField(max_length=255, blank=True)
    assembly_type = models.CharField(
        max_length=16,
        choices=AssemblyType.choices,
        db_index=True,
    )
    parent_na_constituency = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="provincial_constituencies",
    )
    province = models.CharField(max_length=100, db_index=True)
    district = models.CharField(max_length=100, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    objects = SoftDeletableManager()
    all_objects = NonDeletableManager()

    class Meta:
        ordering = ["code"]
        verbose_name_plural = "constituencies"
        constraints = [
            models.CheckConstraint(
                condition=~Q(assembly_type=AssemblyType.NATIONAL) | Q(parent_na_constituency__isnull=True),
                name="chk_na_constituency_has_no_parent",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.code} ({self.assembly_type})"


class BlockCode(SoftDeletableAuditModel):
    """Census/electoral block code linking citizens to NA & PA constituencies."""

    code = models.CharField(max_length=32, unique=True, db_index=True)
    province = models.CharField(max_length=100, db_index=True)
    city = models.CharField(max_length=100, db_index=True)
    district = models.CharField(max_length=100, blank=True)
    area_name = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    objects = SoftDeletableManager()
    all_objects = NonDeletableManager()

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} ({self.city}, {self.province})"


class ElectionConstituency(NonDeletableModel, AuditTrackedModel):
    """Election-scoped participation of a Constituency with declared eligible voter count."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="election_constituencies",
    )
    constituency = models.ForeignKey(
        Constituency,
        on_delete=models.PROTECT,
        related_name="election_participations",
    )
    assembly_type = models.CharField(
        max_length=16,
        choices=AssemblyType.choices,
        db_index=True,
    )
    expected_eligible_voters = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True, db_index=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["election", "constituency__code"]
        verbose_name_plural = "election constituencies"
        constraints = [
            models.UniqueConstraint(
                fields=["election", "constituency"],
                name="uq_election_constituency",
            ),
        ]
        indexes = [
            models.Index(fields=["election", "assembly_type"]),
        ]

    def __str__(self) -> str:
        return f"{self.election.code} / {self.constituency.code}"


class ElectionBlockMapping(NonDeletableModel, AuditTrackedModel):
    """Maps each BlockCode inside an election to both one NA and one PA ElectionConstituency."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="block_mappings",
    )
    block_code = models.ForeignKey(
        BlockCode,
        on_delete=models.PROTECT,
        related_name="election_mappings",
    )
    na_election_constituency = models.ForeignKey(
        ElectionConstituency,
        on_delete=models.PROTECT,
        related_name="na_block_mappings",
    )
    pa_election_constituency = models.ForeignKey(
        ElectionConstituency,
        on_delete=models.PROTECT,
        related_name="pa_block_mappings",
    )
    na_voter_count = models.PositiveIntegerField(default=0)
    pa_voter_count = models.PositiveIntegerField(default=0)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["election", "block_code__code"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "block_code"],
                name="uq_election_block_mapping",
            ),
        ]
        indexes = [
            models.Index(fields=["election", "na_election_constituency"]),
            models.Index(fields=["election", "pa_election_constituency"]),
        ]

    def __str__(self) -> str:
        return (
            f"{self.election.code}: {self.block_code.code} -> "
            f"{self.na_election_constituency.constituency.code} / "
            f"{self.pa_election_constituency.constituency.code}"
        )
