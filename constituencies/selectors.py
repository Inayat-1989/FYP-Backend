from django.db.models import QuerySet

from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency


def get_constituencies_queryset() -> QuerySet[Constituency]:
    return Constituency.objects.select_related("parent_na_constituency", "created_by", "updated_by").order_by("code")


def get_block_codes_queryset() -> QuerySet[BlockCode]:
    return BlockCode.objects.select_related("created_by", "updated_by").order_by("code")


def get_election_constituencies_queryset() -> QuerySet[ElectionConstituency]:
    return ElectionConstituency.objects.select_related(
        "election",
        "constituency",
        "constituency__parent_na_constituency",
        "created_by",
        "updated_by",
    ).order_by("election__code", "constituency__code")


def get_election_block_mappings_queryset() -> QuerySet[ElectionBlockMapping]:
    return ElectionBlockMapping.objects.select_related(
        "election",
        "block_code",
        "na_election_constituency__constituency",
        "pa_election_constituency__constituency",
        "created_by",
        "updated_by",
    ).order_by("election__code", "block_code__code")
