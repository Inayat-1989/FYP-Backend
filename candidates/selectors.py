from django.db.models import QuerySet

from candidates.models import Candidate, ElectionCandidate, ElectoralSymbol, PoliticalParty


def get_political_parties_queryset() -> QuerySet[PoliticalParty]:
    return PoliticalParty.objects.select_related("created_by", "updated_by").order_by("code")


def get_electoral_symbols_queryset() -> QuerySet[ElectoralSymbol]:
    return ElectoralSymbol.objects.select_related("party", "created_by", "updated_by").order_by("code")


def get_candidates_queryset() -> QuerySet[Candidate]:
    return Candidate.objects.select_related("party", "created_by", "updated_by").order_by("full_name")


def get_election_candidates_queryset() -> QuerySet[ElectionCandidate]:
    return ElectionCandidate.objects.select_related(
        "election",
        "election_constituency",
        "election_constituency__constituency",
        "candidate",
        "party",
        "symbol",
        "created_by",
        "updated_by",
    ).order_by("election_constituency__constituency__code", "ballot_position")
