from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status, viewsets
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.permissions import BlockDeletePermission, ReadOnlyForViewerPermission
from constituencies.selectors import (
    get_block_codes_queryset,
    get_constituencies_queryset,
    get_election_block_mappings_queryset,
    get_election_constituencies_queryset,
)
from constituencies.serializers import (
    BlockCodeCreateSerializer,
    BlockCodeSerializer,
    BlockCodeUpdateSerializer,
    ConstituencyCreateSerializer,
    ConstituencySerializer,
    ConstituencyUpdateSerializer,
    ElectionBlockMappingCreateSerializer,
    ElectionBlockMappingSerializer,
    ElectionBlockMappingUpdateSerializer,
    ElectionConstituencyCreateSerializer,
    ElectionConstituencySerializer,
    ElectionConstituencyUpdateSerializer,
)
from constituencies.services import (
    _validate_constituency_hierarchy,
    create_block_code,
    create_constituency,
    create_election_block_mapping,
    create_election_constituency,
    update_constituency,
    update_election_block_mapping,
    update_election_constituency,
)
from core.mixins import NonDeletableViewSetMixin, get_client_ip, get_user_agent
from governance.mixins import GovernedMasterMixin
from governance.serializers import PendingApprovalAcceptedSerializer


@extend_schema_view(
    list=extend_schema(tags=["Constituencies & Geography"], summary="List NA/PA constituencies"),
    retrieve=extend_schema(tags=["Constituencies & Geography"], summary="Retrieve a constituency"),
)
class ConstituencyViewSet(GovernedMasterMixin, NonDeletableViewSetMixin, viewsets.ModelViewSet):
    serializer_class = ConstituencySerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["assembly_type", "province", "district", "is_active", "parent_na_constituency"]
    search_fields = ["code", "name", "name_ur", "province", "district"]
    ordering_fields = ["code", "name", "assembly_type", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "Constituency"
    governed_model_name = "Constituency"

    def get_queryset(self):
        return get_constituencies_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return ConstituencyCreateSerializer
        if self.action == "partial_update":
            return ConstituencyUpdateSerializer
        return ConstituencySerializer

    @extend_schema(
        tags=["Constituencies & Geography"],
        summary="Create a National or Provincial constituency (Maker-Checker for Managers)",
        request=ConstituencyCreateSerializer,
        responses={201: ConstituencySerializer, 202: PendingApprovalAcceptedSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = ConstituencyCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        _validate_constituency_hierarchy(
            assembly_type=data["assembly_type"],
            parent_na=data.get("parent_na_constituency"),
        )
        queued = self._maybe_queue_master_create(
            request=request,
            validated_data=data,
            target_label=f"{data['code']} ({data['assembly_type']})",
        )
        if queued is not None:
            return queued
        constituency = create_constituency(
            actor=request.user,
            validated_data=data,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ConstituencySerializer(constituency).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Constituencies & Geography"],
        summary="Update a constituency (Maker-Checker for Managers)",
        request=ConstituencyUpdateSerializer,
        responses={200: ConstituencySerializer, 202: PendingApprovalAcceptedSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        constituency = self.get_object()
        serializer = ConstituencyUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        queued = self._maybe_queue_master_update(request=request, instance=constituency, validated_data=data)
        if queued is not None:
            return queued
        updated = update_constituency(
            actor=request.user,
            constituency=constituency,
            validated_data=data,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ConstituencySerializer(updated).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(tags=["Constituencies & Geography"], summary="List electoral block codes"),
    retrieve=extend_schema(tags=["Constituencies & Geography"], summary="Retrieve a block code"),
)
class BlockCodeViewSet(GovernedMasterMixin, NonDeletableViewSetMixin, viewsets.ModelViewSet):
    serializer_class = BlockCodeSerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["province", "city", "district", "is_active"]
    search_fields = ["code", "city", "province", "district", "area_name"]
    ordering_fields = ["code", "city", "province", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "BlockCode"
    governed_model_name = "BlockCode"

    def get_queryset(self):
        return get_block_codes_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return BlockCodeCreateSerializer
        if self.action == "partial_update":
            return BlockCodeUpdateSerializer
        return BlockCodeSerializer

    @extend_schema(
        tags=["Constituencies & Geography"],
        summary="Create an electoral block code (Maker-Checker for Managers)",
        request=BlockCodeCreateSerializer,
        responses={201: BlockCodeSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = BlockCodeCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        queued = self._maybe_queue_master_create(
            request=request,
            validated_data=data,
            target_label=f"{data['code']} ({data['city']})",
        )
        if queued is not None:
            return queued
        block = create_block_code(
            actor=request.user,
            validated_data=data,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(BlockCodeSerializer(block).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Constituencies & Geography"],
        summary="Update an electoral block code (Maker-Checker for Managers)",
        request=BlockCodeUpdateSerializer,
        responses={200: BlockCodeSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        block = self.get_object()
        serializer = BlockCodeUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        queued = self._maybe_queue_master_update(request=request, instance=block, validated_data=data)
        if queued is not None:
            return queued
        for field, value in data.items():
            setattr(block, field, value)
        block.updated_by = request.user
        block.save()
        return Response(BlockCodeSerializer(block).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(tags=["Constituencies & Geography"], summary="List election constituencies"),
    retrieve=extend_schema(tags=["Constituencies & Geography"], summary="Retrieve an election constituency"),
)
class ElectionConstituencyViewSet(NonDeletableViewSetMixin, viewsets.ModelViewSet):
    serializer_class = ElectionConstituencySerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["election", "constituency", "assembly_type", "is_active"]
    search_fields = ["election__code", "constituency__code", "constituency__name"]
    ordering_fields = ["constituency__code", "expected_eligible_voters", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "ElectionConstituency"

    def get_queryset(self):
        return get_election_constituencies_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return ElectionConstituencyCreateSerializer
        if self.action == "partial_update":
            return ElectionConstituencyUpdateSerializer
        return ElectionConstituencySerializer

    @extend_schema(
        tags=["Constituencies & Geography"],
        summary="Attach a constituency to a DRAFT election",
        request=ElectionConstituencyCreateSerializer,
        responses={201: ElectionConstituencySerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = ElectionConstituencyCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ec = create_election_constituency(
            actor=request.user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionConstituencySerializer(ec).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Constituencies & Geography"],
        summary="Update an election constituency (blocked once election is frozen)",
        request=ElectionConstituencyUpdateSerializer,
        responses={200: ElectionConstituencySerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        ec = self.get_object()
        serializer = ElectionConstituencyUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updated = update_election_constituency(
            actor=request.user,
            election_constituency=ec,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionConstituencySerializer(updated).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(tags=["Constituencies & Geography"], summary="List election NA/PA block mappings"),
    retrieve=extend_schema(tags=["Constituencies & Geography"], summary="Retrieve an election block mapping"),
)
class ElectionBlockMappingViewSet(NonDeletableViewSetMixin, viewsets.ModelViewSet):
    serializer_class = ElectionBlockMappingSerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = [
        "election",
        "block_code",
        "na_election_constituency",
        "pa_election_constituency",
    ]
    search_fields = [
        "election__code",
        "block_code__code",
        "na_election_constituency__constituency__code",
        "pa_election_constituency__constituency__code",
    ]
    ordering_fields = ["block_code__code", "na_voter_count", "pa_voter_count", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "ElectionBlockMapping"

    def get_queryset(self):
        return get_election_block_mappings_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return ElectionBlockMappingCreateSerializer
        if self.action == "partial_update":
            return ElectionBlockMappingUpdateSerializer
        return ElectionBlockMappingSerializer

    @extend_schema(
        tags=["Constituencies & Geography"],
        summary="Map a block code to NA and PA constituencies in a DRAFT election",
        request=ElectionBlockMappingCreateSerializer,
        responses={201: ElectionBlockMappingSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = ElectionBlockMappingCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        mapping = create_election_block_mapping(
            actor=request.user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionBlockMappingSerializer(mapping).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Constituencies & Geography"],
        summary="Update an election block mapping (blocked once election is frozen)",
        request=ElectionBlockMappingUpdateSerializer,
        responses={200: ElectionBlockMappingSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        mapping = self.get_object()
        serializer = ElectionBlockMappingUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updated = update_election_block_mapping(
            actor=request.user,
            mapping=mapping,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionBlockMappingSerializer(updated).data, status=status.HTTP_200_OK)
