from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from accounts.models import AdministrativeUser
from audit.services import record_audit_event
from candidates.models import ElectionCandidate
from constituencies.models import ElectionConstituency
from core.enums import AssemblyType, ElectionStatus
from core.exceptions import ConflictError, PreconditionFailedError
from elections.models import Election
from results.models import CandidateTally, ConstituencyResult
from voters.models import ParticipationStage, Voter
from voting.models import AnonymousBallot, VotingParticipation

RESULTS_VISIBLE_STATUSES = {
    ElectionStatus.CLOSED,
    ElectionStatus.TALLYING,
    ElectionStatus.CERTIFIED,
}


def get_live_turnout_summary(*, election: Election) -> dict[str, Any]:
    """Return turnout & participation aggregates ONLY (zero candidate breakdown while OPEN)."""
    constituencies = list(
        ElectionConstituency.objects.filter(election=election, is_active=True)
        .select_related("constituency")
        .order_by("assembly_type", "constituency__code"),
    )
    participation_by_ec = dict(
        VotingParticipation.objects.filter(election=election)
        .values("election_constituency_id")
        .annotate(c=Count("id"))
        .values_list("election_constituency_id", "c"),
    )
    ballots_by_ec = dict(
        AnonymousBallot.objects.filter(election=election)
        .values("election_constituency_id")
        .annotate(c=Count("id"))
        .values_list("election_constituency_id", "c"),
    )

    total_registered = Voter.objects.filter(election=election).count()
    na_participations = VotingParticipation.objects.filter(
        election=election,
        assembly_type=AssemblyType.NATIONAL,
    ).count()
    pa_participations = VotingParticipation.objects.filter(
        election=election,
        assembly_type=AssemblyType.PROVINCIAL,
    ).count()

    def _stage_funnel(field_name: str, cast_count: int) -> dict[str, int]:
        counts = dict(
            Voter.objects.filter(election=election)
            .values(field_name)
            .annotate(c=Count("id"))
            .values_list(field_name, "c"),
        )
        draft = counts.get(ParticipationStage.DRAFT, 0)
        confirmed = counts.get(ParticipationStage.CONFIRMED, 0)
        cast = max(cast_count, counts.get(ParticipationStage.CAST, 0))
        not_started = max(0, total_registered - draft - confirmed - cast)
        return {
            "not_started": not_started,
            "draft": draft,
            "confirmed": confirmed,
            "cast": cast,
        }

    participation_funnel = {
        "na": _stage_funnel("na_participation_stage", na_participations),
        "pa": _stage_funnel("pa_participation_stage", pa_participations),
    }

    rows = []
    for ec in constituencies:
        p_count = participation_by_ec.get(ec.id, 0)
        b_count = ballots_by_ec.get(ec.id, 0)
        expected = ec.expected_eligible_voters or 0
        turnout_pct = round((p_count / expected) * 100, 2) if expected > 0 else 0.0
        rows.append(
            {
                "election_constituency_id": str(ec.id),
                "constituency_code": ec.constituency.code,
                "constituency_name": ec.constituency.name,
                "assembly_type": ec.assembly_type,
                "expected_eligible_voters": expected,
                "participation_count": p_count,
                "anonymous_ballot_count": b_count,
                "turnout_percent": turnout_pct,
            },
        )

    return {
        "generated_at": timezone.now(),
        "election_id": str(election.id),
        "election_code": election.code,
        "election_status": election.status,
        "results_embargoed": election.status not in RESULTS_VISIBLE_STATUSES,
        "materialized_voters_count": total_registered,
        "national_participation_count": na_participations,
        "provincial_participation_count": pa_participations,
        "participation_funnel": participation_funnel,
        "constituencies": rows,
    }


def compute_election_results(
    *,
    election: Election,
    actor: AdministrativeUser,
    ip_address: str | None = None,
    user_agent: str = "",
) -> dict[str, Any]:
    """Compute CandidateTally and ConstituencyResult reconciliation (blocked while OPEN)."""
    if election.status not in RESULTS_VISIBLE_STATUSES:
        raise ConflictError(
            detail=(
                f"Cannot compute candidate tallies while election '{election.code}' is '{election.status}'. "
                "Close the election first."
            ),
            code="RESULTS_EMBARGOED_WHILE_OPEN",
            accessible_message="Candidate vote tallies cannot be computed until voting is closed.",
        )

    with transaction.atomic():
        constituencies = list(
            ElectionConstituency.objects.filter(election=election, is_active=True)
            .select_related("constituency")
            .order_by("assembly_type", "constituency__code"),
        )
        if not constituencies:
            raise PreconditionFailedError(
                detail="Election has no active constituencies to tally.",
                code="NO_ACTIVE_CONSTITUENCIES",
            )

        ballot_counts_by_cand = dict(
            AnonymousBallot.objects.filter(election=election)
            .values("election_candidate_id")
            .annotate(c=Count("id"))
            .values_list("election_candidate_id", "c"),
        )
        participation_by_ec = dict(
            VotingParticipation.objects.filter(election=election)
            .values("election_constituency_id")
            .annotate(c=Count("id"))
            .values_list("election_constituency_id", "c"),
        )
        ballots_by_ec = dict(
            AnonymousBallot.objects.filter(election=election)
            .values("election_constituency_id")
            .annotate(c=Count("id"))
            .values_list("election_constituency_id", "c"),
        )

        for ec in constituencies:
            p_count = participation_by_ec.get(ec.id, 0)
            b_count = ballots_by_ec.get(ec.id, 0)
            discrepancy = p_count - b_count

            candidates = list(
                ElectionCandidate.objects.filter(election_constituency=ec, is_approved=True)
                .select_related("candidate", "party", "symbol")
                .order_by("ballot_position"),
            )

            top_votes = -1
            leaders: list[ElectionCandidate] = []
            for cand in candidates:
                votes = ballot_counts_by_cand.get(cand.id, 0)
                share = (
                    (Decimal(votes) * Decimal(100) / Decimal(b_count)).quantize(Decimal("0.01"))
                    if b_count > 0
                    else Decimal("0.00")
                )
                CandidateTally.objects.update_or_create(
                    election=election,
                    election_constituency=ec,
                    election_candidate=cand,
                    defaults={
                        "vote_count": votes,
                        "vote_share_percent": share,
                        "created_by": actor,
                        "updated_by": actor,
                    },
                )
                if votes > top_votes:
                    top_votes = votes
                    leaders = [cand]
                elif votes == top_votes:
                    leaders.append(cand)

            has_winner = top_votes > 0 and len(leaders) == 1
            is_tie = top_votes > 0 and len(leaders) > 1
            ConstituencyResult.objects.update_or_create(
                election=election,
                election_constituency=ec,
                defaults={
                    "total_participation_count": p_count,
                    "total_anonymous_ballots": b_count,
                    "discrepancy_count": discrepancy,
                    "is_reconciled": discrepancy == 0,
                    "winner_candidate": leaders[0] if has_winner else None,
                    "is_tie": is_tie,
                    "certified_at": timezone.now() if election.status == ElectionStatus.CERTIFIED else None,
                    "created_by": actor,
                    "updated_by": actor,
                },
            )

        record_audit_event(
            action="ELECTION_RESULTS_COMPUTED",
            resource_type="Election",
            resource_id=str(election.id),
            actor=actor,
            reason=f"Computed candidate tallies and reconciliation for election '{election.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
        )

    return get_election_results_payload(election=election)


def get_election_results_payload(*, election: Election) -> dict[str, Any]:
    """Return full candidate tallies & reconciliation payload (embargoed with 409 while OPEN!)."""
    if election.status not in RESULTS_VISIBLE_STATUSES:
        raise ConflictError(
            detail=(
                f"Election '{election.code}' is currently '{election.status}'. "
                "Candidate results are strictly embargoed until voting is closed."
            ),
            code="RESULTS_EMBARGOED_WHILE_OPEN",
            accessible_message="Candidate vote results are hidden while voting is still open.",
        )

    results = list(
        ConstituencyResult.objects.filter(election=election)
        .select_related(
            "election_constituency__constituency",
            "winner_candidate__candidate",
        )
        .order_by("election_constituency__assembly_type", "election_constituency__constituency__code"),
    )
    tallies_by_ec: dict[Any, list[CandidateTally]] = {}
    for tally in (
        CandidateTally.objects.filter(election=election)
        .select_related(
            "election_candidate__candidate",
            "election_candidate__party",
            "election_candidate__symbol",
        )
        .order_by("-vote_count", "election_candidate__ballot_position")
    ):
        tallies_by_ec.setdefault(tally.election_constituency_id, []).append(tally)

    constituency_items = []
    all_reconciled = True
    for res in results:
        if not res.is_reconciled:
            all_reconciled = False
        cand_rows = [
            {
                "election_candidate_id": str(t.election_candidate_id),
                "ballot_position": t.election_candidate.ballot_position,
                "candidate_name": t.election_candidate.candidate.full_name,
                "candidate_name_ur": t.election_candidate.candidate.full_name_ur,
                "party_name": t.election_candidate.party.name if t.election_candidate.party else "Independent",
                "symbol_name": t.election_candidate.symbol.name,
                "vote_count": t.vote_count,
                "vote_share_percent": float(t.vote_share_percent),
            }
            for t in tallies_by_ec.get(res.election_constituency_id, [])
        ]
        constituency_items.append(
            {
                "election_constituency_id": str(res.election_constituency_id),
                "constituency_code": res.election_constituency.constituency.code,
                "constituency_name": res.election_constituency.constituency.name,
                "assembly_type": res.election_constituency.assembly_type,
                "total_participation_count": res.total_participation_count,
                "total_anonymous_ballots": res.total_anonymous_ballots,
                "discrepancy_count": res.discrepancy_count,
                "is_reconciled": res.is_reconciled,
                "is_tie": res.is_tie,
                "winner_candidate_name": res.winner_candidate.candidate.full_name if res.winner_candidate else None,
                "candidate_tallies": cand_rows,
            },
        )

    return {
        "generated_at": timezone.now(),
        "election_id": str(election.id),
        "election_code": election.code,
        "election_status": election.status,
        "all_constituencies_reconciled": all_reconciled and len(constituency_items) > 0,
        "constituencies": constituency_items,
    }
