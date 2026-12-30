from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.mixins import get_client_ip
from core.throttling import BallotAuthThrottle, BallotCastThrottle
from voting.authentication import VoterSessionAuthentication
from voting.serializers import (
    AnonymousBallotCastRequestSerializer,
    AnonymousBallotReceiptSerializer,
    BallotAuthorizationRequestSerializer,
    BallotAuthorizationResponseSerializer,
    VoterParticipationProgressRequestSerializer,
    VoterParticipationProgressResponseSerializer,
)
from voting.services import (
    authorize_and_blind_sign_ballot,
    cast_anonymous_ballot,
    get_voter_ballots_overview,
    update_voter_participation_stage,
)


class VoterBallotsOverviewView(APIView):
    """Return authenticated voter's NA & PA ballots, bilingual TTS options, and RSA public keys."""

    authentication_classes = [VoterSessionAuthentication]
    permission_classes = [permissions.AllowAny]

    @extend_schema(
        tags=["Anonymous Voting (ADR-012)"],
        summary="Get authenticated voter's NA & PA ballots and RSA blind-signing public keys",
        responses={200: dict},
    )
    def get(self, request: Request) -> Response:
        payload = get_voter_ballots_overview(session=request.auth)
        return Response(payload, status=status.HTTP_200_OK)


class VoterParticipationProgressView(APIView):
    """Update anonymous per-assembly participation stage (DRAFT / CONFIRMED) with zero candidate linkage."""

    authentication_classes = [VoterSessionAuthentication]
    permission_classes = [permissions.AllowAny]

    @extend_schema(
        tags=["Anonymous Voting (ADR-012)"],
        summary="Update anonymous voter ballot progress stage (DRAFT / CONFIRMED; zero candidate data)",
        request=VoterParticipationProgressRequestSerializer,
        responses={200: VoterParticipationProgressResponseSerializer},
    )
    def patch(self, request: Request) -> Response:
        serializer = VoterParticipationProgressRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = update_voter_participation_stage(
            session=request.auth,
            assembly_type=serializer.validated_data["assembly_type"],
            stage=serializer.validated_data["stage"],
        )
        return Response(VoterParticipationProgressResponseSerializer(payload).data, status=status.HTTP_200_OK)


class BallotAuthorizationView(APIView):
    """Atomically lock VotingParticipation for NA or PA and return RSA blind signature (US-012)."""

    authentication_classes = [VoterSessionAuthentication]
    permission_classes = [permissions.AllowAny]
    throttle_classes = [BallotAuthThrottle]

    @extend_schema(
        tags=["Anonymous Voting (ADR-012)"],
        summary="Authorize and blind-sign a one-time NA or PA ballot token",
        request=BallotAuthorizationRequestSerializer,
        responses={200: BallotAuthorizationResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = BallotAuthorizationRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = authorize_and_blind_sign_ballot(
            session=request.auth,
            assembly_type=serializer.validated_data["assembly_type"],
            blinded_token_hex=serializer.validated_data["blinded_token_hex"],
            ip_address=get_client_ip(request),
        )
        return Response(BallotAuthorizationResponseSerializer(payload).data, status=status.HTTP_200_OK)


class AnonymousBallotCastView(APIView):
    """UNAUTHENTICATED anonymous ballot casting endpoint (ADR-012 — zero voter/session linkage)."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [BallotCastThrottle]

    @extend_schema(
        tags=["Anonymous Voting (ADR-012)"],
        summary="Cast an unlinked anonymous ballot using an unblinded RSA-signed token",
        request=AnonymousBallotCastRequestSerializer,
        responses={201: AnonymousBallotReceiptSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = AnonymousBallotCastRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ballot = cast_anonymous_ballot(
            election_constituency=serializer.validated_data["election_constituency"],
            election_candidate=serializer.validated_data["election_candidate"],
            token_hex=serializer.validated_data["token_hex"],
            unblinded_signature_hex=serializer.validated_data["unblinded_signature_hex"],
        )
        return Response(AnonymousBallotReceiptSerializer(ballot).data, status=status.HTTP_201_CREATED)
