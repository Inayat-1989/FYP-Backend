from django.db.models import QuerySet

from constituencies.models import BlockCode
from elections.models import Election
from polling.models import (
    ElectionPollingStation,
    PollingStation,
    PollingStationConstituency,
    PollingStationSerialRange,
)


def get_polling_stations_queryset() -> QuerySet[PollingStation]:
    return PollingStation.objects.select_related("created_by", "updated_by").order_by("code")


def get_election_polling_stations_queryset() -> QuerySet[ElectionPollingStation]:
    return ElectionPollingStation.objects.select_related(
        "election",
        "polling_station",
        "created_by",
        "updated_by",
    ).order_by("election__code", "polling_station__code")


def get_polling_station_constituencies_queryset() -> QuerySet[PollingStationConstituency]:
    return PollingStationConstituency.objects.select_related(
        "election_polling_station",
        "election_polling_station__election",
        "election_polling_station__polling_station",
        "election_constituency",
        "election_constituency__constituency",
        "created_by",
        "updated_by",
    ).order_by("election_polling_station__polling_station__code", "election_constituency__constituency__code")


def get_serial_ranges_queryset() -> QuerySet[PollingStationSerialRange]:
    return PollingStationSerialRange.objects.select_related(
        "election",
        "block_code",
        "polling_station_constituency",
        "polling_station_constituency__election_polling_station__polling_station",
        "polling_station_constituency__election_constituency__constituency",
        "created_by",
        "updated_by",
    ).order_by("election__code", "block_code__code", "serial_start")


def resolve_polling_station_for_serial(
    *,
    election: Election,
    block_code: BlockCode,
    assembly_type: str,
    serial_number: int,
) -> PollingStationSerialRange | None:
    """Resolve the exact PollingStationSerialRange covering a citizen's block & serial number."""
    return (
        get_serial_ranges_queryset()
        .filter(
            election=election,
            block_code=block_code,
            polling_station_constituency__election_constituency__assembly_type=assembly_type,
            serial_start__lte=serial_number,
            serial_end__gte=serial_number,
        )
        .first()
    )
