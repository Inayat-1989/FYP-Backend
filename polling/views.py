from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status, viewsets
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.permissions import BlockDeletePermission, ReadOnlyForViewerPermission
from core.mixins import NonDeletableViewSetMixin, get_client_ip, get_user_agent
from elections.services import assert_election_mutable
from governance.mixins import GovernedMasterMixin
from governance.serializers import PendingApprovalAcceptedSerializer
from polling.selectors import (
    get_election_polling_stations_queryset,
    get_polling_station_constituencies_queryset,
    get_polling_stations_queryset,
    get_serial_ranges_queryset,
)
from polling.serializers import (
    ElectionPollingStationCreateSerializer,
    ElectionPollingStationSerializer,
    ElectionPollingStationUpdateSerializer,
    PollingStationConstituencyCreateSerializer,
    PollingStationConstituencySerializer,
    PollingStationCreateSerializer,
    PollingStationSerializer,
    PollingStationSerialRangeCreateSerializer,
    PollingStationSerialRangeSerializer,
    PollingStationSerialRangeUpdateSerializer,
    PollingStationUpdateSerializer,
)
from polling.services import (
    create_election_polling_station,
    create_polling_station,
    create_polling_station_constituency,
    create_serial_range,
    update_serial_range,
)


@extend_schema_view(
    list=extend_schema(tags=["Polling Stations & Serial Ranges"], summary="List master polling stations"),
    retrieve=extend_schema(tags=["Polling Stations & Serial Ranges"], summary="Retrieve a polling station"),
)
class PollingStationViewSet(GovernedMasterMixin, NonDeletableViewSetMixin, viewsets.ModelViewSet):
    serializer_class = PollingStationSerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["province", "city", "is_accessible_venue", "is_active"]
    search_fields = ["code", "name", "name_ur", "city", "province", "address"]
    ordering_fields = ["code", "name", "city", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "PollingStation"
    governed_model_name = "PollingStation"

    def get_queryset(self):
        return get_polling_stations_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return PollingStationCreateSerializer
        if self.action == "partial_update":
            return PollingStationUpdateSerializer
        return PollingStationSerializer

    @extend_schema(
        tags=["Polling Stations & Serial Ranges"],
        summary="Create a polling station (Maker-Checker for Managers)",
        request=PollingStationCreateSerializer,
        responses={201: PollingStationSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = PollingStationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        queued = self._maybe_queue_master_create(
            request=request,
            validated_data=data,
            target_label=f"{data['code']} - {data['name']}",
        )
        if queued is not None:
            return queued
        station = create_polling_station(
            actor=request.user,
            validated_data=data,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(PollingStationSerializer(station).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Polling Stations & Serial Ranges"],
        summary="Update a polling station (Maker-Checker for Managers)",
        request=PollingStationUpdateSerializer,
        responses={200: PollingStationSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        station = self.get_object()
        serializer = PollingStationUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        queued = self._maybe_queue_master_update(request=request, instance=station, validated_data=data)
        if queued is not None:
            return queued
        for field, value in data.items():
            setattr(station, field, value)
        station.updated_by = request.user
        station.save()
        return Response(PollingStationSerializer(station).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(tags=["Polling Stations & Serial Ranges"], summary="List election polling stations"),
    retrieve=extend_schema(tags=["Polling Stations & Serial Ranges"], summary="Retrieve an election polling station"),
)
class ElectionPollingStationViewSet(NonDeletableViewSetMixin, viewsets.ModelViewSet):
    serializer_class = ElectionPollingStationSerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["election", "polling_station", "is_active"]
    search_fields = ["election__code", "polling_station__code", "polling_station__name"]
    ordering_fields = ["polling_station__code", "booth_count", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "ElectionPollingStation"

    def get_queryset(self):
        return get_election_polling_stations_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return ElectionPollingStationCreateSerializer
        if self.action == "partial_update":
            return ElectionPollingStationUpdateSerializer
        return ElectionPollingStationSerializer

    @extend_schema(
        tags=["Polling Stations & Serial Ranges"],
        summary="Assign a polling station to a DRAFT election",
        request=ElectionPollingStationCreateSerializer,
        responses={201: ElectionPollingStationSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = ElectionPollingStationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        eps = create_election_polling_station(
            actor=request.user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionPollingStationSerializer(eps).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Polling Stations & Serial Ranges"],
        summary="Update an election polling station (blocked once frozen)",
        request=ElectionPollingStationUpdateSerializer,
        responses={200: ElectionPollingStationSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        eps = self.get_object()
        assert_election_mutable(eps.election)
        serializer = ElectionPollingStationUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        for field, value in serializer.validated_data.items():
            setattr(eps, field, value)
        eps.updated_by = request.user
        eps.save()
        return Response(ElectionPollingStationSerializer(eps).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(tags=["Polling Stations & Serial Ranges"], summary="List polling station constituency links"),
    retrieve=extend_schema(
        tags=["Polling Stations & Serial Ranges"],
        summary="Retrieve a polling station constituency link",
    ),
)
class PollingStationConstituencyViewSet(NonDeletableViewSetMixin, viewsets.ModelViewSet):
    serializer_class = PollingStationConstituencySerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["election_polling_station", "election_constituency"]
    search_fields = [
        "election_polling_station__polling_station__code",
        "election_constituency__constituency__code",
    ]
    ordering_fields = ["created_at"]
    http_method_names = ["get", "post", "delete", "head", "options"]
    protected_resource_name = "PollingStationConstituency"

    def get_queryset(self):
        return get_polling_station_constituencies_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return PollingStationConstituencyCreateSerializer
        return PollingStationConstituencySerializer

    @extend_schema(
        tags=["Polling Stations & Serial Ranges"],
        summary="Link an election polling station to an election constituency",
        request=PollingStationConstituencyCreateSerializer,
        responses={201: PollingStationConstituencySerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = PollingStationConstituencyCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        psc = create_polling_station_constituency(
            actor=request.user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(PollingStationConstituencySerializer(psc).data, status=status.HTTP_201_CREATED)


@extend_schema_view(
    list=extend_schema(tags=["Polling Stations & Serial Ranges"], summary="List non-overlapping serial ranges"),
    retrieve=extend_schema(tags=["Polling Stations & Serial Ranges"], summary="Retrieve a serial range"),
)
class PollingStationSerialRangeViewSet(NonDeletableViewSetMixin, viewsets.ModelViewSet):
    serializer_class = PollingStationSerialRangeSerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["election", "polling_station_constituency", "block_code"]
    search_fields = [
        "election__code",
        "block_code__code",
        "polling_station_constituency__election_polling_station__polling_station__code",
        "polling_station_constituency__election_constituency__constituency__code",
    ]
    ordering_fields = ["block_code__code", "serial_start", "serial_end", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "PollingStationSerialRange"

    def get_queryset(self):
        return get_serial_ranges_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return PollingStationSerialRangeCreateSerializer
        if self.action == "partial_update":
            return PollingStationSerialRangeUpdateSerializer
        return PollingStationSerialRangeSerializer

    @extend_schema(
        tags=["Polling Stations & Serial Ranges"],
        summary="Create a non-overlapping polling station serial range (ADR-015)",
        request=PollingStationSerialRangeCreateSerializer,
        responses={201: PollingStationSerialRangeSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = PollingStationSerialRangeCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serial_range = create_serial_range(
            actor=request.user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(PollingStationSerialRangeSerializer(serial_range).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Polling Stations & Serial Ranges"],
        summary="Update a serial range (enforces non-overlap & election freeze)",
        request=PollingStationSerialRangeUpdateSerializer,
        responses={200: PollingStationSerialRangeSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        serial_range = self.get_object()
        serializer = PollingStationSerialRangeUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updated = update_serial_range(
            actor=request.user,
            serial_range=serial_range,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(PollingStationSerialRangeSerializer(updated).data, status=status.HTTP_200_OK)
