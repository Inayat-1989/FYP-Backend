from typing import Any

from django.db import transaction

from accounts.models import AdministrativeUser
from audit.services import record_audit_event
from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency
from core.enums import AssemblyType
from core.exceptions import ConflictError, DomainError
from elections.services import assert_election_mutable


def _validate_constituency_hierarchy(*, assembly_type: str, parent_na: Constituency | None) -> None:
    if assembly_type == AssemblyType.NATIONAL and parent_na is not None:
        raise DomainError(
            detail="A National Assembly (NA) constituency cannot have a parent_na_constituency.",
            code="INVALID_CONSTITUENCY_HIERARCHY",
        )
    if (
        assembly_type == AssemblyType.PROVINCIAL
        and parent_na is not None
        and parent_na.assembly_type != AssemblyType.NATIONAL
    ):
        raise DomainError(
            detail="parent_na_constituency must be a National Assembly (NATIONAL) constituency.",
            code="INVALID_CONSTITUENCY_HIERARCHY",
        )


def create_constituency(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> Constituency:
    assembly_type = validated_data["assembly_type"]
    parent_na = validated_data.get("parent_na_constituency")
    _validate_constituency_hierarchy(assembly_type=assembly_type, parent_na=parent_na)

    with transaction.atomic():
        constituency = Constituency.objects.create(
            code=validated_data["code"].strip().upper(),
            name=validated_data["name"].strip(),
            name_ur=validated_data.get("name_ur", "").strip(),
            assembly_type=assembly_type,
            parent_na_constituency=parent_na,
            province=validated_data["province"].strip(),
            district=validated_data.get("district", "").strip(),
            is_active=validated_data.get("is_active", True),
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="CONSTITUENCY_CREATED",
            resource_type="Constituency",
            resource_id=str(constituency.id),
            actor=actor,
            reason=f"Created constituency '{constituency.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"code": constituency.code, "assembly_type": constituency.assembly_type},
        )
    return constituency


def update_constituency(
    *,
    actor: AdministrativeUser,
    constituency: Constituency,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> Constituency:
    new_type = validated_data.get("assembly_type", constituency.assembly_type)
    new_parent = validated_data.get("parent_na_constituency", constituency.parent_na_constituency)
    if new_parent is not None and new_parent.id == constituency.id:
        raise DomainError(
            detail="A constituency cannot be its own parent.",
            code="INVALID_CONSTITUENCY_HIERARCHY",
        )
    _validate_constituency_hierarchy(assembly_type=new_type, parent_na=new_parent)

    updatable_fields = (
        "name",
        "name_ur",
        "assembly_type",
        "parent_na_constituency",
        "province",
        "district",
        "is_active",
    )
    with transaction.atomic():
        for field in updatable_fields:
            if field in validated_data:
                setattr(constituency, field, validated_data[field])
        constituency.updated_by = actor
        constituency.save()
        record_audit_event(
            action="CONSTITUENCY_UPDATED",
            resource_type="Constituency",
            resource_id=str(constituency.id),
            actor=actor,
            reason=f"Updated constituency '{constituency.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
    return constituency


def create_block_code(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> BlockCode:
    with transaction.atomic():
        block = BlockCode.objects.create(
            code=validated_data["code"].strip().upper(),
            province=validated_data["province"].strip(),
            city=validated_data["city"].strip(),
            district=validated_data.get("district", "").strip(),
            area_name=validated_data.get("area_name", "").strip(),
            is_active=validated_data.get("is_active", True),
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="BLOCK_CODE_CREATED",
            resource_type="BlockCode",
            resource_id=str(block.id),
            actor=actor,
            reason=f"Created block code '{block.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
    return block


def create_election_constituency(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> ElectionConstituency:
    election = validated_data["election"]
    constituency = validated_data["constituency"]
    assert_election_mutable(election)

    if ElectionConstituency.objects.filter(election=election, constituency=constituency).exists():
        raise ConflictError(
            detail=f"Constituency '{constituency.code}' is already registered in election '{election.code}'.",
            code="DUPLICATE_ELECTION_CONSTITUENCY",
        )

    with transaction.atomic():
        ec = ElectionConstituency.objects.create(
            election=election,
            constituency=constituency,
            assembly_type=constituency.assembly_type,
            expected_eligible_voters=validated_data.get("expected_eligible_voters", 0),
            is_active=validated_data.get("is_active", True),
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="ELECTION_CONSTITUENCY_CREATED",
            resource_type="ElectionConstituency",
            resource_id=str(ec.id),
            actor=actor,
            reason=f"Linked constituency '{constituency.code}' to election '{election.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"expected_eligible_voters": ec.expected_eligible_voters},
        )
    return ec


def update_election_constituency(
    *,
    actor: AdministrativeUser,
    election_constituency: ElectionConstituency,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> ElectionConstituency:
    assert_election_mutable(election_constituency.election)

    with transaction.atomic():
        for field in ("expected_eligible_voters", "is_active"):
            if field in validated_data:
                setattr(election_constituency, field, validated_data[field])
        election_constituency.updated_by = actor
        election_constituency.save()
        record_audit_event(
            action="ELECTION_CONSTITUENCY_UPDATED",
            resource_type="ElectionConstituency",
            resource_id=str(election_constituency.id),
            actor=actor,
            reason=(
                f"Updated constituency '{election_constituency.constituency.code}' "
                f"in election '{election_constituency.election.code}'."
            ),
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"expected_eligible_voters": election_constituency.expected_eligible_voters},
        )
    return election_constituency


def _validate_block_mapping_pair(
    *,
    election_id: Any,
    na_ec: ElectionConstituency,
    pa_ec: ElectionConstituency,
) -> None:
    if na_ec.election_id != election_id or pa_ec.election_id != election_id:
        raise DomainError(
            detail="Both NA and PA election constituencies must belong to the same election.",
            code="ELECTION_SCOPE_MISMATCH",
        )
    if na_ec.assembly_type != AssemblyType.NATIONAL:
        raise DomainError(
            detail="na_election_constituency must have assembly_type=NATIONAL.",
            code="INVALID_NA_CONSTITUENCY",
        )
    if pa_ec.assembly_type != AssemblyType.PROVINCIAL:
        raise DomainError(
            detail="pa_election_constituency must have assembly_type=PROVINCIAL.",
            code="INVALID_PA_CONSTITUENCY",
        )
    if pa_ec.constituency.parent_na_constituency_id != na_ec.constituency_id:
        raise DomainError(
            detail=(
                f"PA constituency '{pa_ec.constituency.code}' does not belong to parent NA "
                f"constituency '{na_ec.constituency.code}'."
            ),
            code="NA_PA_HIERARCHY_MISMATCH",
        )


def create_election_block_mapping(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> ElectionBlockMapping:
    election = validated_data["election"]
    block_code = validated_data["block_code"]
    na_ec = validated_data["na_election_constituency"]
    pa_ec = validated_data["pa_election_constituency"]

    assert_election_mutable(election)
    _validate_block_mapping_pair(election_id=election.id, na_ec=na_ec, pa_ec=pa_ec)

    if ElectionBlockMapping.objects.filter(election=election, block_code=block_code).exists():
        raise ConflictError(
            detail=f"Block code '{block_code.code}' is already mapped in election '{election.code}'.",
            code="DUPLICATE_BLOCK_MAPPING",
        )

    with transaction.atomic():
        mapping = ElectionBlockMapping.objects.create(
            election=election,
            block_code=block_code,
            na_election_constituency=na_ec,
            pa_election_constituency=pa_ec,
            na_voter_count=validated_data.get("na_voter_count", 0),
            pa_voter_count=validated_data.get("pa_voter_count", 0),
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="ELECTION_BLOCK_MAPPING_CREATED",
            resource_type="ElectionBlockMapping",
            resource_id=str(mapping.id),
            actor=actor,
            reason=f"Mapped block '{block_code.code}' in election '{election.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "na_code": na_ec.constituency.code,
                "pa_code": pa_ec.constituency.code,
                "na_voter_count": mapping.na_voter_count,
                "pa_voter_count": mapping.pa_voter_count,
            },
        )
    return mapping


def update_election_block_mapping(
    *,
    actor: AdministrativeUser,
    mapping: ElectionBlockMapping,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> ElectionBlockMapping:
    assert_election_mutable(mapping.election)

    na_ec = validated_data.get("na_election_constituency", mapping.na_election_constituency)
    pa_ec = validated_data.get("pa_election_constituency", mapping.pa_election_constituency)
    _validate_block_mapping_pair(election_id=mapping.election_id, na_ec=na_ec, pa_ec=pa_ec)

    with transaction.atomic():
        for field in ("na_election_constituency", "pa_election_constituency", "na_voter_count", "pa_voter_count"):
            if field in validated_data:
                setattr(mapping, field, validated_data[field])
        mapping.updated_by = actor
        mapping.save()
        record_audit_event(
            action="ELECTION_BLOCK_MAPPING_UPDATED",
            resource_type="ElectionBlockMapping",
            resource_id=str(mapping.id),
            actor=actor,
            reason=f"Updated block mapping '{mapping.block_code.code}' in election '{mapping.election.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"na_voter_count": mapping.na_voter_count, "pa_voter_count": mapping.pa_voter_count},
        )
    return mapping
