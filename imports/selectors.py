from django.db.models import Count, QuerySet
from django.utils import timezone

from imports.models import DataImport, DataImportStatus, ImportRowError, ImportStagingRow


def get_data_imports_queryset() -> QuerySet[DataImport]:
    return DataImport.objects.select_related("election", "created_by", "updated_by").order_by("-created_at")


def get_import_errors_queryset(data_import: DataImport) -> QuerySet[ImportRowError]:
    return ImportRowError.objects.filter(data_import=data_import).order_by("row_number", "created_at")


def get_import_staging_rows_queryset(data_import: DataImport) -> QuerySet[ImportStagingRow]:
    return ImportStagingRow.objects.filter(data_import=data_import).order_by("row_number")


def get_imports_summary() -> dict:
    status_counts = dict(
        DataImport.objects.values("status").annotate(count=Count("id")).values_list("status", "count"),
    )
    type_counts = list(
        DataImport.objects.values("import_type").annotate(count=Count("id")).order_by("import_type"),
    )
    return {
        "generated_at": timezone.now(),
        "total_imports": DataImport.objects.count(),
        "validated_imports": status_counts.get(DataImportStatus.VALIDATED, 0),
        "failed_imports": status_counts.get(DataImportStatus.FAILED, 0),
        "promoted_imports": status_counts.get(DataImportStatus.PROMOTED, 0),
        "imports_by_type": [{"import_type": row["import_type"], "count": row["count"]} for row in type_counts],
    }
