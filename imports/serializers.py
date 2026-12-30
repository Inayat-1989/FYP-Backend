from rest_framework import serializers

from core.enums import AdminRole
from elections.models import Election
from imports.models import DataImport, DataImportType, ImportRowError, ImportStagingRow


class DataImportSerializer(serializers.ModelSerializer):
    election_code = serializers.CharField(source="election.code", read_only=True, default=None)
    created_by_username = serializers.CharField(source="created_by.username", read_only=True, default=None)
    stored_file_path = serializers.SerializerMethodField()

    class Meta:
        model = DataImport
        fields = [
            "id",
            "import_type",
            "election",
            "election_code",
            "original_filename",
            "stored_file_path",
            "file_sha256",
            "file_size_bytes",
            "status",
            "total_rows",
            "valid_rows",
            "error_rows",
            "promoted_rows",
            "promoted_at",
            "notes",
            "created_at",
            "updated_at",
            "created_by",
            "created_by_username",
        ]
        read_only_fields = fields

    def get_stored_file_path(self, obj: DataImport) -> str:
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if getattr(user, "role", None) in {AdminRole.SUPER_ADMIN, AdminRole.CREATOR_SUPERUSER}:
            return obj.stored_file_path
        return "***RESTRICTED***"


class ImportRowErrorSerializer(serializers.ModelSerializer):
    class Meta:
        model = ImportRowError
        fields = ["id", "row_number", "field_name", "error_code", "message", "created_at"]
        read_only_fields = fields


class ImportStagingRowSerializer(serializers.ModelSerializer):
    class Meta:
        model = ImportStagingRow
        fields = ["id", "row_number", "raw_payload", "is_valid", "created_at"]
        read_only_fields = fields


class DataImportUploadSerializer(serializers.Serializer):
    import_type = serializers.ChoiceField(choices=DataImportType.choices)
    election = serializers.PrimaryKeyRelatedField(
        queryset=Election.objects.all(),
        required=False,
        allow_null=True,
        default=None,
    )
    file = serializers.FileField(required=False, allow_null=True)
    filename = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    csv_content = serializers.CharField(required=False, allow_blank=True, default="")
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    async_mode = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs: dict) -> dict:
        uploaded = attrs.get("file")
        csv_content = attrs.get("csv_content", "")
        if uploaded is None and not csv_content.strip():
            raise serializers.ValidationError("Provide either a multipart .csv 'file' or raw 'csv_content'.")
        return attrs


class ImportTypeCountSerializer(serializers.Serializer):
    import_type = serializers.CharField()
    count = serializers.IntegerField()


class ImportsSummarySerializer(serializers.Serializer):
    generated_at = serializers.DateTimeField()
    total_imports = serializers.IntegerField()
    validated_imports = serializers.IntegerField()
    failed_imports = serializers.IntegerField()
    promoted_imports = serializers.IntegerField()
    imports_by_type = ImportTypeCountSerializer(many=True)
