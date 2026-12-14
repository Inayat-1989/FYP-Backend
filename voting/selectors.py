from candidates.models import ElectionCandidate
from constituencies.models import ElectionConstituency
from core.enums import AssemblyType
from voters.models import Voter
from voting.models import VotingParticipation


def get_voter_assembly_ballot_candidates(election_constituency: ElectionConstituency):
    return (
        ElectionCandidate.objects.filter(
            election_constituency=election_constituency,
            is_approved=True,
        )
        .select_related("candidate", "party", "symbol")
        .order_by("ballot_position")
    )


def get_voter_participation_flags(voter: Voter) -> dict[str, bool]:
    voted_types = set(
        VotingParticipation.objects.filter(
            election=voter.election,
            voter=voter,
        ).values_list("assembly_type", flat=True),
    )
    return {
        "already_voted_na": AssemblyType.NATIONAL in voted_types,
        "already_voted_pa": AssemblyType.PROVINCIAL in voted_types,
    }
