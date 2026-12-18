from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import AdministrativeUser
from audit.services import record_audit_event
from core.enums import ElectionStatus
from core.exceptions import (
    ConcurrentOpenElectionError,
    DomainError,
    ElectionFrozenError,
    ElectionTransitionError,
    PreconditionFailedError,
    ReconciliationMismatchError,
)
from elections.models import Election, ElectionEvent
from elections.selectors import evaluate_election_reconciliation

ALLOWED_ELECTION_TRANSITIONS: dict[str, set[str]] = {
    ElectionStatus.DRAFT: {ElectionStatus.SCHEDULED, ElectionStatus.CANCELLED},
    ElectionStatus.SCHEDULED: {ElectionStatus.OPEN, ElectionStatus.CANCELLED},
    ElectionStatus.OPEN: {ElectionStatus.SUSPENDED, ElectionStatus.CLOSED},
    ElectionStatus.SUSPENDED: {ElectionStatus.OPEN, ElectionStatus.CLOSED},
    ElectionStatus.CLOSED: {ElectionStatus.TALLYING},
    ElectionStatus.TALLYING: {ElectionStatus.CERTIFIED},
    ElectionStatus.CERTIFIED: set(),
    ElectionStatus.CANCELLED: set(),
}


def assert_election_mutable(election: Election) -> None:
    """Enforce configuration freeze once an election advances out of DRAFT (ADR-014)."""
    if election.status != ElectionStatus.DRAFT:
        raise ElectionFrozenError(
            detail=(
                f"Election '{election.code}' is frozen in status '{election.status}'. "
                "Configuration changes are only permitted while in DRAFT."
            ),
            details={"election_id": str(election.id), "election_code": election.code, "status": election.status},
        )


def validate_election_schedule(
    *,
    scheduled_start_at: datetime,
    scheduled_end_at: datetime,
    timezone_name: str,
    enforce_lead_time: bool = True,
) -> None:
    """Validate IANA timezone, start < end, and configurable MIN_ELECTION_LEAD_HOURS (ADR-014)."""
    try:
        ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise DomainError(
            detail=f"Invalid IANA timezone '{timezone_name}'.",
            code="INVALID_TIMEZONE",
        ) from exc

    if scheduled_end_at <= scheduled_start_at:
        raise DomainError(
            detail="scheduled_end_at must be strictly after scheduled_start_at.",
            code="INVALID_SCHEDULE_WINDOW",
            accessible_message="The election end time must be later than the start time.",
        )

    lead_hours = getattr(settings, "MIN_ELECTION_LEAD_HOURS", 0)
    if enforce_lead_time and lead_hours > 0:
        min_start = timezone.now() + timedelta(hours=lead_hours)
        if scheduled_start_at < min_start:
            raise PreconditionFailedError(
                detail=(
                    f"Election must be scheduled at least {lead_hours} hour(s) in advance "
                    f"(earliest start: {min_start.isoformat()})."
                ),
                code="INSUFFICIENT_ELECTION_LEAD_TIME",
                accessible_message=f"Elections require at least {lead_hours} hours notice before opening.",
            )


def create_election(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> Election:
    """Create a new DRAFT election and emit its initial immutable ElectionEvent and AuditEvent."""
    validate_election_schedule(
        scheduled_start_at=validated_data["scheduled_start_at"],
        scheduled_end_at=validated_data["scheduled_end_at"],
        timezone_name=validated_data.get("timezone_name", "Asia/Karachi"),
        enforce_lead_time=True,
    )

    with transaction.atomic():
        election = Election.objects.create(
            code=validated_data["code"].strip().upper(),
            title=validated_data["title"].strip(),
            title_ur=validated_data.get("title_ur", "").strip(),
            description=validated_data.get("description", ""),
            timezone_name=validated_data.get("timezone_name", "Asia/Karachi"),
            scheduled_start_at=validated_data["scheduled_start_at"],
            scheduled_end_at=validated_data["scheduled_end_at"],
            status=ElectionStatus.DRAFT,
            created_by=actor,
            updated_by=actor,
        )
        ElectionEvent.objects.create(
            election=election,
            from_status="",
            to_status=ElectionStatus.DRAFT,
            actor=actor,
            reason="Election created in DRAFT status.",
            metadata={"code": election.code},
        )
        record_audit_event(
            action="ELECTION_CREATED",
            resource_type="Election",
            resource_id=str(election.id),
            actor=actor,
            reason=f"Created election '{election.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"code": election.code, "title": election.title},
        )
    return election


def update_election(
    *,
    actor: AdministrativeUser,
    election: Election,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> Election:
    """Update a DRAFT election's metadata or schedule; blocks updates once frozen."""
    assert_election_mutable(election)

    new_start = validated_data.get("scheduled_start_at", election.scheduled_start_at)
    new_end = validated_data.get("scheduled_end_at", election.scheduled_end_at)
    new_tz = validated_data.get("timezone_name", election.timezone_name)
    validate_election_schedule(
        scheduled_start_at=new_start,
        scheduled_end_at=new_end,
        timezone_name=new_tz,
        enforce_lead_time=True,
    )

    changed_fields: list[str] = []
    with transaction.atomic():
        locked = Election.objects.select_for_update().get(id=election.id)
        assert_election_mutable(locked)

        for field in ("title", "title_ur", "description", "timezone_name", "scheduled_start_at", "scheduled_end_at"):
            if field in validated_data:
                setattr(locked, field, validated_data[field])
                changed_fields.append(field)

        locked.updated_by = actor
        locked.save()
        record_audit_event(
            action="ELECTION_UPDATED",
            resource_type="Election",
            resource_id=str(locked.id),
            actor=actor,
            reason=f"Updated DRAFT election '{locked.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"changed_fields": changed_fields},
        )
    return locked


def _apply_schedule_transition(
    *,
    locked: Election,
    previous_status: str,
    actor: AdministrativeUser,
    reason: str,
    ip_address: str | None,
    user_agent: str,
) -> tuple[Election | None, DomainError | None]:
    validate_election_schedule(
        scheduled_start_at=locked.scheduled_start_at,
        scheduled_end_at=locked.scheduled_end_at,
        timezone_name=locked.timezone_name,
        enforce_lead_time=True,
    )
    report = evaluate_election_reconciliation(locked)
    if not report["is_reconciled"]:
        summary = "; ".join(item["message"] for item in report["discrepancies"][:5])
        record_audit_event(
            action="ELECTION_SCHEDULE_BLOCKED_RECONCILIATION",
            resource_type="Election",
            resource_id=str(locked.id),
            actor=actor,
            reason=f"Strict NA/PA reconciliation blocked scheduling '{locked.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "discrepancy_count": len(report["discrepancies"]),
                "discrepancies": report["discrepancies"],
            },
        )
        return None, ReconciliationMismatchError(
            detail=(
                "Strict NA vs PA voter reconciliation failed. Fix underlying constituency "
                f"and block-mapping data before scheduling: {summary}"
            ),
            details={
                "election_code": locked.code,
                "discrepancy_count": len(report["discrepancies"]),
                "discrepancies": report["discrepancies"],
            },
        )

    now = timezone.now()
    locked.status = ElectionStatus.SCHEDULED
    locked.frozen_at = now
    locked.reconciliation_verified_at = now
    locked.updated_by = actor
    locked.save()

    from governance.services import capture_eligible_voter_snapshots  # noqa: PLC0415

    snapshots = capture_eligible_voter_snapshots(election=locked, actor=actor)
    snapshot_total = sum(s.eligible_disabled_citizens_count for s in snapshots)

    ElectionEvent.objects.create(
        election=locked,
        from_status=previous_status,
        to_status=ElectionStatus.SCHEDULED,
        actor=actor,
        reason=reason or "Strict NA/PA reconciliation passed; election scheduled and frozen.",
        metadata={
            "total_na_expected_voters": report["total_na_expected_voters"],
            "total_pa_expected_voters": report["total_pa_expected_voters"],
            "total_block_mappings": report["total_block_mappings"],
            "eligible_voter_snapshots_count": len(snapshots),
            "eligible_disabled_snapshot_total": snapshot_total,
        },
    )
    record_audit_event(
        action="ELECTION_SCHEDULED",
        resource_type="Election",
        resource_id=str(locked.id),
        actor=actor,
        reason=reason or f"Scheduled and froze election '{locked.code}'.",
        ip_address=ip_address,
        user_agent=user_agent,
        metadata={"from_status": previous_status, "to_status": ElectionStatus.SCHEDULED},
    )
    return locked, None


def _apply_open_transition(
    *,
    locked: Election,
    previous_status: str,
    actor: AdministrativeUser,
    reason: str,
    ip_address: str | None,
    user_agent: str,
) -> tuple[Election | None, DomainError | None]:
    other_open = (
        Election.objects.select_for_update()
        .filter(status=ElectionStatus.OPEN)
        .exclude(id=locked.id)
        .first()
    )
    if other_open is not None:
        record_audit_event(
            action="ELECTION_OPEN_BLOCKED_CONFLICT",
            resource_type="Election",
            resource_id=str(locked.id),
            actor=actor,
            reason=f"Blocked opening '{locked.code}' because '{other_open.code}' is already OPEN.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"conflicting_election_id": str(other_open.id)},
        )
        return None, ConcurrentOpenElectionError(
            detail=(
                f"Election '{other_open.code}' is currently OPEN. Only one election may be "
                "OPEN at a time; close or suspend it first."
            ),
            details={"conflicting_election_id": str(other_open.id), "conflicting_election_code": other_open.code},
        )

    now = timezone.now()
    locked.status = ElectionStatus.OPEN
    locked.opened_at = locked.opened_at or now
    locked.updated_by = actor
    try:
        locked.save()
    except IntegrityError as exc:
        raise ConcurrentOpenElectionError from exc

    ElectionEvent.objects.create(
        election=locked,
        from_status=previous_status,
        to_status=ElectionStatus.OPEN,
        actor=actor,
        reason=reason or "Election opened for voting.",
    )
    record_audit_event(
        action="ELECTION_OPENED",
        resource_type="Election",
        resource_id=str(locked.id),
        actor=actor,
        reason=reason or f"Opened election '{locked.code}'.",
        ip_address=ip_address,
        user_agent=user_agent,
        metadata={"from_status": previous_status, "to_status": ElectionStatus.OPEN},
    )
    return locked, None


def _apply_standard_transition(
    *,
    locked: Election,
    previous_status: str,
    target_status: str,
    actor: AdministrativeUser,
    reason: str,
    ip_address: str | None,
    user_agent: str,
) -> Election:
    now = timezone.now()
    locked.status = target_status
    if target_status == ElectionStatus.CLOSED:
        locked.closed_at = now
    elif target_status == ElectionStatus.CERTIFIED:
        locked.certified_at = now
    elif target_status == ElectionStatus.CANCELLED:
        locked.cancelled_at = now
    locked.updated_by = actor
    locked.save()

    ElectionEvent.objects.create(
        election=locked,
        from_status=previous_status,
        to_status=target_status,
        actor=actor,
        reason=reason or f"Transitioned election to {target_status}.",
    )
    record_audit_event(
        action=f"ELECTION_{target_status}",
        resource_type="Election",
        resource_id=str(locked.id),
        actor=actor,
        reason=reason or f"Transitioned election '{locked.code}' to {target_status}.",
        ip_address=ip_address,
        user_agent=user_agent,
        metadata={"from_status": previous_status, "to_status": target_status},
    )
    return locked


def transition_election_status(
    *,
    actor: AdministrativeUser,
    election: Election,
    target_status: str,
    reason: str = "",
    ip_address: str | None = None,
    user_agent: str = "",
) -> Election:
    """Atomically transition an election through its lifecycle with strict reconciliation & single-OPEN lock."""
    blocked_error: DomainError | None = None
    updated_election: Election | None = None

    with transaction.atomic():
        locked = Election.objects.select_for_update().get(id=election.id)
        previous_status = locked.status
        allowed_targets = ALLOWED_ELECTION_TRANSITIONS.get(previous_status, set())

        if target_status not in allowed_targets:
            record_audit_event(
                action="ELECTION_TRANSITION_REJECTED",
                resource_type="Election",
                resource_id=str(locked.id),
                actor=actor,
                reason=f"Invalid election transition {previous_status} -> {target_status}.",
                ip_address=ip_address,
                user_agent=user_agent,
                metadata={"from_status": previous_status, "target_status": target_status},
            )
            blocked_error = ElectionTransitionError(
                detail=f"Cannot transition election '{locked.code}' from {previous_status} to {target_status}.",
                accessible_message=f"This election cannot move directly from {previous_status} to {target_status}.",
                details={
                    "from_status": previous_status,
                    "target_status": target_status,
                    "allowed_targets": sorted(allowed_targets),
                },
            )
        elif target_status == ElectionStatus.SCHEDULED:
            updated_election, blocked_error = _apply_schedule_transition(
                locked=locked,
                previous_status=previous_status,
                actor=actor,
                reason=reason,
                ip_address=ip_address,
                user_agent=user_agent,
            )
        elif target_status == ElectionStatus.OPEN:
            updated_election, blocked_error = _apply_open_transition(
                locked=locked,
                previous_status=previous_status,
                actor=actor,
                reason=reason,
                ip_address=ip_address,
                user_agent=user_agent,
            )
        elif target_status == ElectionStatus.CERTIFIED:
            from results.services import evaluate_four_way_conservation  # noqa: PLC0415

            conservation = evaluate_four_way_conservation(election=locked)
            if not conservation["all_checks_passed"]:
                record_audit_event(
                    action="ELECTION_CERTIFICATION_BLOCKED_CONSERVATION",
                    resource_type="Election",
                    resource_id=str(locked.id),
                    actor=actor,
                    reason=f"4-Way Conservation Audit blocked certification of '{locked.code}'.",
                    ip_address=ip_address,
                    user_agent=user_agent,
                    metadata={"invariants": conservation["invariants"]},
                )
                blocked_error = ReconciliationMismatchError(
                    detail=(
                        "Cannot certify election: 4-Way Vote Conservation & SHA-256 Ballot Hash Chain "
                        "verification failed. Compute results and resolve discrepancies first."
                    ),
                    details={
                        "election_code": locked.code,
                        "invariants": conservation["invariants"],
                        "hash_chain": conservation["hash_chain"],
                    },
                )
            else:
                updated_election = _apply_standard_transition(
                    locked=locked,
                    previous_status=previous_status,
                    target_status=target_status,
                    actor=actor,
                    reason=reason,
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
        else:
            updated_election = _apply_standard_transition(
                locked=locked,
                previous_status=previous_status,
                target_status=target_status,
                actor=actor,
                reason=reason,
                ip_address=ip_address,
                user_agent=user_agent,
            )

    if blocked_error is not None:
        raise blocked_error
    if updated_election is None:
        raise DomainError(detail="Failed to transition election status.", code="ELECTION_TRANSITION_ERROR")
    return updated_election
