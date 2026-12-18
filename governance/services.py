import hashlib
from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from accounts.models import AdministrativeUser
from audit.services import record_audit_event
from candidates.models import Candidate, ElectionCandidate, ElectoralSymbol, PoliticalParty
from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency
from constituencies.services import update_constituency
from core.enums import AdminRole, AssemblyType, CivilStatus, ElectionStatus
from core.exceptions import ConflictError, DomainError, ElectionFrozenError, PreconditionFailedError
from core.validators import normalize_cnic
from elections.models import Election, EligibleVoterSnapshot
from governance.models import ApprovalRequestType, ApprovalStatus, ChangeApprovalRequest
from imports.models import DataImport
from imports.services import promote_data_import
from polling.models import ElectionPollingStation, PollingStation, PollingStationSerialRange
from voters.models import NadraCitizen, Voter
from voters.services import create_or_update_nadra_citizen, update_nadra_citizen
from voters.utils import decrypt_cnic, encrypt_cnic

GOVERNED_MASTER_MODELS: dict[str, type] = {
    "Election": Election,
    "Constituency": Constituency,
    "BlockCode": BlockCode,
    "PoliticalParty": PoliticalParty,
    "ElectoralSymbol": ElectoralSymbol,
    "Candidate": Candidate,
    "PollingStation": PollingStation,
    "NadraCitizen": NadraCitizen,
}


def _json_safe(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "pk"):
        return str(value.pk)
    return value


def _get_non_draft_elections_for_record(instance: Any) -> list[str]:
    """Return election codes of any non-DRAFT active elections referencing this record."""
    if isinstance(instance, Election):
        return [instance.code] if instance.status != ElectionStatus.DRAFT else []

    if isinstance(instance, Constituency):
        return list(
            ElectionConstituency.objects.filter(constituency=instance, election__is_deleted=False)
            .exclude(election__status=ElectionStatus.DRAFT)
            .values_list("election__code", flat=True)
            .distinct(),
        )

    if isinstance(instance, BlockCode):
        mapping_codes = set(
            ElectionBlockMapping.objects.filter(block_code=instance, election__is_deleted=False)
            .exclude(election__status=ElectionStatus.DRAFT)
            .values_list("election__code", flat=True),
        )
        range_codes = set(
            PollingStationSerialRange.objects.filter(block_code=instance, election__is_deleted=False)
            .exclude(election__status=ElectionStatus.DRAFT)
            .values_list("election__code", flat=True),
        )
        return sorted(mapping_codes | range_codes)

    if isinstance(instance, PoliticalParty):
        return list(
            ElectionCandidate.objects.filter(party=instance, election__is_deleted=False)
            .exclude(election__status=ElectionStatus.DRAFT)
            .values_list("election__code", flat=True)
            .distinct(),
        )

    if isinstance(instance, ElectoralSymbol):
        return list(
            ElectionCandidate.objects.filter(symbol=instance, election__is_deleted=False)
            .exclude(election__status=ElectionStatus.DRAFT)
            .values_list("election__code", flat=True)
            .distinct(),
        )

    if isinstance(instance, Candidate):
        return list(
            ElectionCandidate.objects.filter(candidate=instance, election__is_deleted=False)
            .exclude(election__status=ElectionStatus.DRAFT)
            .values_list("election__code", flat=True)
            .distinct(),
        )

    if isinstance(instance, PollingStation):
        return list(
            ElectionPollingStation.objects.filter(polling_station=instance, election__is_deleted=False)
            .exclude(election__status=ElectionStatus.DRAFT)
            .values_list("election__code", flat=True)
            .distinct(),
        )

    if isinstance(instance, NadraCitizen):
        voter_codes = set(
            Voter.objects.filter(citizen=instance, election__is_deleted=False)
            .exclude(election__status=ElectionStatus.DRAFT)
            .values_list("election__code", flat=True),
        )
        block_codes = set(
            ElectionBlockMapping.objects.filter(block_code=instance.block_code, election__is_deleted=False)
            .exclude(election__status=ElectionStatus.DRAFT)
            .values_list("election__code", flat=True),
        )
        return sorted(voter_codes | block_codes)

    return []


def assert_master_record_not_frozen(instance: Any, *, action_label: str = "modify") -> None:
    """Block ANY edit or soft-delete (even by SUPER_ADMIN) if record is sealed by a non-DRAFT election."""
    sealed_codes = _get_non_draft_elections_for_record(instance)
    if sealed_codes:
        model_name = instance.__class__.__name__
        codes_str = ", ".join(sealed_codes[:5])
        raise ElectionFrozenError(
            detail=(
                f"Cannot {action_label} {model_name} because it is sealed by approved/active "
                f"election(s): {codes_str}. Once an election leaves DRAFT, all linked records are immutable."
            ),
            details={
                "model": model_name,
                "record_id": str(instance.pk),
                "sealed_elections": sealed_codes,
            },
        )


def assert_citizen_soft_deletable(citizen: NadraCitizen) -> None:
    """Allow citizen soft-delete ONLY if never linked to any materialized Voter or non-DRAFT election."""
    if Voter.objects.filter(citizen=citizen).exists():
        raise ElectionFrozenError(
            detail=(
                "Cannot soft-delete a NADRA citizen who has already been materialized as an election voter. "
                "Update their civil status (SUSPENDED or DECEASED) instead."
            ),
            code="CITIZEN_LINKED_TO_VOTER",
            details={"citizen_id": str(citizen.id)},
        )
    assert_master_record_not_frozen(citizen, action_label="soft-delete")


def capture_eligible_voter_snapshots(
    *,
    election: Election,
    actor: AdministrativeUser,
) -> list[EligibleVoterSnapshot]:
    """Capture immutable EligibleVoterSnapshot per active ElectionConstituency at DRAFT -> SCHEDULED seal."""
    constituencies = list(
        ElectionConstituency.objects.filter(election=election, is_active=True)
        .select_related("constituency")
        .order_by("assembly_type", "constituency__code"),
    )
    snapshots: list[EligibleVoterSnapshot] = []
    for ec in constituencies:
        existing = EligibleVoterSnapshot.objects.filter(election=election, election_constituency=ec).first()
        if existing is not None:
            snapshots.append(existing)
            continue

        if ec.assembly_type == AssemblyType.NATIONAL:
            block_ids = list(
                ElectionBlockMapping.objects.filter(
                    election=election,
                    na_election_constituency=ec,
                ).values_list("block_code_id", flat=True),
            )
        else:
            block_ids = list(
                ElectionBlockMapping.objects.filter(
                    election=election,
                    pa_election_constituency=ec,
                ).values_list("block_code_id", flat=True),
            )

        citizen_ids = list(
            NadraCitizen.objects.filter(
                block_code_id__in=block_ids,
                is_disabled=True,
                is_deceased=False,
                civil_status=CivilStatus.ACTIVE,
            )
            .order_by("id")
            .values_list("id", flat=True),
        )
        hash_input = "|".join(str(cid) for cid in citizen_ids)
        snapshot_hash = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()
        snap = EligibleVoterSnapshot.objects.create(
            election=election,
            election_constituency=ec,
            assembly_type=ec.assembly_type,
            eligible_disabled_citizens_count=len(citizen_ids),
            snapshot_hash_sha256=snapshot_hash,
            captured_by=actor,
        )
        snapshots.append(snap)
    return snapshots


def soft_delete_governed_record(
    *,
    instance: Any,
    actor: AdministrativeUser,
    reason: str,
    ip_address: str | None = None,
    user_agent: str = "",
) -> Any:
    """Traceable soft-delete for unfrozen Tier-C records & unlinked citizens (hard delete always forbidden)."""
    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        raise DomainError(
            detail="A deletion reason is required for traceable soft-delete.",
            code="DELETION_REASON_REQUIRED",
            accessible_message="Please provide a reason before archiving this record.",
        )

    if isinstance(instance, NadraCitizen):
        assert_citizen_soft_deletable(instance)
    else:
        assert_master_record_not_frozen(instance, action_label="soft-delete")

    with transaction.atomic():
        instance.soft_delete(actor=actor, reason=cleaned_reason)
        record_audit_event(
            action=f"{instance.__class__.__name__.upper()}_SOFT_DELETED",
            resource_type=instance.__class__.__name__,
            resource_id=str(instance.pk),
            actor=actor,
            reason=cleaned_reason,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"version": instance.version},
        )
    return instance


def _sanitize_citizen_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Never persist plaintext CNIC in ChangeApprovalRequest; encrypt and store masked preview."""
    sanitized = _json_safe(payload)
    raw_cnic = sanitized.pop("cnic", None)
    if raw_cnic:
        normalized = normalize_cnic(str(raw_cnic))
        sanitized["_cnic_encrypted"] = encrypt_cnic(normalized)
        sanitized["masked_cnic"] = f"*****-***{normalized[-4:-1]}-{normalized[-1]}"
    return sanitized


def submit_approval_request(
    *,
    actor: AdministrativeUser,
    request_type: str,
    target_model: str,
    target_id: str = "",
    target_label: str = "",
    proposed_payload: dict[str, Any] | None = None,
    before_snapshot: dict[str, Any] | None = None,
    reason: str = "",
    ip_address: str | None = None,
    user_agent: str = "",
) -> ChangeApprovalRequest:
    """Create a PENDING Maker-Checker ChangeApprovalRequest for SUPER_ADMIN review."""
    if actor.role not in {AdminRole.ELECTION_MANAGER, AdminRole.SUPER_ADMIN}:
        raise DomainError(
            detail="Only ELECTION_MANAGER or SUPER_ADMIN accounts may submit electoral approval requests.",
            code="PERMISSION_DENIED",
            status_code=403,
        )

    cleaned_reason = (reason or "").strip() or f"Submitted {request_type} request for {target_model}."
    raw_payload = dict(proposed_payload or {})
    stored_payload = (
        _sanitize_citizen_payload(raw_payload)
        if request_type == ApprovalRequestType.CITIZEN_CREATE
        else _json_safe(raw_payload)
    )

    with transaction.atomic():
        req = ChangeApprovalRequest.objects.create(
            request_type=request_type,
            target_model=target_model,
            target_id=str(target_id or ""),
            target_label=(target_label or f"{target_model} {target_id or 'NEW'}")[:255],
            proposed_payload=stored_payload,
            before_snapshot=_json_safe(before_snapshot or {}),
            reason=cleaned_reason,
            status=ApprovalStatus.PENDING,
            requested_by=actor,
        )
        record_audit_event(
            action="APPROVAL_REQUEST_SUBMITTED",
            resource_type="ChangeApprovalRequest",
            resource_id=str(req.id),
            actor=actor,
            reason=cleaned_reason,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "request_type": request_type,
                "target_model": target_model,
                "target_id": str(target_id or ""),
            },
        )
    return req


def _execute_master_update(
    *,
    target_model: str,
    target_id: str,
    payload: dict[str, Any],
    actor: AdministrativeUser,
    reason: str,
    ip_address: str | None,
    user_agent: str,
) -> dict[str, Any]:
    model_cls = GOVERNED_MASTER_MODELS.get(target_model)
    if model_cls is None:
        raise DomainError(detail=f"Unsupported target model '{target_model}'.", code="INVALID_TARGET_MODEL")

    instance = model_cls.objects.get(pk=target_id)
    assert_master_record_not_frozen(instance, action_label="update")

    if target_model == "Constituency":
        updated = update_constituency(
            actor=actor,
            constituency=instance,
            validated_data=payload,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return {"id": str(updated.id), "code": updated.code}

    for field, raw_value in payload.items():
        if field in {"id", "pk", "is_deleted", "deleted_at", "deleted_by", "created_by", "created_at"}:
            continue
        assigned_value = raw_value
        if field == "party" and raw_value is not None and not isinstance(raw_value, PoliticalParty):
            assigned_value = PoliticalParty.objects.get(pk=raw_value)
        setattr(instance, field, assigned_value)
    instance.updated_by = actor
    if hasattr(instance, "version"):
        instance.version = (instance.version or 1) + 1
    instance.save()
    record_audit_event(
        action=f"{target_model.upper()}_APPROVED_UPDATE",
        resource_type=target_model,
        resource_id=str(instance.pk),
        actor=actor,
        reason=reason,
        ip_address=ip_address,
        user_agent=user_agent,
        metadata={"changed_fields": sorted(payload.keys())},
    )
    return {"id": str(instance.pk), "model": target_model}


def _execute_citizen_create(
    *,
    payload: dict[str, Any],
    actor: AdministrativeUser,
    ip_address: str | None,
    user_agent: str,
) -> dict[str, Any]:
    exec_payload = dict(payload)
    encrypted = exec_payload.pop("_cnic_encrypted", None)
    exec_payload.pop("masked_cnic", None)
    if not encrypted:
        raise PreconditionFailedError(
            detail="Encrypted CNIC payload missing on approval request.",
            code="MISSING_CNIC_PAYLOAD",
        )
    exec_payload["cnic"] = decrypt_cnic(encrypted)
    block_val = exec_payload.get("block_code")
    if block_val and not isinstance(block_val, BlockCode):
        exec_payload["block_code"] = BlockCode.objects.get(pk=block_val)
    citizen, _ = create_or_update_nadra_citizen(
        actor=actor,
        validated_data=exec_payload,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    return {"citizen_id": str(citizen.id), "full_name": citizen.full_name, "masked_cnic": citizen.masked_cnic}


def _execute_citizen_update(
    *,
    target_id: str,
    payload: dict[str, Any],
    actor: AdministrativeUser,
    ip_address: str | None,
    user_agent: str,
) -> dict[str, Any]:
    citizen = NadraCitizen.objects.get(pk=target_id)
    exec_payload = dict(payload)
    block_val = exec_payload.get("block_code")
    if block_val and not isinstance(block_val, BlockCode):
        exec_payload["block_code"] = BlockCode.objects.get(pk=block_val)
    updated_citizen = update_nadra_citizen(
        actor=actor,
        citizen=citizen,
        validated_data=exec_payload,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    return {"citizen_id": str(updated_citizen.id), "civil_status": updated_citizen.civil_status}


def _dispatch_approved_request(
    *,
    req: ChangeApprovalRequest,
    actor: AdministrativeUser,
    review_note: str,
    ip_address: str | None,
    user_agent: str,
) -> dict[str, Any]:
    payload = dict(req.proposed_payload or {})
    combined_reason = review_note.strip() or req.reason

    if req.request_type == ApprovalRequestType.ELECTION_TRANSITION:
        from elections.services import transition_election_status  # noqa: PLC0415

        election = Election.objects.get(pk=req.target_id)
        updated = transition_election_status(
            actor=actor,
            election=election,
            target_status=payload["target_status"],
            reason=combined_reason,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return {"election_id": str(updated.id), "code": updated.code, "status": updated.status}

    if req.request_type == ApprovalRequestType.CSV_PROMOTE:
        data_import = DataImport.objects.get(pk=req.target_id)
        promoted = promote_data_import(
            data_import=data_import,
            actor=actor,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return {"import_id": str(promoted.id), "status": promoted.status}

    if req.request_type == ApprovalRequestType.CITIZEN_CREATE:
        return _execute_citizen_create(
            payload=payload,
            actor=actor,
            ip_address=ip_address,
            user_agent=user_agent,
        )

    if req.request_type == ApprovalRequestType.CITIZEN_UPDATE:
        return _execute_citizen_update(
            target_id=req.target_id,
            payload=payload,
            actor=actor,
            ip_address=ip_address,
            user_agent=user_agent,
        )

    if req.request_type in {ApprovalRequestType.CITIZEN_SOFT_DELETE, ApprovalRequestType.MASTER_SOFT_DELETE}:
        model_cls = GOVERNED_MASTER_MODELS.get(req.target_model)
        if model_cls is None:
            raise DomainError(detail=f"Unsupported soft-delete model '{req.target_model}'.", code="INVALID_TARGET")
        instance = model_cls.objects.get(pk=req.target_id)
        soft_delete_governed_record(
            instance=instance,
            actor=actor,
            reason=combined_reason,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return {"deleted_id": str(instance.pk), "model": req.target_model, "is_deleted": True}

    if req.request_type == ApprovalRequestType.MASTER_UPDATE:
        return _execute_master_update(
            target_model=req.target_model,
            target_id=req.target_id,
            payload=payload,
            actor=actor,
            reason=combined_reason,
            ip_address=ip_address,
            user_agent=user_agent,
        )

    raise DomainError(detail=f"Unsupported approval request type '{req.request_type}'.", code="UNSUPPORTED_REQUEST")


def approve_change_request(
    *,
    actor: AdministrativeUser,
    request_obj: ChangeApprovalRequest,
    review_note: str = "",
    ip_address: str | None = None,
    user_agent: str = "",
) -> ChangeApprovalRequest:
    """Strict 4-Eyes approval: SUPER_ADMIN ONLY (never CREATOR_SUPERUSER) and approver != requester."""
    if actor.role != AdminRole.SUPER_ADMIN:
        raise DomainError(
            detail=(
                "Only a SUPER_ADMIN account may approve electoral change requests. "
                "CREATOR_SUPERUSER and ELECTION_MANAGER accounts cannot approve."
            ),
            code="SUPER_ADMIN_APPROVAL_REQUIRED",
            status_code=403,
            accessible_message="Only a Super Admin can approve this request.",
        )

    if actor.id == request_obj.requested_by_id:
        raise DomainError(
            detail="Maker-Checker violation: you cannot approve your own change request.",
            code="SELF_APPROVAL_FORBIDDEN",
            status_code=403,
            accessible_message="You cannot approve a request you submitted yourself.",
        )

    with transaction.atomic():
        locked = ChangeApprovalRequest.objects.select_for_update().get(id=request_obj.id)
        if locked.status != ApprovalStatus.PENDING:
            raise ConflictError(
                detail=f"Approval request is already '{locked.status}' and cannot be approved.",
                code="APPROVAL_ALREADY_RESOLVED",
            )

        result = _dispatch_approved_request(
            req=locked,
            actor=actor,
            review_note=review_note,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        locked.status = ApprovalStatus.APPROVED
        locked.reviewed_by = actor
        locked.review_note = (review_note or "").strip()
        locked.reviewed_at = timezone.now()
        locked.executed_result = _json_safe(result)
        locked.save(
            update_fields=["status", "reviewed_by", "review_note", "reviewed_at", "executed_result", "updated_at"],
        )
        record_audit_event(
            action="APPROVAL_REQUEST_APPROVED",
            resource_type="ChangeApprovalRequest",
            resource_id=str(locked.id),
            actor=actor,
            reason=locked.review_note or f"Approved {locked.request_type} on {locked.target_model}.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "request_type": locked.request_type,
                "target_model": locked.target_model,
                "target_id": locked.target_id,
                "requested_by_id": str(locked.requested_by_id),
            },
        )
    return locked


def reject_change_request(
    *,
    actor: AdministrativeUser,
    request_obj: ChangeApprovalRequest,
    review_note: str,
    ip_address: str | None = None,
    user_agent: str = "",
) -> ChangeApprovalRequest:
    """Reject a PENDING change request (SUPER_ADMIN only, mandatory review_note)."""
    if actor.role != AdminRole.SUPER_ADMIN:
        raise DomainError(
            detail="Only a SUPER_ADMIN account may reject electoral change requests.",
            code="SUPER_ADMIN_APPROVAL_REQUIRED",
            status_code=403,
        )
    cleaned_note = (review_note or "").strip()
    if not cleaned_note:
        raise DomainError(
            detail="A review_note explaining the rejection reason is required.",
            code="REJECTION_REASON_REQUIRED",
        )

    with transaction.atomic():
        locked = ChangeApprovalRequest.objects.select_for_update().get(id=request_obj.id)
        if locked.status != ApprovalStatus.PENDING:
            raise ConflictError(
                detail=f"Approval request is already '{locked.status}'.",
                code="APPROVAL_ALREADY_RESOLVED",
            )
        locked.status = ApprovalStatus.REJECTED
        locked.reviewed_by = actor
        locked.review_note = cleaned_note
        locked.reviewed_at = timezone.now()
        locked.save(update_fields=["status", "reviewed_by", "review_note", "reviewed_at", "updated_at"])
        record_audit_event(
            action="APPROVAL_REQUEST_REJECTED",
            resource_type="ChangeApprovalRequest",
            resource_id=str(locked.id),
            actor=actor,
            reason=cleaned_note,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"request_type": locked.request_type, "target_model": locked.target_model},
        )
    return locked


def withdraw_change_request(
    *,
    actor: AdministrativeUser,
    request_obj: ChangeApprovalRequest,
    ip_address: str | None = None,
    user_agent: str = "",
) -> ChangeApprovalRequest:
    """Allow the original requester to withdraw their own PENDING request before review."""
    if actor.id != request_obj.requested_by_id:
        raise DomainError(
            detail="Only the original requester may withdraw this approval request.",
            code="WITHDRAW_FORBIDDEN",
            status_code=403,
        )
    with transaction.atomic():
        locked = ChangeApprovalRequest.objects.select_for_update().get(id=request_obj.id)
        if locked.status != ApprovalStatus.PENDING:
            raise ConflictError(
                detail=f"Approval request is already '{locked.status}' and cannot be withdrawn.",
                code="APPROVAL_ALREADY_RESOLVED",
            )
        locked.status = ApprovalStatus.WITHDRAWN
        locked.reviewed_at = timezone.now()
        locked.save(update_fields=["status", "reviewed_at", "updated_at"])
        record_audit_event(
            action="APPROVAL_REQUEST_WITHDRAWN",
            resource_type="ChangeApprovalRequest",
            resource_id=str(locked.id),
            actor=actor,
            reason="Withdrawn by requester prior to review.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
    return locked
