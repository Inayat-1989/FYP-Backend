import io

from django.http import FileResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import (
    BlockDeletePermission,
    IsElectionManagerOrAbove,
    IsSuperAdminOrAbove,
    IsViewerOrAbove,
)
from audit.services import record_audit_event
from core.enums import AdminRole
from core.exceptions import DomainError
from core.mixins import NonDeletableViewSetMixin, get_client_ip, get_user_agent
from governance.models import ApprovalRequestType
from governance.serializers import ChangeApprovalRequestSerializer, PendingApprovalAcceptedSerializer
from governance.services import submit_approval_request
from imports.models import DataImportStatus
from imports.selectors import (
    get_data_imports_queryset,
    get_import_errors_queryset,
    get_import_staging_rows_queryset,
    get_imports_summary,
)
from imports.serializers import (
    DataImportSerializer,
    DataImportUploadSerializer,
    ImportRowErrorSerializer,
    ImportsSummarySerializer,
    ImportStagingRowSerializer,
)
from imports.services import promote_data_import, resolve_stored_import_path, upload_and_stage_csv


class ImportsSummaryView(APIView):
    """Server-aggregated CSV import KPIs for Admin Portal (ADR-023)."""

    permission_classes = [IsViewerOrAbove]

    @extend_schema(
        tags=["CSV Data Imports"],
        summary="Get aggregated CSV import KPIs",
        responses={200: ImportsSummarySerializer},
    )
    def get(self, request: Request) -> Response:
        return Response(ImportsSummarySerializer(get_imports_summary()).data, status=status.HTTP_200_OK)


class DataImportUploadView(APIView):
    """Upload a .csv file, save permanently with SHA-256 checksum, and validate rows (US-004..006)."""

    permission_classes = [IsElectionManagerOrAbove]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    @extend_schema(
        tags=["CSV Data Imports"],
        summary="Upload and validate a NADRA or ECP setup CSV file (retained permanently on disk)",
        request=DataImportUploadSerializer,
        responses={201: DataImportSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = DataImportUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uploaded_file = serializer.validated_data.get("file")
        if uploaded_file is not None:
            filename = uploaded_file.name
            raw_bytes = uploaded_file.read()
        else:
            filename = serializer.validated_data.get("filename") or "upload.csv"
            raw_bytes = serializer.validated_data["csv_content"].encode("utf-8")

        data_import = upload_and_stage_csv(
            actor=request.user,
            import_type=serializer.validated_data["import_type"],
            original_filename=filename,
            raw_bytes=raw_bytes,
            election=serializer.validated_data.get("election"),
            notes=serializer.validated_data.get("notes", ""),
            async_mode=serializer.validated_data.get("async_mode", False),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(
            DataImportSerializer(data_import, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


@extend_schema_view(
    list=extend_schema(tags=["CSV Data Imports"], summary="List CSV data imports (paginated, filterable)"),
    retrieve=extend_schema(tags=["CSV Data Imports"], summary="Retrieve a CSV data import record"),
)
class DataImportViewSet(NonDeletableViewSetMixin, viewsets.ReadOnlyModelViewSet):
    """Admin Explorer & promotion controls for permanently retained CSV uploads (DELETE blocked -> 405)."""

    serializer_class = DataImportSerializer
    permission_classes = [IsViewerOrAbove, BlockDeletePermission]
    filterset_fields = ["import_type", "status", "election"]
    search_fields = ["original_filename", "file_sha256", "notes"]
    ordering_fields = ["created_at", "promoted_at", "total_rows"]
    http_method_names = ["get", "post", "delete", "head", "options"]
    protected_resource_name = "DataImport"

    def get_queryset(self):
        return get_data_imports_queryset()

    @extend_schema(
        tags=["CSV Data Imports"],
        summary="List row-level validation errors for a CSV import",
        responses={200: ImportRowErrorSerializer(many=True)},
    )
    @action(detail=True, methods=["get"], url_path="errors")
    def errors(self, request: Request, pk=None) -> Response:
        data_import = self.get_object()
        qs = get_import_errors_queryset(data_import)
        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response(ImportRowErrorSerializer(page, many=True).data)
        return Response(ImportRowErrorSerializer(qs, many=True).data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["CSV Data Imports"],
        summary="List staged rows preview for a CSV import (CNIC masked)",
        responses={200: ImportStagingRowSerializer(many=True)},
    )
    @action(detail=True, methods=["get"], url_path="staging-rows")
    def staging_rows(self, request: Request, pk=None) -> Response:
        data_import = self.get_object()
        qs = get_import_staging_rows_queryset(data_import)
        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response(ImportStagingRowSerializer(page, many=True).data)
        return Response(ImportStagingRowSerializer(qs, many=True).data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["CSV Data Imports"],
        summary="Promote a validated CSV import (Maker-Checker: ELECTION_MANAGER submits for SUPER_ADMIN approval)",
        request=None,
        responses={200: DataImportSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    @action(detail=True, methods=["post"], url_path="promote", permission_classes=[IsElectionManagerOrAbove])
    def promote(self, request: Request, pk=None) -> Response:
        data_import = self.get_object()
        if request.user.role == AdminRole.ELECTION_MANAGER:
            if data_import.status != DataImportStatus.VALIDATED or data_import.error_rows > 0:
                raise DomainError(
                    detail=(
                        f"CSV import '{data_import.original_filename}' cannot be promoted in status "
                        f"'{data_import.status}' ({data_import.error_rows} error rows)."
                    ),
                    code="IMPORT_NOT_PROMOTABLE",
                )
            approval_req = submit_approval_request(
                actor=request.user,
                request_type=ApprovalRequestType.CSV_PROMOTE,
                target_model="DataImport",
                target_id=str(data_import.id),
                target_label=f"{data_import.import_type}: {data_import.original_filename}",
                proposed_payload={"import_type": data_import.import_type, "valid_rows": data_import.valid_rows},
                before_snapshot={"status": data_import.status},
                reason=f"Promote validated CSV batch '{data_import.original_filename}' to live tables.",
                ip_address=get_client_ip(request),
                user_agent=get_user_agent(request),
            )
            return Response(
                {
                    "pending_approval": True,
                    "message": (
                        f"CSV promotion '{data_import.original_filename}' submitted to Super Admin Approval Queue."
                    ),
                    "approval_request": ChangeApprovalRequestSerializer(approval_req).data,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        promoted = promote_data_import(
            data_import=data_import,
            actor=request.user,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(DataImportSerializer(promoted, context={"request": request}).data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["CSV Data Imports"],
        summary="Download retained raw CSV file (SUPER_ADMIN / CREATOR_SUPERUSER only; audited)",
        responses={200: OpenApiTypes.BINARY},
    )
    @action(detail=True, methods=["get"], url_path="download", permission_classes=[IsSuperAdminOrAbove])
    def download(self, request: Request, pk=None) -> FileResponse:
        data_import = self.get_object()
        file_path = resolve_stored_import_path(data_import)
        record_audit_event(
            action="DATA_IMPORT_DOWNLOADED",
            resource_type="DataImport",
            resource_id=str(data_import.id),
            actor=request.user,
            reason=f"Downloaded retained {data_import.import_type} CSV '{data_import.original_filename}'.",
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
            metadata={
                "import_type": data_import.import_type,
                "file_sha256": data_import.file_sha256,
                "original_filename": data_import.original_filename,
            },
        )
        response = FileResponse(
            io.BytesIO(file_path.read_bytes()),
            content_type="text/csv",
            as_attachment=True,
            filename=data_import.original_filename,
        )
        response["Cache-Control"] = "no-store"
        return response
