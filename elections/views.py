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
from elections.services import create_election, transition_election_status, update_election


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
class ElectionViewSet(NonDeletableViewSetMixin, viewsets.ModelViewSet):
    """Election lifecycle management API (non-deletable, frozen after DRAFT, strict reconciliation)."""

    serializer_class = ElectionSerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["status", "timezone_name"]
    search_fields = ["code", "title", "title_ur", "description"]
    ordering_fields = ["code", "title", "status", "scheduled_start_at", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "Election"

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
        summary="Create a new DRAFT election",
        request=ElectionCreateSerializer,
        responses={201: ElectionSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = ElectionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        election = create_election(
            actor=request.user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionSerializer(election).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Elections"],
        summary="Update a DRAFT election (blocked once frozen)",
        request=ElectionUpdateSerializer,
        responses={200: ElectionSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        election = self.get_object()
        serializer = ElectionUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updated = update_election(
            actor=request.user,
            election=election,
            validated_data=dict(serializer.validated_data),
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
        summary="Transition election lifecycle status (enforces strict reconciliation & single-OPEN lock)",
        request=ElectionTransitionSerializer,
        responses={200: ElectionSerializer},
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
        updated = transition_election_status(
            actor=request.user,
            election=election,
            target_status=serializer.validated_data["target_status"],
            reason=serializer.validated_data["reason"],
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionSerializer(updated).data, status=status.HTTP_200_OK)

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
