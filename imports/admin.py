from django.contrib import admin

from core.admin import NonDeletableAdminMixin
from imports.models import DataImport, ImportRowError, ImportStagingRow


@admin.register(DataImport)
class DataImportAdmin(NonDeletableAdminMixin):
    list_display = (
        "import_type",
        "original_filename",
        "status",
        "total_rows",
        "valid_rows",
        "error_rows",
        "promoted_rows",
        "created_at",
    )
    list_filter = ("import_type", "status")
    search_fields = ("original_filename", "file_sha256")
    readonly_fields = ("stored_file_path", "file_sha256", "file_size_bytes", "promoted_at", "created_at", "updated_at")


@admin.register(ImportRowError)
class ImportRowErrorAdmin(admin.ModelAdmin):
    list_display = ("data_import", "row_number", "field_name", "error_code", "created_at")
    list_filter = ("error_code",)
    search_fields = ("message", "field_name")


@admin.register(ImportStagingRow)
class ImportStagingRowAdmin(admin.ModelAdmin):
    list_display = ("data_import", "row_number", "is_valid", "created_at")
    list_filter = ("is_valid",)
