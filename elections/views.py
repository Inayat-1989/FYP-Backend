from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import (
    BlockDeletePermission,
    IsElectionManagerOrAbove,
    IsViewerOrAbove,
    ReadOnlyForViewerPermission,
    StrictlyImmutableResourcePermission,
)
from audit.services import record_audit_event
from core.enums import AdminRole, ElectionStatus
from core.exceptions import DomainError, ReconciliationMismatchError
from core.mixins import ImmutableRecordViewSetMixin, NonDeletableViewSetMixin, get_client_ip, get_user_agent
from elections.selectors import (
    evaluate_election_reconciliation,
    get_election_events_queryset,
    get_elections_queryset,
    get_elections_summary,
)
from elections.serializers import (
    ElectionCreateSerializer,
    ElectionEventSerializer,
    ElectionReconciliationSerializer,
    ElectionSerializer,
    ElectionsSummarySerializer,
    ElectionTransitionSerializer,
    ElectionUpdateSerializer,
)
from elections.services import (
    create_election,
    transition_election_status,
    update_election,
    validate_election_schedule,
)
from governance.mixins import GovernedMasterMixin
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


class ElectionsSummaryView(APIView):
    """Server-aggregated election KPIs and status breakdown for Admin Portal charts (ADR-023)."""

    permission_classes = [IsViewerOrAbove]

    @extend_schema(
        tags=["Elections"],
        summary="Get aggregated election dashboard KPIs",
        responses={200: ElectionsSummarySerializer},
    )
    def get(self, request: Request) -> Response:
        return Response(ElectionsSummarySerializer(get_elections_summary()).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(tags=["Elections"], summary="List elections (paginated, searchable)"),
    retrieve=extend_schema(tags=["Elections"], summary="Retrieve an election"),
)
class ElectionViewSet(GovernedMasterMixin, NonDeletableViewSetMixin, viewsets.ModelViewSet):
    """Election lifecycle management API (non-deletable, frozen after DRAFT, strict reconciliation)."""

    serializer_class = ElectionSerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["status", "timezone_name"]
    search_fields = ["code", "title", "title_ur", "description"]
    ordering_fields = ["code", "title", "status", "scheduled_start_at", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "Election"
    governed_model_name = "Election"

    def get_queryset(self):
        return get_elections_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return ElectionCreateSerializer
        if self.action == "partial_update":
            return ElectionUpdateSerializer
        if self.action == "transition":
            return ElectionTransitionSerializer
        return ElectionSerializer

    @extend_schema(
        tags=["Elections"],
        summary="Create a new DRAFT election (Maker-Checker: Managers queue for SUPER_ADMIN approval)",
        request=ElectionCreateSerializer,
        responses={201: ElectionSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = ElectionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        validate_election_schedule(
            scheduled_start_at=data["scheduled_start_at"],
            scheduled_end_at=data["scheduled_end_at"],
            timezone_name=data.get("timezone_name", "Asia/Karachi"),
            enforce_lead_time=True,
        )
        queued = self._maybe_queue_master_create(
            request=request,
            validated_data=data,
            target_label=f"{data['code']} - {data['title']}",
        )
        if queued is not None:
            return queued
        election = create_election(
            actor=request.user,
            validated_data=data,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionSerializer(election).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Elections"],
        summary="Update a DRAFT election (Maker-Checker for Managers; blocked once frozen)",
        request=ElectionUpdateSerializer,
        responses={200: ElectionSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        election = self.get_object()
        serializer = ElectionUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        assert_master_record_not_frozen(election, action_label="update")
        validate_election_schedule(
            scheduled_start_at=data.get("scheduled_start_at", election.scheduled_start_at),
            scheduled_end_at=data.get("scheduled_end_at", election.scheduled_end_at),
            timezone_name=data.get("timezone_name", election.timezone_name),
            enforce_lead_time=True,
        )
        queued = self._maybe_queue_master_update(request=request, instance=election, validated_data=data)
        if queued is not None:
            return queued
        updated = update_election(
            actor=request.user,
            election=election,
            validated_data=data,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionSerializer(updated).data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["Elections"],
        summary="Evaluate strict NA vs sum(PA) reconciliation for an election",
        responses={200: ElectionReconciliationSerializer},
    )
    @action(detail=True, methods=["get"], url_path="reconciliation")
    def reconciliation(self, request: Request, pk=None) -> Response:
        election = self.get_object()
        report = evaluate_election_reconciliation(election)
        return Response(ElectionReconciliationSerializer(report).data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["Elections"],
        summary="Transition election status (Maker-Checker: Managers queue for SUPER_ADMIN approval)",
        request=ElectionTransitionSerializer,
        responses={200: ElectionSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    @action(
        detail=True,
        methods=["post"],
        url_path="transition",
        permission_classes=[IsElectionManagerOrAbove],
    )
    def transition(self, request: Request, pk=None) -> Response:
        election = self.get_object()
        serializer = ElectionTransitionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        target_status = serializer.validated_data["target_status"]
        reason = serializer.validated_data["reason"]

        if request.user.role == AdminRole.CREATOR_SUPERUSER:
            raise DomainError(
                detail=(
                    "CREATOR_SUPERUSER accounts manage system/admin accounts and cannot "
                    "execute election transitions."
                ),
                code="SUPER_ADMIN_APPROVAL_REQUIRED",
                status_code=403,
            )

        if request.user.role == AdminRole.ELECTION_MANAGER:
            if target_status == ElectionStatus.SCHEDULED:
                report = evaluate_election_reconciliation(election)
                if not report["is_reconciled"]:
                    summary = "; ".join(item["message"] for item in report["discrepancies"][:5])
                    record_audit_event(
                        action="ELECTION_SCHEDULE_BLOCKED_RECONCILIATION",
                        resource_type="Election",
                        resource_id=str(election.id),
                        actor=request.user,
                        reason=f"Strict NA/PA reconciliation blocked scheduling '{election.code}'.",
                        ip_address=get_client_ip(request),
                        user_agent=get_user_agent(request),
                        metadata={
                            "discrepancy_count": len(report["discrepancies"]),
                            "discrepancies": report["discrepancies"],
                        },
                    )
                    raise ReconciliationMismatchError(
                        detail=(
                            "Strict NA vs PA voter reconciliation failed. Fix underlying constituency "
                            f"and block-mapping data before scheduling: {summary}"
                        ),
                        details={
                            "election_code": election.code,
                            "discrepancy_count": len(report["discrepancies"]),
                            "discrepancies": report["discrepancies"],
                        },
                    )
            approval_req = submit_approval_request(
                actor=request.user,
                request_type=ApprovalRequestType.ELECTION_TRANSITION,
                target_model="Election",
                target_id=str(election.id),
                target_label=f"{election.code}: {election.status} -> {target_status}",
                proposed_payload={"target_status": target_status},
                before_snapshot={"status": election.status, "code": election.code},
                reason=reason or f"Request election transition {election.status} -> {target_status}.",
                ip_address=get_client_ip(request),
                user_agent=get_user_agent(request),
            )
            return Response(
                {
                    "pending_approval": True,
                    "message": (
                        f"Election transition '{election.code} -> {target_status}' submitted to "
                        "Super Admin Approval Queue."
                    ),
                    "approval_request": ChangeApprovalRequestSerializer(approval_req).data,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        updated = transition_election_status(
            actor=request.user,
            election=election,
            target_status=target_status,
            reason=reason,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionSerializer(updated).data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["Elections"],
        summary="Traceable soft-delete for a DRAFT election (Maker-Checker for Managers; blocked once frozen)",
        request=SoftDeleteReasonSerializer,
        responses={200: ElectionSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    @action(
        detail=True,
        methods=["post"],
        url_path="soft-delete",
        permission_classes=[IsElectionManagerOrAbove],
    )
    def soft_delete_action(self, request: Request, pk=None) -> Response:
        election = self.get_object()
        serializer = SoftDeleteReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data["reason"]

        assert_master_record_not_frozen(election, action_label="soft-delete")

        if request.user.role == AdminRole.ELECTION_MANAGER:
            approval_req = submit_approval_request(
                actor=request.user,
                request_type=ApprovalRequestType.MASTER_SOFT_DELETE,
                target_model="Election",
                target_id=str(election.id),
                target_label=f"Election: {election}",
                proposed_payload={"is_deleted": True},
                before_snapshot={"code": election.code, "title": election.title, "status": election.status},
                reason=reason,
                ip_address=get_client_ip(request),
                user_agent=get_user_agent(request),
            )
            return Response(
                {
                    "pending_approval": True,
                    "message": f"Soft-delete for Election '{election.code}' submitted to Super Admin Approval Queue.",
                    "approval_request": ChangeApprovalRequestSerializer(approval_req).data,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        soft_delete_governed_record(
            instance=election,
            actor=request.user,
            reason=reason,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionSerializer(election).data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["Elections"],
        operation_id="elections_detail_events_list",
        summary="List immutable lifecycle events for an election",
        responses={200: ElectionEventSerializer(many=True)},
    )
    @action(detail=True, methods=["get"], url_path="events")
    def events(self, request: Request, pk=None) -> Response:
        election = self.get_object()
        queryset = get_election_events_queryset(election)
        page = self.paginate_queryset(queryset)
        if page is not None:
            return self.get_paginated_response(ElectionEventSerializer(page, many=True).data)
        return Response(ElectionEventSerializer(queryset, many=True).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(tags=["Elections"], summary="List all immutable election lifecycle events"),
    retrieve=extend_schema(tags=["Elections"], summary="Retrieve an immutable election lifecycle event"),
)
class ElectionEventViewSet(ImmutableRecordViewSetMixin, viewsets.ReadOnlyModelViewSet):
    """Strictly immutable, read-only inspection endpoint for ElectionEvent history."""

    serializer_class = ElectionEventSerializer
    permission_classes = [IsViewerOrAbove, StrictlyImmutableResourcePermission]
    filterset_fields = ["election", "from_status", "to_status"]
    search_fields = ["election__code", "reason", "actor__username"]
    ordering_fields = ["occurred_at", "to_status"]
    http_method_names = ["get", "put", "patch", "delete", "head", "options"]
    protected_resource_name = "ElectionEvent"

    def get_queryset(self):
        return get_election_events_queryset()
