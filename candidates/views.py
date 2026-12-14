from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status, viewsets
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.permissions import BlockDeletePermission, ReadOnlyForViewerPermission
from candidates.selectors import (
    get_candidates_queryset,
    get_election_candidates_queryset,
    get_electoral_symbols_queryset,
    get_political_parties_queryset,
)
from candidates.serializers import (
    CandidateCreateSerializer,
    CandidateSerializer,
    CandidateUpdateSerializer,
    ElectionCandidateCreateSerializer,
    ElectionCandidateSerializer,
    ElectionCandidateUpdateSerializer,
    ElectoralSymbolCreateSerializer,
    ElectoralSymbolSerializer,
    ElectoralSymbolUpdateSerializer,
    PoliticalPartyCreateSerializer,
    PoliticalPartySerializer,
    PoliticalPartyUpdateSerializer,
)
from candidates.services import (
    create_candidate,
    create_election_candidate,
    create_electoral_symbol,
    create_political_party,
    update_election_candidate,
)
from core.mixins import NonDeletableViewSetMixin, get_client_ip, get_user_agent


@extend_schema_view(
    list=extend_schema(tags=["Candidates & Symbols"], summary="List political parties"),
    retrieve=extend_schema(tags=["Candidates & Symbols"], summary="Retrieve a political party"),
)
class PoliticalPartyViewSet(NonDeletableViewSetMixin, viewsets.ModelViewSet):
    serializer_class = PoliticalPartySerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["is_independent_group", "is_active"]
    search_fields = ["code", "name", "name_ur", "short_name"]
    ordering_fields = ["code", "name", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "PoliticalParty"

    def get_queryset(self):
        return get_political_parties_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return PoliticalPartyCreateSerializer
        if self.action == "partial_update":
            return PoliticalPartyUpdateSerializer
        return PoliticalPartySerializer

    @extend_schema(
        tags=["Candidates & Symbols"],
        summary="Create a political party",
        request=PoliticalPartyCreateSerializer,
        responses={201: PoliticalPartySerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = PoliticalPartyCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        party = create_political_party(
            actor=request.user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(PoliticalPartySerializer(party).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Candidates & Symbols"],
        summary="Update a political party",
        request=PoliticalPartyUpdateSerializer,
        responses={200: PoliticalPartySerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        party = self.get_object()
        serializer = PoliticalPartyUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        for field, value in serializer.validated_data.items():
            setattr(party, field, value)
        party.updated_by = request.user
        party.save()
        return Response(PoliticalPartySerializer(party).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(tags=["Candidates & Symbols"], summary="List electoral symbols with bilingual TTS metadata"),
    retrieve=extend_schema(tags=["Candidates & Symbols"], summary="Retrieve an electoral symbol"),
)
class ElectoralSymbolViewSet(NonDeletableViewSetMixin, viewsets.ModelViewSet):
    serializer_class = ElectoralSymbolSerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["party", "is_active"]
    search_fields = ["code", "name", "name_ur", "tts_label", "tts_label_ur"]
    ordering_fields = ["code", "name", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "ElectoralSymbol"

    def get_queryset(self):
        return get_electoral_symbols_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return ElectoralSymbolCreateSerializer
        if self.action == "partial_update":
            return ElectoralSymbolUpdateSerializer
        return ElectoralSymbolSerializer

    @extend_schema(
        tags=["Candidates & Symbols"],
        summary="Create an electoral symbol with bilingual TTS labels",
        request=ElectoralSymbolCreateSerializer,
        responses={201: ElectoralSymbolSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = ElectoralSymbolCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        symbol = create_electoral_symbol(
            actor=request.user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectoralSymbolSerializer(symbol).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Candidates & Symbols"],
        summary="Update an electoral symbol",
        request=ElectoralSymbolUpdateSerializer,
        responses={200: ElectoralSymbolSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        symbol = self.get_object()
        serializer = ElectoralSymbolUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        for field, value in serializer.validated_data.items():
            setattr(symbol, field, value)
        symbol.updated_by = request.user
        symbol.save()
        return Response(ElectoralSymbolSerializer(symbol).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(tags=["Candidates & Symbols"], summary="List master candidate profiles"),
    retrieve=extend_schema(tags=["Candidates & Symbols"], summary="Retrieve a candidate profile"),
)
class CandidateViewSet(NonDeletableViewSetMixin, viewsets.ModelViewSet):
    serializer_class = CandidateSerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["party", "is_active"]
    search_fields = ["full_name", "full_name_ur", "party__code", "party__name"]
    ordering_fields = ["full_name", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "Candidate"

    def get_queryset(self):
        return get_candidates_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return CandidateCreateSerializer
        if self.action == "partial_update":
            return CandidateUpdateSerializer
        return CandidateSerializer

    @extend_schema(
        tags=["Candidates & Symbols"],
        summary="Create a master candidate profile",
        request=CandidateCreateSerializer,
        responses={201: CandidateSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = CandidateCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        candidate = create_candidate(
            actor=request.user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(CandidateSerializer(candidate).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Candidates & Symbols"],
        summary="Update a candidate profile",
        request=CandidateUpdateSerializer,
        responses={200: CandidateSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        candidate = self.get_object()
        serializer = CandidateUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        for field, value in serializer.validated_data.items():
            setattr(candidate, field, value)
        candidate.updated_by = request.user
        candidate.save()
        return Response(CandidateSerializer(candidate).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(tags=["Candidates & Symbols"], summary="List election candidate nominations"),
    retrieve=extend_schema(tags=["Candidates & Symbols"], summary="Retrieve an election candidate nomination"),
)
class ElectionCandidateViewSet(NonDeletableViewSetMixin, viewsets.ModelViewSet):
    serializer_class = ElectionCandidateSerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["election", "election_constituency", "party", "symbol", "is_approved"]
    search_fields = [
        "election__code",
        "election_constituency__constituency__code",
        "candidate__full_name",
        "candidate__full_name_ur",
        "symbol__name",
        "tts_label",
    ]
    ordering_fields = ["ballot_position", "candidate__full_name", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "ElectionCandidate"

    def get_queryset(self):
        return get_election_candidates_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return ElectionCandidateCreateSerializer
        if self.action == "partial_update":
            return ElectionCandidateUpdateSerializer
        return ElectionCandidateSerializer

    @extend_schema(
        tags=["Candidates & Symbols"],
        summary="Nominate a candidate in a DRAFT election constituency (auto-generates bilingual TTS prompts)",
        request=ElectionCandidateCreateSerializer,
        responses={201: ElectionCandidateSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = ElectionCandidateCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        nomination = create_election_candidate(
            actor=request.user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionCandidateSerializer(nomination).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Candidates & Symbols"],
        summary="Update an election candidate nomination (blocked once election is frozen)",
        request=ElectionCandidateUpdateSerializer,
        responses={200: ElectionCandidateSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        nomination = self.get_object()
        serializer = ElectionCandidateUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updated = update_election_candidate(
            actor=request.user,
            nomination=nomination,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(ElectionCandidateSerializer(updated).data, status=status.HTTP_200_OK)
