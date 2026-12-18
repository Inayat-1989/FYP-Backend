from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import BlockDeletePermission, IsViewerOrAbove
from core.mixins import NonDeletableViewSetMixin, get_client_ip, get_user_agent
from governance.permissions import IsElectoralOperator, IsSuperAdminOnlyElectoralChecker
from governance.selectors import get_approval_requests_queryset, get_governance_summary
from governance.serializers import (
    ApprovalDecisionSerializer,
    ChangeApprovalRequestSerializer,
    ChangeApprovalSubmitSerializer,
    GovernanceSummarySerializer,
)
from governance.services import (
    approve_change_request,
    reject_change_request,
    submit_approval_request,
    withdraw_change_request,
)


class GovernanceSummaryView(APIView):
    """Server-aggregated Maker-Checker approval queue counters for Admin Portal sidebar & dashboard."""

    permission_classes = [IsViewerOrAbove]

    @extend_schema(
        tags=["Governance & Maker-Checker Approvals"],
        summary="Get Maker-Checker approval queue KPIs",
        responses={200: GovernanceSummarySerializer},
    )
    def get(self, request: Request) -> Response:
        return Response(GovernanceSummarySerializer(get_governance_summary()).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(
        tags=["Governance & Maker-Checker Approvals"],
        summary="List Maker-Checker change approval requests",
    ),
    retrieve=extend_schema(
        tags=["Governance & Maker-Checker Approvals"],
        summary="Retrieve a Maker-Checker change approval request",
    ),
)
class ChangeApprovalRequestViewSet(NonDeletableViewSetMixin, viewsets.ReadOnlyModelViewSet):
    """Maker-Checker (4-Eyes) Approval Queue API (F2-86 / EVOT-84)."""

    serializer_class = ChangeApprovalRequestSerializer
    permission_classes = [IsViewerOrAbove, BlockDeletePermission]
    filterset_fields = ["status", "request_type", "target_model", "requested_by"]
    search_fields = ["target_model", "target_label", "reason", "requested_by__username"]
    ordering_fields = ["created_at", "reviewed_at", "status", "request_type"]
    http_method_names = ["get", "post", "delete", "head", "options"]
    protected_resource_name = "ChangeApprovalRequest"

    def get_queryset(self):
        return get_approval_requests_queryset()

    @extend_schema(
        tags=["Governance & Maker-Checker Approvals"],
        summary="Submit a new Maker-Checker change approval request",
        request=ChangeApprovalSubmitSerializer,
        responses={201: ChangeApprovalRequestSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        if not IsElectoralOperator().has_permission(request, self):
            self.permission_denied(request, message=IsElectoralOperator.message)
        serializer = ChangeApprovalSubmitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        req = submit_approval_request(
            actor=request.user,
            request_type=serializer.validated_data["request_type"],
            target_model=serializer.validated_data["target_model"],
            target_id=serializer.validated_data.get("target_id", ""),
            target_label=serializer.validated_data.get("target_label", ""),
            proposed_payload=serializer.validated_data.get("proposed_payload", {}),
            reason=serializer.validated_data["reason"],
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ChangeApprovalRequestSerializer(req).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Governance & Maker-Checker Approvals"],
        summary="Approve and execute a PENDING request (SUPER_ADMIN only; zero self-approval)",
        request=ApprovalDecisionSerializer,
        responses={200: ChangeApprovalRequestSerializer},
    )
    @action(
        detail=True,
        methods=["post"],
        url_path="approve",
        permission_classes=[IsSuperAdminOnlyElectoralChecker],
    )
    def approve(self, request: Request, pk=None) -> Response:
        req = self.get_object()
        serializer = ApprovalDecisionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        approved = approve_change_request(
            actor=request.user,
            request_obj=req,
            review_note=serializer.validated_data.get("review_note", ""),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ChangeApprovalRequestSerializer(approved).data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["Governance & Maker-Checker Approvals"],
        summary="Reject a PENDING request (SUPER_ADMIN only; mandatory review_note)",
        request=ApprovalDecisionSerializer,
        responses={200: ChangeApprovalRequestSerializer},
    )
    @action(
        detail=True,
        methods=["post"],
        url_path="reject",
        permission_classes=[IsSuperAdminOnlyElectoralChecker],
    )
    def reject(self, request: Request, pk=None) -> Response:
        req = self.get_object()
        serializer = ApprovalDecisionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        rejected = reject_change_request(
            actor=request.user,
            request_obj=req,
            review_note=serializer.validated_data.get("review_note", ""),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ChangeApprovalRequestSerializer(rejected).data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["Governance & Maker-Checker Approvals"],
        summary="Withdraw your own PENDING request before SUPER_ADMIN review",
        request=None,
        responses={200: ChangeApprovalRequestSerializer},
    )
    @action(
        detail=True,
        methods=["post"],
        url_path="withdraw",
        permission_classes=[IsElectoralOperator],
    )
    def withdraw(self, request: Request, pk=None) -> Response:
        req = self.get_object()
        withdrawn = withdraw_change_request(
            actor=request.user,
            request_obj=req,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ChangeApprovalRequestSerializer(withdrawn).data, status=status.HTTP_200_OK)
