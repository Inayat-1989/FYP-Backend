from typing import Any

from django.core.files.uploadedfile import UploadedFile
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.permissions import IsElectionManagerOrAbove
from core.enums import AdminRole
from core.mixins import get_client_ip, get_user_agent
from governance.models import ApprovalRequestType
from governance.serializers import (
    ChangeApprovalRequestSerializer,
    PendingApprovalAcceptedSerializer,
    SoftDeleteReasonSerializer,
    SoftDeleteResultSerializer,
)
from governance.services import (
    STAGED_UPLOAD_PATH_KEY,
    assert_master_record_not_frozen,
    delete_staged_files,
    json_safe,
    soft_delete_governed_record,
    stage_uploaded_file,
    submit_approval_request,
)


def _prepare_approval_payload(validated_data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Stage UploadedFile values safely on disk and convert all remaining values to JSON-safe primitives."""
    prepared: dict[str, Any] = {}
    staged_paths: list[str] = []
    try:
        for field, value in validated_data.items():
            if isinstance(value, UploadedFile):
                staged = stage_uploaded_file(value)
                staged_paths.append(staged[STAGED_UPLOAD_PATH_KEY])
                prepared[field] = staged
            else:
                prepared[field] = json_safe(value)
    except Exception:
        delete_staged_files(staged_paths)
        raise
    return prepared, staged_paths


class GovernedMasterMixin:
    """Enforces Approval-Triggered Seal & Maker-Checker on Tier-C master ViewSets."""

    governed_model_name: str = ""

    def _model_name(self, instance: Any | None = None) -> str:
        if self.governed_model_name:
            return self.governed_model_name
        return instance.__class__.__name__ if instance is not None else ""

    def _maybe_queue_master_create(
        self,
        *,
        request: Request,
        validated_data: dict[str, Any],
        target_label: str = "",
    ) -> Response | None:
        """If caller is ELECTION_MANAGER, stage any uploads and submit MASTER_CREATE to Approval Queue (202)."""
        if request.user.role != AdminRole.ELECTION_MANAGER:
            return None

        model_name = self._model_name()
        label = (target_label or f"New {model_name}").strip()
        prepared_payload, staged_paths = _prepare_approval_payload(validated_data)

        try:
            approval_req = submit_approval_request(
                actor=request.user,
                request_type=ApprovalRequestType.MASTER_CREATE,
                target_model=model_name,
                target_id="",
                target_label=f"{model_name}: {label}",
                proposed_payload=prepared_payload,
                before_snapshot={},
                reason=f"Create master {model_name} '{label}'.",
                ip_address=get_client_ip(request),
                user_agent=get_user_agent(request),
                allow_staged_uploads=True,
            )
        except Exception:
            delete_staged_files(staged_paths)
            raise

        return Response(
            {
                "pending_approval": True,
                "message": f"Creation of {model_name} '{label}' submitted to Super Admin Approval Queue.",
                "approval_request": ChangeApprovalRequestSerializer(approval_req).data,
            },
            status=status.HTTP_202_ACCEPTED,
        )

    def _maybe_queue_master_update(
        self,
        *,
        request: Request,
        instance: Any,
        validated_data: dict[str, Any],
    ) -> Response | None:
        """Verify record is unfrozen; if caller is ELECTION_MANAGER, submit to Approval Queue (202)."""
        assert_master_record_not_frozen(instance, action_label="update")

        if request.user.role != AdminRole.ELECTION_MANAGER:
            return None

        before = {field: json_safe(getattr(instance, field, None)) for field in validated_data}
        prepared_payload, staged_paths = _prepare_approval_payload(validated_data)
        model_name = self._model_name(instance)

        try:
            approval_req = submit_approval_request(
                actor=request.user,
                request_type=ApprovalRequestType.MASTER_UPDATE,
                target_model=model_name,
                target_id=str(instance.pk),
                target_label=f"{model_name}: {instance}",
                proposed_payload=prepared_payload,
                before_snapshot=before,
                reason=f"Update master {model_name} '{instance}'.",
                ip_address=get_client_ip(request),
                user_agent=get_user_agent(request),
                allow_staged_uploads=True,
            )
        except Exception:
            delete_staged_files(staged_paths)
            raise

        return Response(
            {
                "pending_approval": True,
                "message": f"Update to {model_name} '{instance}' submitted to Super Admin Approval Queue.",
                "approval_request": ChangeApprovalRequestSerializer(approval_req).data,
            },
            status=status.HTTP_202_ACCEPTED,
        )

    @extend_schema(
        summary="Traceable soft-delete for an unfrozen master record (Maker-Checker for Managers)",
        request=SoftDeleteReasonSerializer,
        responses={200: SoftDeleteResultSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    @action(detail=True, methods=["post"], url_path="soft-delete", permission_classes=[IsElectionManagerOrAbove])
    def soft_delete_action(self, request: Request, pk=None) -> Response:
        instance = self.get_object()
        serializer = SoftDeleteReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data["reason"]

        assert_master_record_not_frozen(instance, action_label="soft-delete")
        model_name = self._model_name(instance)

        if request.user.role == AdminRole.ELECTION_MANAGER:
            approval_req = submit_approval_request(
                actor=request.user,
                request_type=ApprovalRequestType.MASTER_SOFT_DELETE,
                target_model=model_name,
                target_id=str(instance.pk),
                target_label=f"{model_name}: {instance}",
                proposed_payload={"is_deleted": True},
                before_snapshot={"label": str(instance)},
                reason=reason,
                ip_address=get_client_ip(request),
                user_agent=get_user_agent(request),
            )
            return Response(
                {
                    "pending_approval": True,
                    "message": f"Soft-delete for {model_name} '{instance}' submitted to Super Admin Approval Queue.",
                    "approval_request": ChangeApprovalRequestSerializer(approval_req).data,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        soft_delete_governed_record(
            instance=instance,
            actor=request.user,
            reason=reason,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(
            {"id": str(instance.pk), "model": model_name, "is_deleted": True, "deletion_reason": reason},
            status=status.HTTP_200_OK,
        )
