from typing import Any

from django.db import transaction

from accounts.models import AdministrativeUser
from audit.services import record_audit_event
from core.exceptions import ConflictError, DomainError, OverlappingSerialRangeError
from elections.models import Election
from elections.services import assert_election_mutable
from polling.models import (
    ElectionPollingStation,
    PollingStation,
    PollingStationConstituency,
    PollingStationSerialRange,
)

DEFAULT_SERIAL_RANGE_SIZE = 100


def create_polling_station(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> PollingStation:
    with transaction.atomic():
        station = PollingStation.objects.create(
            code=validated_data["code"].strip().upper(),
            name=validated_data["name"].strip(),
            name_ur=validated_data.get("name_ur", "").strip(),
            province=validated_data["province"].strip(),
            city=validated_data["city"].strip(),
            address=validated_data.get("address", "").strip(),
            is_accessible_venue=validated_data.get("is_accessible_venue", True),
            is_active=validated_data.get("is_active", True),
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="POLLING_STATION_CREATED",
            resource_type="PollingStation",
            resource_id=str(station.id),
            actor=actor,
            reason=f"Created polling station '{station.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
    return station


def create_election_polling_station(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> ElectionPollingStation:
    election = validated_data["election"]
    station = validated_data["polling_station"]
    assert_election_mutable(election)

    if ElectionPollingStation.objects.filter(election=election, polling_station=station).exists():
        raise ConflictError(
            detail=f"Polling station '{station.code}' is already registered in election '{election.code}'.",
            code="DUPLICATE_ELECTION_POLLING_STATION",
        )

    with transaction.atomic():
        eps = ElectionPollingStation.objects.create(
            election=election,
            polling_station=station,
            booth_count=validated_data.get("booth_count", 1),
            is_active=validated_data.get("is_active", True),
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="ELECTION_POLLING_STATION_CREATED",
            resource_type="ElectionPollingStation",
            resource_id=str(eps.id),
            actor=actor,
            reason=f"Assigned polling station '{station.code}' to election '{election.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
    return eps


def create_polling_station_constituency(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> PollingStationConstituency:
    eps = validated_data["election_polling_station"]
    ec = validated_data["election_constituency"]

    if eps.election_id != ec.election_id:
        raise DomainError(
            detail="election_polling_station and election_constituency must belong to the same election.",
            code="ELECTION_SCOPE_MISMATCH",
        )

    assert_election_mutable(eps.election)

    if PollingStationConstituency.objects.filter(
        election_polling_station=eps,
        election_constituency=ec,
    ).exists():
        raise ConflictError(
            detail=(
                f"Polling station '{eps.polling_station.code}' is already linked to "
                f"constituency '{ec.constituency.code}'."
            ),
            code="DUPLICATE_POLLING_STATION_CONSTITUENCY",
        )

    with transaction.atomic():
        psc = PollingStationConstituency.objects.create(
            election_polling_station=eps,
            election_constituency=ec,
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="POLLING_STATION_CONSTITUENCY_CREATED",
            resource_type="PollingStationConstituency",
            resource_id=str(psc.id),
            actor=actor,
            reason=(
                f"Linked polling station '{eps.polling_station.code}' to "
                f"constituency '{ec.constituency.code}'."
            ),
            ip_address=ip_address,
            user_agent=user_agent,
        )
    return psc


def _assert_non_overlapping_serial_range(
    *,
    election_id: Any,
    block_code_id: Any,
    assembly_type: str,
    serial_start: int,
    serial_end: int,
    exclude_range_id: Any = None,
) -> None:
    if serial_start < 1 or serial_end < serial_start:
        raise DomainError(
            detail="serial_start must be >= 1 and serial_end must be >= serial_start.",
            code="INVALID_SERIAL_RANGE",
        )

    overlapping_qs = PollingStationSerialRange.objects.select_related(
        "polling_station_constituency__election_polling_station__polling_station",
        "block_code",
    ).filter(
        election_id=election_id,
        block_code_id=block_code_id,
        polling_station_constituency__election_constituency__assembly_type=assembly_type,
        serial_start__lte=serial_end,
        serial_end__gte=serial_start,
    )
    if exclude_range_id is not None:
        overlapping_qs = overlapping_qs.exclude(id=exclude_range_id)

    conflict = overlapping_qs.first()
    if conflict is not None:
        station_code = conflict.polling_station_constituency.election_polling_station.polling_station.code
        raise OverlappingSerialRangeError(
            detail=(
                f"Serial range [{serial_start}-{serial_end}] overlaps with existing range "
                f"[{conflict.serial_start}-{conflict.serial_end}] assigned to station '{station_code}' "
                f"for block '{conflict.block_code.code}' ({assembly_type})."
            ),
            details={
                "requested_range": [serial_start, serial_end],
                "conflicting_range": [conflict.serial_start, conflict.serial_end],
                "conflicting_station_code": station_code,
                "block_code": conflict.block_code.code,
                "assembly_type": assembly_type,
            },
        )


def create_serial_range(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> PollingStationSerialRange:
    psc: PollingStationConstituency = validated_data["polling_station_constituency"]
    election = validated_data.get("election") or psc.election_polling_station.election
    block_code = validated_data["block_code"]
    serial_start = validated_data["serial_start"]
    serial_end = validated_data["serial_end"]

    if psc.election_polling_station.election_id != election.id:
        raise DomainError(
            detail="polling_station_constituency does not belong to the specified election.",
            code="ELECTION_SCOPE_MISMATCH",
        )

    assembly_type = psc.election_constituency.assembly_type

    with transaction.atomic():
        locked_election = Election.objects.select_for_update().get(id=election.id)
        assert_election_mutable(locked_election)
        _assert_non_overlapping_serial_range(
            election_id=locked_election.id,
            block_code_id=block_code.id,
            assembly_type=assembly_type,
            serial_start=serial_start,
            serial_end=serial_end,
        )
        serial_range = PollingStationSerialRange.objects.create(
            election=locked_election,
            polling_station_constituency=psc,
            block_code=block_code,
            serial_start=serial_start,
            serial_end=serial_end,
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="POLLING_SERIAL_RANGE_CREATED",
            resource_type="PollingStationSerialRange",
            resource_id=str(serial_range.id),
            actor=actor,
            reason=(
                f"Created serial range [{serial_start}-{serial_end}] for block '{block_code.code}' "
                f"({assembly_type}) in election '{locked_election.code}'."
            ),
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "block_code": block_code.code,
                "assembly_type": assembly_type,
                "serial_start": serial_start,
                "serial_end": serial_end,
            },
        )
    return serial_range


def update_serial_range(
    *,
    actor: AdministrativeUser,
    serial_range: PollingStationSerialRange,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> PollingStationSerialRange:
    psc = validated_data.get("polling_station_constituency", serial_range.polling_station_constituency)
    block_code = validated_data.get("block_code", serial_range.block_code)
    serial_start = validated_data.get("serial_start", serial_range.serial_start)
    serial_end = validated_data.get("serial_end", serial_range.serial_end)

    if psc.election_polling_station.election_id != serial_range.election_id:
        raise DomainError(
            detail="polling_station_constituency does not belong to this election.",
            code="ELECTION_SCOPE_MISMATCH",
        )

    assembly_type = psc.election_constituency.assembly_type

    with transaction.atomic():
        locked_election = Election.objects.select_for_update().get(id=serial_range.election_id)
        assert_election_mutable(locked_election)
        _assert_non_overlapping_serial_range(
            election_id=locked_election.id,
            block_code_id=block_code.id,
            assembly_type=assembly_type,
            serial_start=serial_start,
            serial_end=serial_end,
            exclude_range_id=serial_range.id,
        )
        serial_range.polling_station_constituency = psc
        serial_range.block_code = block_code
        serial_range.serial_start = serial_start
        serial_range.serial_end = serial_end
        serial_range.updated_by = actor
        serial_range.save()

        record_audit_event(
            action="POLLING_SERIAL_RANGE_UPDATED",
            resource_type="PollingStationSerialRange",
            resource_id=str(serial_range.id),
            actor=actor,
            reason=f"Updated serial range to [{serial_start}-{serial_end}] for block '{block_code.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
    return serial_range
