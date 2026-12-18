from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsElectionManagerOrAbove, IsViewerOrAbove
from core.exceptions import ResourceNotFoundError
from core.mixins import get_client_ip, get_user_agent
from elections.models import Election
from elections.selectors import get_active_open_election
from results.services import (
    compute_election_results,
    evaluate_four_way_conservation,
    get_election_results_payload,
    get_live_turnout_summary,
)


class LiveTurnoutSummaryView(APIView):
    """Turnout & participation monitor (safe during OPEN — zero candidate vote exposure)."""

    permission_classes = [IsViewerOrAbove]

    @extend_schema(
        tags=["Results & Reconciliation"],
        summary="Get live turnout & participation counts (candidate tallies embargoed while OPEN)",
        responses={200: dict},
    )
    def get(self, request: Request) -> Response:
        election_id = request.query_params.get("election")
        if election_id:
            election = get_object_or_404(Election, id=election_id)
        else:
            election = get_active_open_election() or Election.objects.order_by("-created_at").first()
        if election is None:
            raise ResourceNotFoundError(detail="No election found for turnout summary.", code="ELECTION_NOT_FOUND")
        return Response(get_live_turnout_summary(election=election), status=status.HTTP_200_OK)


class ComputeElectionResultsView(APIView):
    """Compute CandidateTally + Participation-vs-AnonymousBallot reconciliation after election close."""

    permission_classes = [IsElectionManagerOrAbove]

    @extend_schema(
        tags=["Results & Reconciliation"],
        summary="Compute candidate tallies and participation-vs-ballot reconciliation (post-close only)",
        request=None,
        responses={200: dict},
    )
    def post(self, request: Request, election_id) -> Response:
        election = get_object_or_404(Election, id=election_id)
        payload = compute_election_results(
            election=election,
            actor=request.user,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(payload, status=status.HTTP_200_OK)


class ElectionResultsDetailView(APIView):
    """Return full candidate tallies & reconciliation payload (embargoed with 409 while OPEN)."""

    permission_classes = [IsViewerOrAbove]

    @extend_schema(
        tags=["Results & Reconciliation"],
        summary="Get full election candidate tallies & reconciliation (post-close only)",
        responses={200: dict},
    )
    def get(self, request: Request, election_id) -> Response:
        election = get_object_or_404(Election, id=election_id)
        return Response(get_election_results_payload(election=election), status=status.HTTP_200_OK)


class ElectionConservationAuditView(APIView):
    """4-Way Mathematical Conservation & SHA-256 Ballot Chain Audit (safe during OPEN; tallies embargoed)."""

    permission_classes = [IsViewerOrAbove]

    @extend_schema(
        tags=["Results & Reconciliation"],
        summary="Get 4-Way Vote Conservation & SHA-256 Ballot Hash-Chain Audit report",
        responses={200: dict},
    )
    def get(self, request: Request, election_id) -> Response:
        election = get_object_or_404(Election, id=election_id)
        return Response(evaluate_four_way_conservation(election=election), status=status.HTTP_200_OK)
