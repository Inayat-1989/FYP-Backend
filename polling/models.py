from django.db import models
from django.db.models import F, Q

from core.models import (
    AuditTrackedModel,
    NonDeletableManager,
    NonDeletableModel,
    SoftDeletableAuditModel,
    SoftDeletableManager,
)


class PollingStation(SoftDeletableAuditModel):
    """Physical polling station venue reusable across elections."""

    code = models.CharField(max_length=32, unique=True, db_index=True)
    name = models.CharField(max_length=255)
    name_ur = models.CharField(max_length=255, blank=True)
    province = models.CharField(max_length=100, db_index=True)
    city = models.CharField(max_length=100, db_index=True)
    address = models.TextField(blank=True)
    is_accessible_venue = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True, db_index=True)

    objects = SoftDeletableManager()
    all_objects = NonDeletableManager()

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} - {self.name}"


class ElectionPollingStation(NonDeletableModel, AuditTrackedModel):
    """Election-scoped activation of a PollingStation."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="election_polling_stations",
    )
    polling_station = models.ForeignKey(
        PollingStation,
        on_delete=models.PROTECT,
        related_name="election_assignments",
    )
    booth_count = models.PositiveSmallIntegerField(default=1)
    is_active = models.BooleanField(default=True, db_index=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["election", "polling_station__code"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "polling_station"],
                name="uq_election_polling_station",
            ),
            models.CheckConstraint(
                condition=Q(booth_count__gte=1),
                name="chk_booth_count_gte_1",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.election.code} / {self.polling_station.code}"


class PollingStationConstituency(NonDeletableModel, AuditTrackedModel):
    """Links an ElectionPollingStation to an NA or PA ElectionConstituency."""

    election_polling_station = models.ForeignKey(
        ElectionPollingStation,
        on_delete=models.PROTECT,
        related_name="constituency_links",
    )
    election_constituency = models.ForeignKey(
        "constituencies.ElectionConstituency",
        on_delete=models.PROTECT,
        related_name="polling_station_links",
    )

    objects = NonDeletableManager()

    class Meta:
        ordering = ["election_polling_station", "election_constituency"]
        verbose_name_plural = "polling station constituencies"
        constraints = [
            models.UniqueConstraint(
                fields=["election_polling_station", "election_constituency"],
                name="uq_eps_constituency",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.election_polling_station.polling_station.code} -> "
            f"{self.election_constituency.constituency.code}"
        )


class PollingStationSerialRange(NonDeletableModel, AuditTrackedModel):
    """Configurable non-overlapping voter serial-number range per block & assembly (ADR-015)."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        related_name="serial_ranges",
    )
    polling_station_constituency = models.ForeignKey(
        PollingStationConstituency,
        on_delete=models.PROTECT,
        related_name="serial_ranges",
    )
    block_code = models.ForeignKey(
        "constituencies.BlockCode",
        on_delete=models.PROTECT,
        related_name="serial_ranges",
    )
    serial_start = models.PositiveIntegerField()
    serial_end = models.PositiveIntegerField()

    objects = NonDeletableManager()

    class Meta:
        ordering = ["election", "block_code__code", "serial_start"]
        constraints = [
            models.CheckConstraint(
                condition=Q(serial_start__gte=1) & Q(serial_end__gte=F("serial_start")),
                name="chk_serial_range_valid",
            ),
        ]
        indexes = [
            models.Index(fields=["election", "block_code", "serial_start", "serial_end"]),
        ]

    @property
    def capacity(self) -> int:
        return (self.serial_end - self.serial_start) + 1

    def __str__(self) -> str:
        return (
            f"{self.election.code} / {self.block_code.code} "
            f"[{self.serial_start}-{self.serial_end}] -> "
            f"{self.polling_station_constituency.election_polling_station.polling_station.code}"
        )
