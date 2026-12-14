from django.db import models

from core.models import AuditTrackedModel, NonDeletableManager, NonDeletableModel, UUIDTimeStampedModel


class DataImportType(models.TextChoices):
    NADRA_CITIZENS = "NADRA_CITIZENS", "NADRA Citizens"
    CONSTITUENCIES = "CONSTITUENCIES", "Constituencies"
    BLOCK_MAPPINGS = "BLOCK_MAPPINGS", "Election Block Mappings"
    PARTIES = "PARTIES", "Political Parties & Symbols"
    CANDIDATES = "CANDIDATES", "Election Candidates"
    POLLING_STATIONS = "POLLING_STATIONS", "Polling Stations"
    SERIAL_RANGES = "SERIAL_RANGES", "Polling Station Serial Ranges"


class DataImportStatus(models.TextChoices):
    UPLOADED = "UPLOADED", "Uploaded (Pending Validation)"
    VALIDATED = "VALIDATED", "Validated (Ready to Promote)"
    FAILED = "FAILED", "Validation Failed"
    PROMOTED = "PROMOTED", "Promoted to Production Tables"


class DataImport(NonDeletableModel, AuditTrackedModel):
    """Permanently retained CSV upload record with local file path & SHA-256 checksum (ADR-018 / US-004..006)."""

    import_type = models.CharField(
        max_length=32,
        choices=DataImportType.choices,
        db_index=True,
    )
    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="data_imports",
    )
    original_filename = models.CharField(max_length=255)
    stored_file_path = models.CharField(
        max_length=512,
        help_text="Permanent relative path under MEDIA_ROOT where the raw CSV is retained for audit backtracking.",
    )
    file_sha256 = models.CharField(max_length=64, db_index=True)
    file_size_bytes = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=24,
        choices=DataImportStatus.choices,
        default=DataImportStatus.UPLOADED,
        db_index=True,
    )
    total_rows = models.PositiveIntegerField(default=0)
    valid_rows = models.PositiveIntegerField(default=0)
    error_rows = models.PositiveIntegerField(default=0)
    promoted_rows = models.PositiveIntegerField(default=0)
    promoted_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)

    objects = NonDeletableManager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["import_type", "status"]),
        ]

    def __str__(self) -> str:
        return f"{self.import_type} ({self.original_filename}) [{self.status}]"


class ImportStagingRow(UUIDTimeStampedModel):
    """Validated row staged prior to atomic promotion into production tables."""

    data_import = models.ForeignKey(
        DataImport,
        on_delete=models.CASCADE,
        related_name="staging_rows",
    )
    row_number = models.PositiveIntegerField()
    raw_payload = models.JSONField(default=dict)
    normalized_payload = models.JSONField(default=dict)
    is_valid = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["row_number"]
        constraints = [
            models.UniqueConstraint(fields=["data_import", "row_number"], name="uq_import_staging_row_num"),
        ]

    def __str__(self) -> str:
        return f"Import {self.data_import_id} Row #{self.row_number}"


class ImportRowError(UUIDTimeStampedModel):
    """Structured row-level validation error reported to Admin Portal before promotion."""

    data_import = models.ForeignKey(
        DataImport,
        on_delete=models.CASCADE,
        related_name="row_errors",
    )
    row_number = models.PositiveIntegerField()
    field_name = models.CharField(max_length=100, blank=True)
    error_code = models.CharField(max_length=64, db_index=True)
    message = models.TextField()

    class Meta:
        ordering = ["row_number", "created_at"]
        indexes = [
            models.Index(fields=["data_import", "row_number"]),
        ]

    def __str__(self) -> str:
        return f"Import {self.data_import_id} Row #{self.row_number} [{self.error_code}]"
