from typing import Any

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
)
from governance.services import (
    assert_master_record_not_frozen,
    soft_delete_governed_record,
    submit_approval_request,
)


class GovernedMasterMixin:
    """Enforces Approval-Triggered Seal & Maker-Checker on Tier-C master ViewSets."""

    governed_model_name: str = ""

    def _model_name(self, instance: Any) -> str:
        return self.governed_model_name or instance.__class__.__name__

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

        before = {}
        for field in validated_data:
            raw_val = getattr(instance, field, None)
            before[field] = str(raw_val.pk) if hasattr(raw_val, "pk") else raw_val

        model_name = self._model_name(instance)
        approval_req = submit_approval_request(
            actor=request.user,
            request_type=ApprovalRequestType.MASTER_UPDATE,
            target_model=model_name,
            target_id=str(instance.pk),
            target_label=f"{model_name}: {instance}",
            proposed_payload=validated_data,
            before_snapshot=before,
            reason=f"Update master {model_name} '{instance}'.",
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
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
        responses={200: dict, 202: PendingApprovalAcceptedSerializer},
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
