from typing import Any

from django.db.models import Count, QuerySet
from django.utils import timezone

from constituencies.models import ElectionBlockMapping, ElectionConstituency
from core.enums import AssemblyType, ElectionStatus
from elections.models import Election, ElectionEvent


def get_elections_queryset() -> QuerySet[Election]:
    """Optimized queryset for paginated election listings."""
    return (
        Election.objects.select_related("created_by", "updated_by")
        .annotate(
            constituency_count=Count("election_constituencies", distinct=True),
            block_mapping_count=Count("block_mappings", distinct=True),
            candidate_count=Count("election_candidates", distinct=True),
            polling_station_count=Count("election_polling_stations", distinct=True),
        )
        .order_by("-scheduled_start_at", "-created_at")
    )


def get_election_events_queryset(election: Election | None = None) -> QuerySet[ElectionEvent]:
    """Optimized queryset for immutable election lifecycle timelines."""
    queryset = ElectionEvent.objects.select_related("election", "actor").order_by("-occurred_at")
    if election is not None:
        queryset = queryset.filter(election=election)
    return queryset


def get_active_open_election() -> Election | None:
    """Return the single currently OPEN election, if any."""
    return Election.objects.filter(status=ElectionStatus.OPEN).first()


def get_elections_summary() -> dict[str, Any]:
    """Server-aggregated election KPIs and status breakdown for Admin Portal analytics (ADR-023)."""
    now = timezone.now()
    status_counts_raw = {
        row["status"]: row["total"]
        for row in Election.objects.values("status").annotate(total=Count("id"))
    }
    by_status = [
        {"status": value, "label": label, "count": status_counts_raw.get(value, 0)}
        for value, label in ElectionStatus.choices
    ]
    open_election = get_active_open_election()

    return {
        "generated_at": now,
        "total_elections": sum(status_counts_raw.values()),
        "open_election_id": str(open_election.id) if open_election else None,
        "open_election_code": open_election.code if open_election else None,
        "elections_by_status": by_status,
    }


def _collect_pa_children_by_na(
    na_ecs: list[ElectionConstituency],
    pa_ecs: list[ElectionConstituency],
    discrepancies: list[dict[str, Any]],
) -> dict[Any, list[ElectionConstituency]]:
    na_by_constituency_id = {ec.constituency_id: ec for ec in na_ecs}
    pa_children_by_na_id: dict[Any, list[ElectionConstituency]] = {ec.id: [] for ec in na_ecs}

    for pa_ec in pa_ecs:
        parent_na_id = pa_ec.constituency.parent_na_constituency_id
        if parent_na_id is None or parent_na_id not in na_by_constituency_id:
            discrepancies.append(
                {
                    "code": "ORPHAN_PA_CONSTITUENCY",
                    "constituency_code": pa_ec.constituency.code,
                    "message": (
                        f"PA constituency {pa_ec.constituency.code} does not link to an active "
                        "parent NA constituency in this election."
                    ),
                },
            )
        else:
            parent_na_ec = na_by_constituency_id[parent_na_id]
            pa_children_by_na_id[parent_na_ec.id].append(pa_ec)
    return pa_children_by_na_id


def _collect_block_mapping_stats(
    election: Election,
    na_ecs: list[ElectionConstituency],
    pa_ecs: list[ElectionConstituency],
    mappings: list[ElectionBlockMapping],
    discrepancies: list[dict[str, Any]],
) -> tuple[dict[Any, int], dict[Any, int], dict[Any, int], dict[Any, int]]:
    block_na_sums: dict[Any, int] = {ec.id: 0 for ec in na_ecs}
    block_pa_sums: dict[Any, int] = {ec.id: 0 for ec in pa_ecs}
    block_na_counts: dict[Any, int] = {ec.id: 0 for ec in na_ecs}
    block_pa_counts: dict[Any, int] = {ec.id: 0 for ec in pa_ecs}

    for mapping in mappings:
        na_ec = mapping.na_election_constituency
        pa_ec = mapping.pa_election_constituency
        valid_pair = (
            na_ec.election_id == election.id
            and pa_ec.election_id == election.id
            and na_ec.assembly_type == AssemblyType.NATIONAL
            and pa_ec.assembly_type == AssemblyType.PROVINCIAL
            and pa_ec.constituency.parent_na_constituency_id == na_ec.constituency_id
        )
        if not valid_pair:
            discrepancies.append(
                {
                    "code": "BLOCK_MAPPING_INVALID_PAIR",
                    "block_code": mapping.block_code.code,
                    "message": (
                        f"Block {mapping.block_code.code} maps to an invalid or mismatched NA/PA pair "
                        f"({na_ec.constituency.code} / {pa_ec.constituency.code})."
                    ),
                },
            )
        if mapping.na_voter_count != mapping.pa_voter_count:
            discrepancies.append(
                {
                    "code": "BLOCK_NA_PA_COUNT_MISMATCH",
                    "block_code": mapping.block_code.code,
                    "na_voter_count": mapping.na_voter_count,
                    "pa_voter_count": mapping.pa_voter_count,
                    "message": (
                        f"Block {mapping.block_code.code} has NA count {mapping.na_voter_count} "
                        f"!= PA count {mapping.pa_voter_count}."
                    ),
                },
            )
        if na_ec.id in block_na_sums:
            block_na_sums[na_ec.id] += mapping.na_voter_count
            block_na_counts[na_ec.id] += 1
        if pa_ec.id in block_pa_sums:
            block_pa_sums[pa_ec.id] += mapping.pa_voter_count
            block_pa_counts[pa_ec.id] += 1

    return block_na_sums, block_pa_sums, block_na_counts, block_pa_counts


def _evaluate_na_breakdown(
    *,
    na_ec: ElectionConstituency,
    children: list[ElectionConstituency],
    block_na_sums: dict[Any, int],
    block_pa_sums: dict[Any, int],
    block_na_counts: dict[Any, int],
    block_pa_counts: dict[Any, int],
    discrepancies: list[dict[str, Any]],
) -> dict[str, Any]:
    pa_expected_sum = sum(child.expected_eligible_voters for child in children)
    na_block_sum = block_na_sums.get(na_ec.id, 0)
    delta = na_ec.expected_eligible_voters - pa_expected_sum

    if not children:
        discrepancies.append(
            {
                "code": "NA_WITHOUT_CHILD_PA",
                "na_code": na_ec.constituency.code,
                "message": (
                    f"NA constituency {na_ec.constituency.code} has no active child PA constituencies "
                    "registered in this election."
                ),
            },
        )
    if na_ec.expected_eligible_voters != pa_expected_sum:
        discrepancies.append(
            {
                "code": "NA_PA_ELIGIBLE_COUNT_MISMATCH",
                "na_code": na_ec.constituency.code,
                "na_expected": na_ec.expected_eligible_voters,
                "pa_sum": pa_expected_sum,
                "delta": delta,
                "message": (
                    f"NA constituency {na_ec.constituency.code} expects {na_ec.expected_eligible_voters} "
                    f"eligible voters, but child PA constituencies sum to {pa_expected_sum}."
                ),
            },
        )
    if block_na_counts.get(na_ec.id, 0) == 0:
        discrepancies.append(
            {
                "code": "CONSTITUENCY_MISSING_BLOCK_MAPPINGS",
                "constituency_code": na_ec.constituency.code,
                "assembly_type": AssemblyType.NATIONAL,
                "message": f"NA constituency {na_ec.constituency.code} has no mapped block codes.",
            },
        )
    elif na_block_sum != na_ec.expected_eligible_voters:
        discrepancies.append(
            {
                "code": "BLOCK_SUM_MISMATCH_NA",
                "na_code": na_ec.constituency.code,
                "na_expected": na_ec.expected_eligible_voters,
                "block_sum": na_block_sum,
                "message": (
                    f"NA constituency {na_ec.constituency.code} expects {na_ec.expected_eligible_voters} "
                    f"voters, but mapped blocks sum to {na_block_sum}."
                ),
            },
        )

    pa_items = []
    for pa_ec in children:
        pa_block_sum = block_pa_sums.get(pa_ec.id, 0)
        if block_pa_counts.get(pa_ec.id, 0) == 0:
            discrepancies.append(
                {
                    "code": "CONSTITUENCY_MISSING_BLOCK_MAPPINGS",
                    "constituency_code": pa_ec.constituency.code,
                    "assembly_type": AssemblyType.PROVINCIAL,
                    "message": f"PA constituency {pa_ec.constituency.code} has no mapped block codes.",
                },
            )
        elif pa_block_sum != pa_ec.expected_eligible_voters:
            discrepancies.append(
                {
                    "code": "BLOCK_SUM_MISMATCH_PA",
                    "pa_code": pa_ec.constituency.code,
                    "pa_expected": pa_ec.expected_eligible_voters,
                    "block_sum": pa_block_sum,
                    "message": (
                        f"PA constituency {pa_ec.constituency.code} expects {pa_ec.expected_eligible_voters} "
                        f"voters, but mapped blocks sum to {pa_block_sum}."
                    ),
                },
            )
        pa_items.append(
            {
                "election_constituency_id": str(pa_ec.id),
                "code": pa_ec.constituency.code,
                "name": pa_ec.constituency.name,
                "expected_eligible_voters": pa_ec.expected_eligible_voters,
                "block_voter_sum": pa_block_sum,
                "block_count": block_pa_counts.get(pa_ec.id, 0),
            },
        )

    return {
        "election_constituency_id": str(na_ec.id),
        "code": na_ec.constituency.code,
        "name": na_ec.constituency.name,
        "expected_eligible_voters": na_ec.expected_eligible_voters,
        "child_pa_expected_sum": pa_expected_sum,
        "block_voter_sum": na_block_sum,
        "block_count": block_na_counts.get(na_ec.id, 0),
        "delta": delta,
        "is_matched": (
            delta == 0
            and len(children) > 0
            and block_na_counts.get(na_ec.id, 0) > 0
            and na_block_sum == na_ec.expected_eligible_voters
        ),
        "child_pa_constituencies": pa_items,
    }


def evaluate_election_reconciliation(election: Election) -> dict[str, Any]:
    """Compute strict NA vs sum(PA) and block-mapping reconciliation diagnostics (ADR-016)."""
    ecs = list(
        ElectionConstituency.objects.select_related(
            "constituency",
            "constituency__parent_na_constituency",
        )
        .filter(election=election, is_active=True)
        .order_by("constituency__code"),
    )
    na_ecs = [ec for ec in ecs if ec.assembly_type == AssemblyType.NATIONAL]
    pa_ecs = [ec for ec in ecs if ec.assembly_type == AssemblyType.PROVINCIAL]
    mappings = list(
        ElectionBlockMapping.objects.select_related(
            "block_code",
            "na_election_constituency__constituency",
            "pa_election_constituency__constituency",
            "pa_election_constituency__constituency__parent_na_constituency",
        )
        .filter(election=election)
        .order_by("block_code__code"),
    )

    discrepancies: list[dict[str, Any]] = []
    if not na_ecs:
        discrepancies.append(
            {
                "code": "NO_NA_CONSTITUENCIES",
                "message": "Election must include at least one active National Assembly (NA) constituency.",
            },
        )
    if not pa_ecs:
        discrepancies.append(
            {
                "code": "NO_PA_CONSTITUENCIES",
                "message": "Election must include at least one active Provincial Assembly (PA) constituency.",
            },
        )
    if not mappings:
        discrepancies.append(
            {
                "code": "NO_BLOCK_MAPPINGS",
                "message": "Election must include complete NA/PA block code mappings before scheduling.",
            },
        )

    pa_children_by_na = _collect_pa_children_by_na(na_ecs, pa_ecs, discrepancies)
    block_na_sums, block_pa_sums, block_na_counts, block_pa_counts = _collect_block_mapping_stats(
        election,
        na_ecs,
        pa_ecs,
        mappings,
        discrepancies,
    )
    na_breakdowns = [
        _evaluate_na_breakdown(
            na_ec=na_ec,
            children=pa_children_by_na.get(na_ec.id, []),
            block_na_sums=block_na_sums,
            block_pa_sums=block_pa_sums,
            block_na_counts=block_na_counts,
            block_pa_counts=block_pa_counts,
            discrepancies=discrepancies,
        )
        for na_ec in na_ecs
    ]

    return {
        "election_id": str(election.id),
        "election_code": election.code,
        "status": election.status,
        "is_reconciled": len(discrepancies) == 0,
        "total_na_constituencies": len(na_ecs),
        "total_pa_constituencies": len(pa_ecs),
        "total_block_mappings": len(mappings),
        "total_na_expected_voters": sum(ec.expected_eligible_voters for ec in na_ecs),
        "total_pa_expected_voters": sum(ec.expected_eligible_voters for ec in pa_ecs),
        "total_block_na_voters": sum(m.na_voter_count for m in mappings),
        "total_block_pa_voters": sum(m.pa_voter_count for m in mappings),
        "na_breakdowns": na_breakdowns,
        "discrepancies": discrepancies,
        "checked_at": timezone.now(),
    }
