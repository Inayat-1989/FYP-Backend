import hashlib
import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models.fields.files import FieldFile
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.models import AdministrativeUser
from audit.services import record_audit_event
from candidates.models import Candidate, ElectionCandidate, ElectoralSymbol, PoliticalParty
from candidates.services import create_candidate, create_electoral_symbol, create_political_party
from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency
from constituencies.services import create_block_code, create_constituency, update_constituency
from core.enums import AdminRole, AssemblyType, CivilStatus, ElectionStatus
from core.exceptions import (
    ConflictError,
    DomainError,
    ElectionFrozenError,
    PreconditionFailedError,
    ResourceNotFoundError,
)
from core.validators import normalize_cnic, validate_electoral_media_upload
from elections.models import Election, EligibleVoterSnapshot
from governance.models import ApprovalRequestType, ApprovalStatus, ChangeApprovalRequest
from imports.models import DataImport
from imports.services import promote_data_import
from polling.models import ElectionPollingStation, PollingStation, PollingStationSerialRange
from polling.services import create_polling_station
from voters.models import NadraCitizen, Voter
from voters.services import create_or_update_nadra_citizen, update_nadra_citizen
from voters.utils import decrypt_cnic, encrypt_cnic

STAGED_UPLOADS_SUBDIR = "_staged_uploads"
STAGED_UPLOAD_PATH_KEY = "_staged_upload_path"
MEDIA_UPLOAD_FIELDS: frozenset[str] = frozenset({"flag_image", "symbol_image"})
MAX_STAGED_FILENAME_LEN = 80
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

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

CITIZEN_EDITABLE_FIELDS: set[str] = {
    "full_name",
    "full_name_ur",
    "civil_status",
    "is_disabled",
    "is_deceased",
    "province",
    "city",
    "district",
    "block_code",
    "serial_number",
    "preferred_language",
}

CITIZEN_CREATABLE_FIELDS: set[str] = CITIZEN_EDITABLE_FIELDS | {"cnic"}

# Explicit field allowlists for EVERY model in GOVERNED_MASTER_MODELS (blocks mass-assignment escalation).
# Strictly forbids Election.status, lifecycle timestamps, audit/system fields, and CNIC secrets.
GOVERNED_EDITABLE_FIELDS: dict[str, set[str]] = {
    "Election": {
        "title",
        "title_ur",
        "description",
        "scheduled_start_at",
        "scheduled_end_at",
        "timezone_name",
    },
    "Constituency": {
        "name",
        "name_ur",
        "assembly_type",
        "parent_na_constituency",
        "province",
        "district",
        "is_active",
    },
    "BlockCode": {
        "province",
        "city",
        "district",
        "area_name",
        "is_active",
    },
    "PoliticalParty": {
        "name",
        "name_ur",
        "short_name",
        "flag_image",
        "is_independent_group",
        "is_active",
    },
    "ElectoralSymbol": {
        "name",
        "name_ur",
        "party",
        "image_path",
        "symbol_image",
        "tts_label",
        "tts_label_ur",
        "accessible_description",
        "accessible_description_ur",
        "is_active",
    },
    "Candidate": {
        "full_name",
        "full_name_ur",
        "party",
        "biography",
        "is_active",
    },
    "PollingStation": {
        "name",
        "name_ur",
        "province",
        "city",
        "address",
        "is_accessible_venue",
        "is_active",
    },
    "NadraCitizen": set(CITIZEN_EDITABLE_FIELDS),
}

GOVERNED_CREATABLE_FIELDS: dict[str, set[str]] = {
    "Election": GOVERNED_EDITABLE_FIELDS["Election"] | {"code"},
    "Constituency": GOVERNED_EDITABLE_FIELDS["Constituency"] | {"code"},
    "BlockCode": GOVERNED_EDITABLE_FIELDS["BlockCode"] | {"code"},
    "PoliticalParty": GOVERNED_EDITABLE_FIELDS["PoliticalParty"] | {"code"},
    "ElectoralSymbol": GOVERNED_EDITABLE_FIELDS["ElectoralSymbol"] | {"code"},
    "Candidate": GOVERNED_EDITABLE_FIELDS["Candidate"] | {"cnic"},
    "PollingStation": GOVERNED_EDITABLE_FIELDS["PollingStation"] | {"code"},
}

GOVERNED_REQUIRED_CREATE_FIELDS: dict[str, tuple[str, ...]] = {
    "Election": ("code", "title", "scheduled_start_at", "scheduled_end_at"),
    "Constituency": ("code", "name", "assembly_type", "province"),
    "BlockCode": ("code", "province", "city"),
    "PoliticalParty": ("code", "name"),
    "ElectoralSymbol": ("code", "name", "tts_label", "accessible_description"),
    "Candidate": ("full_name",),
    "PollingStation": ("code", "name", "province", "city"),
}


def json_safe(value: Any) -> Any:
    """Recursively convert Django/Python domain values to JSONField-safe primitives."""
    if isinstance(value, FieldFile):
        return value.name or None
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(v) for v in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "pk"):
        return str(value.pk) if value.pk is not None else None
    return value


_json_safe = json_safe


def _sanitize_staged_filename(original_name: str) -> str:
    leaf = Path(original_name or "upload.bin").name
    cleaned = SAFE_FILENAME_RE.sub("_", leaf).strip("._") or "upload.bin"
    if len(cleaned) <= MAX_STAGED_FILENAME_LEN:
        return cleaned
    suffix = Path(cleaned).suffix[:16]
    stem = cleaned[: MAX_STAGED_FILENAME_LEN - len(suffix)]
    return f"{stem}{suffix}"


def stage_uploaded_file(uploaded_file: UploadedFile) -> dict[str, str]:
    """Persist an UploadedFile in private staging under MEDIA_ROOT/_staged_uploads/ for Maker-Checker review."""
    original_name = Path(getattr(uploaded_file, "name", "") or "upload.bin").name
    safe_name = _sanitize_staged_filename(original_name)
    staged_name = f"{uuid.uuid4().hex}_{safe_name}"
    staged_dir = Path(settings.MEDIA_ROOT) / STAGED_UPLOADS_SUBDIR
    staged_dir.mkdir(parents=True, exist_ok=True)

    pos = uploaded_file.tell() if hasattr(uploaded_file, "tell") else None
    if hasattr(uploaded_file, "seek"):
        uploaded_file.seek(0)
    raw_bytes = uploaded_file.read()
    if pos is not None and hasattr(uploaded_file, "seek"):
        uploaded_file.seek(pos)

    dest = staged_dir / staged_name
    dest.write_bytes(raw_bytes)
    return {
        STAGED_UPLOAD_PATH_KEY: f"{STAGED_UPLOADS_SUBDIR}/{staged_name}",
        "filename": original_name,
    }


def _resolve_staged_upload_file(rel_path: str) -> Path:
    """Resolve a staged upload relative path strictly inside MEDIA_ROOT/_staged_uploads/."""
    staged_root = (Path(settings.MEDIA_ROOT) / STAGED_UPLOADS_SUBDIR).resolve()
    candidate = (Path(settings.MEDIA_ROOT) / rel_path).resolve()
    if not candidate.is_relative_to(staged_root) or candidate == staged_root:
        raise DomainError(
            detail="Invalid staged upload reference.",
            code="INVALID_STAGED_UPLOAD",
        )
    return candidate


def _extract_staged_upload_paths(payload: dict[str, Any] | None) -> list[str]:
    paths: list[str] = []
    if not isinstance(payload, dict):
        return paths
    for value in payload.values():
        if isinstance(value, dict):
            rel = value.get(STAGED_UPLOAD_PATH_KEY)
            if isinstance(rel, str) and rel:
                paths.append(rel)
    return paths


def delete_staged_files(rel_paths: list[str]) -> None:
    """Best-effort cleanup of staged upload temp files after approve/reject/withdraw/error."""
    for rel_path in rel_paths:
        try:
            target = _resolve_staged_upload_file(rel_path)
            target.unlink(missing_ok=True)
        except (DomainError, OSError):
            continue


def _load_and_validate_staged_media(raw_value: dict[str, Any]) -> tuple[str, bytes]:
    rel_path = raw_value.get(STAGED_UPLOAD_PATH_KEY)
    if not isinstance(rel_path, str) or not rel_path:
        raise DomainError(detail="Missing staged upload path.", code="INVALID_STAGED_UPLOAD")
    staged_path = _resolve_staged_upload_file(rel_path)
    if not staged_path.is_file():
        raise PreconditionFailedError(
            detail="Staged upload file is missing or already consumed.",
            code="MISSING_STAGED_UPLOAD",
        )
    filename = Path(str(raw_value.get("filename") or staged_path.name)).name
    data = staged_path.read_bytes()
    content_file = ContentFile(data, name=filename)
    try:
        validate_electoral_media_upload(content_file)
    except DjangoValidationError as exc:
        raise DomainError(
            detail="; ".join(exc.messages),
            code="INVALID_MEDIA_UPLOAD",
        ) from exc
    return filename, data


def _get_target_object(model_cls: type, target_id: Any) -> Any:
    try:
        return model_cls.objects.get(pk=target_id)
    except (model_cls.DoesNotExist, ValueError, TypeError, DjangoValidationError) as exc:
        raise ResourceNotFoundError(
            detail=f"{model_cls.__name__} '{target_id}' was not found.",
        ) from exc


def _parse_iso_datetime(value: Any, *, field_name: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = parse_datetime(value)
        if parsed is None:
            raise DomainError(
                detail=f"Invalid ISO-8601 datetime value for '{field_name}'.",
                code="INVALID_APPROVAL_FIELDS",
            )
    else:
        raise DomainError(
            detail=f"Invalid datetime value for '{field_name}'.",
            code="INVALID_APPROVAL_FIELDS",
        )
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, UTC)
    return parsed


def _assert_allowed_fields(
    *,
    payload: dict[str, Any],
    allowed_fields: set[str],
    request_type: str,
    target_model: str,
) -> None:
    disallowed = sorted(set(payload.keys()) - allowed_fields)
    if disallowed:
        raise DomainError(
            detail=(
                f"Disallowed field(s) for {request_type} on {target_model}: {', '.join(disallowed)}. "
                f"Allowed fields: {', '.join(sorted(allowed_fields))}."
            ),
            code="INVALID_APPROVAL_FIELDS",
            details={
                "request_type": request_type,
                "target_model": target_model,
                "disallowed_fields": disallowed,
                "allowed_fields": sorted(allowed_fields),
            },
        )


def _assert_required_fields(*, payload: dict[str, Any], target_model: str) -> None:
    required = GOVERNED_REQUIRED_CREATE_FIELDS.get(target_model, ())
    missing = [f for f in required if f not in payload or payload[f] in (None, "")]
    if missing:
        raise DomainError(
            detail=f"Missing required field(s) for creating {target_model}: {', '.join(missing)}.",
            code="INVALID_APPROVAL_FIELDS",
            details={"target_model": target_model, "missing_fields": missing},
        )


def _validate_media_payload_values(payload: dict[str, Any], *, allow_staged_uploads: bool) -> None:
    for field in MEDIA_UPLOAD_FIELDS:
        if field not in payload:
            continue
        val = payload[field]
        if val is None or val == "":
            continue
        is_staged_dict = (
            isinstance(val, dict)
            and set(val.keys()) <= {STAGED_UPLOAD_PATH_KEY, "filename"}
            and isinstance(val.get(STAGED_UPLOAD_PATH_KEY), str)
        )
        if is_staged_dict:
            if not allow_staged_uploads:
                raise DomainError(
                    detail=f"Direct staged upload path references are not permitted for '{field}'.",
                    code="INVALID_APPROVAL_FIELDS",
                )
            staged_path = _resolve_staged_upload_file(val[STAGED_UPLOAD_PATH_KEY])
            if not staged_path.is_file():
                raise PreconditionFailedError(
                    detail=f"Staged upload file for '{field}' does not exist.",
                    code="MISSING_STAGED_UPLOAD",
                )
            continue
        raise DomainError(
            detail=f"Field '{field}' must be uploaded via multipart form data or set to null.",
            code="INVALID_APPROVAL_FIELDS",
        )


def _assert_expected_target_model(*, request_type: str, target_model: str, expected: str) -> None:
    if target_model != expected:
        raise DomainError(
            detail=f"{request_type} requests must target '{expected}'.",
            code="INVALID_TARGET_MODEL",
        )


def _resolve_master_allowed_fields(
    *,
    request_type: str,
    target_model: str,
    for_execution: bool,
) -> tuple[set[str], bool]:
    if request_type == ApprovalRequestType.MASTER_UPDATE:
        allowed = GOVERNED_EDITABLE_FIELDS.get(target_model)
        if allowed is None:
            raise DomainError(detail=f"Unsupported target model '{target_model}'.", code="INVALID_TARGET_MODEL")
        return allowed, True

    base_allowed = GOVERNED_CREATABLE_FIELDS.get(target_model)
    if base_allowed is None:
        raise DomainError(detail=f"Unsupported target model '{target_model}'.", code="INVALID_TARGET_MODEL")
    extra = {"_cnic_encrypted", "masked_cnic"} if for_execution and target_model == "Candidate" else set()
    return base_allowed | extra, True


def _resolve_approval_allowed_fields(
    *,
    request_type: str,
    target_model: str,
    for_execution: bool,
) -> tuple[set[str] | None, bool]:
    """Return (allowed_fields, check_media) for an approval request type, or (None, False) if unconstrained."""
    if request_type in {ApprovalRequestType.MASTER_UPDATE, ApprovalRequestType.MASTER_CREATE}:
        return _resolve_master_allowed_fields(
            request_type=request_type,
            target_model=target_model,
            for_execution=for_execution,
        )

    if request_type == ApprovalRequestType.CITIZEN_UPDATE:
        _assert_expected_target_model(request_type=request_type, target_model=target_model, expected="NadraCitizen")
        return CITIZEN_EDITABLE_FIELDS, False

    if request_type == ApprovalRequestType.CITIZEN_CREATE:
        _assert_expected_target_model(request_type=request_type, target_model=target_model, expected="NadraCitizen")
        extra = {"_cnic_encrypted", "masked_cnic"} if for_execution else set()
        return CITIZEN_CREATABLE_FIELDS | extra, False

    if request_type == ApprovalRequestType.ELECTION_TRANSITION:
        _assert_expected_target_model(request_type=request_type, target_model=target_model, expected="Election")
        return {"target_status"}, False

    if request_type in {ApprovalRequestType.MASTER_SOFT_DELETE, ApprovalRequestType.CITIZEN_SOFT_DELETE}:
        if target_model not in GOVERNED_MASTER_MODELS:
            raise DomainError(detail=f"Unsupported soft-delete model '{target_model}'.", code="INVALID_TARGET_MODEL")
        if request_type == ApprovalRequestType.CITIZEN_SOFT_DELETE:
            _assert_expected_target_model(request_type=request_type, target_model=target_model, expected="NadraCitizen")
        return {"is_deleted"}, False

    return None, False


def _validate_approval_payload(
    *,
    request_type: str,
    target_model: str,
    payload: dict[str, Any],
    allow_staged_uploads: bool = False,
    for_execution: bool = False,
) -> None:
    allowed, check_media = _resolve_approval_allowed_fields(
        request_type=request_type,
        target_model=target_model,
        for_execution=for_execution,
    )
    if allowed is None:
        return
    _assert_allowed_fields(
        payload=payload,
        allowed_fields=allowed,
        request_type=request_type,
        target_model=target_model,
    )
    if check_media:
        _validate_media_payload_values(payload, allow_staged_uploads=allow_staged_uploads)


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
    allow_staged_uploads: bool = False,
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
    _validate_approval_payload(
        request_type=request_type,
        target_model=target_model,
        payload=raw_payload,
        allow_staged_uploads=allow_staged_uploads,
        for_execution=False,
    )

    should_sanitize_cnic = request_type == ApprovalRequestType.CITIZEN_CREATE or (
        request_type == ApprovalRequestType.MASTER_CREATE and target_model == "Candidate"
    )
    stored_payload = _sanitize_citizen_payload(raw_payload) if should_sanitize_cnic else json_safe(raw_payload)

    with transaction.atomic():
        req = ChangeApprovalRequest.objects.create(
            request_type=request_type,
            target_model=target_model,
            target_id=str(target_id or ""),
            target_label=(target_label or f"{target_model} {target_id or 'NEW'}")[:255],
            proposed_payload=stored_payload,
            before_snapshot=json_safe(before_snapshot or {}),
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


def _assert_unique_master_identifiers(target_model: str, exec_payload: dict[str, Any]) -> None:
    model_cls = GOVERNED_MASTER_MODELS.get(target_model)
    if model_cls is None:
        return
    raw_code = exec_payload.get("code")
    if isinstance(raw_code, str) and raw_code.strip():
        normalized_code = raw_code.strip().upper()
        if model_cls.all_objects.filter(code__iexact=normalized_code).exists():
            raise ConflictError(
                detail=f"A {target_model} with code '{normalized_code}' already exists.",
                code="DUPLICATE_MASTER_CODE",
            )
    if target_model in {"PoliticalParty", "ElectoralSymbol"}:
        raw_name = exec_payload.get("name")
        if isinstance(raw_name, str) and raw_name.strip():
            cleaned_name = raw_name.strip()
            if model_cls.all_objects.filter(name__iexact=cleaned_name).exists():
                raise ConflictError(
                    detail=f"A {target_model} with name '{cleaned_name}' already exists.",
                    code="DUPLICATE_MASTER_NAME",
                )


def _create_master_instance(
    *,
    target_model: str,
    exec_payload: dict[str, Any],
    actor: AdministrativeUser,
    ip_address: str | None,
    user_agent: str,
) -> Any:
    if target_model == "PoliticalParty":
        return create_political_party(
            actor=actor,
            validated_data=exec_payload,
            ip_address=ip_address,
            user_agent=user_agent,
        )
    if target_model == "ElectoralSymbol":
        return create_electoral_symbol(
            actor=actor,
            validated_data=exec_payload,
            ip_address=ip_address,
            user_agent=user_agent,
        )
    if target_model == "Candidate":
        return create_candidate(
            actor=actor,
            validated_data=exec_payload,
            ip_address=ip_address,
            user_agent=user_agent,
        )
    if target_model == "Constituency":
        return create_constituency(
            actor=actor,
            validated_data=exec_payload,
            ip_address=ip_address,
            user_agent=user_agent,
        )
    if target_model == "BlockCode":
        return create_block_code(
            actor=actor,
            validated_data=exec_payload,
            ip_address=ip_address,
            user_agent=user_agent,
        )
    if target_model == "PollingStation":
        return create_polling_station(
            actor=actor,
            validated_data=exec_payload,
            ip_address=ip_address,
            user_agent=user_agent,
        )
    if target_model == "Election":
        from elections.services import create_election  # noqa: PLC0415

        return create_election(
            actor=actor,
            validated_data=exec_payload,
            ip_address=ip_address,
            user_agent=user_agent,
        )
    raise DomainError(detail=f"Unsupported master creation model '{target_model}'.", code="INVALID_TARGET_MODEL")


def _resolve_optional_fk(value: Any, model_cls: type) -> Any:
    if value in (None, ""):
        return None
    if isinstance(value, model_cls):
        return value
    return _get_target_object(model_cls, value)


def _prepare_master_create_payload(
    *,
    target_model: str,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], list[tuple[str, str, bytes]]]:
    exec_payload = dict(payload)
    if target_model == "Candidate":
        encrypted_cnic = exec_payload.pop("_cnic_encrypted", None)
        exec_payload.pop("masked_cnic", None)
        if encrypted_cnic:
            exec_payload["cnic"] = decrypt_cnic(encrypted_cnic)

    if target_model == "Constituency" and "parent_na_constituency" in exec_payload:
        exec_payload["parent_na_constituency"] = _resolve_optional_fk(
            exec_payload["parent_na_constituency"],
            Constituency,
        )

    if target_model in {"ElectoralSymbol", "Candidate"} and "party" in exec_payload:
        exec_payload["party"] = _resolve_optional_fk(exec_payload["party"], PoliticalParty)

    if target_model == "Election":
        for dt_field in ("scheduled_start_at", "scheduled_end_at"):
            exec_payload[dt_field] = _parse_iso_datetime(exec_payload[dt_field], field_name=dt_field)

    staged_media: list[tuple[str, str, bytes]] = []
    for media_field in MEDIA_UPLOAD_FIELDS:
        raw_media = exec_payload.get(media_field)
        if isinstance(raw_media, dict) and STAGED_UPLOAD_PATH_KEY in raw_media:
            filename, data = _load_and_validate_staged_media(raw_media)
            staged_media.append((media_field, filename, data))
            exec_payload[media_field] = ""

    return exec_payload, staged_media


def _execute_master_create(
    *,
    target_model: str,
    payload: dict[str, Any],
    requested_by: AdministrativeUser,
    actor: AdministrativeUser,
    reason: str,
    ip_address: str | None,
    user_agent: str,
) -> dict[str, Any]:
    _validate_approval_payload(
        request_type=ApprovalRequestType.MASTER_CREATE,
        target_model=target_model,
        payload=payload,
        allow_staged_uploads=True,
        for_execution=True,
    )
    _assert_required_fields(payload=payload, target_model=target_model)

    exec_payload, staged_media = _prepare_master_create_payload(target_model=target_model, payload=payload)
    _assert_unique_master_identifiers(target_model, exec_payload)

    instance = _create_master_instance(
        target_model=target_model,
        exec_payload=exec_payload,
        actor=actor,
        ip_address=ip_address,
        user_agent=user_agent,
    )

    for media_field, filename, data in staged_media:
        getattr(instance, media_field).save(filename, ContentFile(data), save=False)

    instance.created_by = requested_by
    instance.updated_by = actor
    if target_model == "ElectoralSymbol" and instance.symbol_image and not instance.image_path:
        instance.image_path = instance.symbol_image.name
    instance.save()

    record_audit_event(
        action=f"{target_model.upper()}_APPROVED_CREATE",
        resource_type=target_model,
        resource_id=str(instance.pk),
        actor=actor,
        reason=reason,
        ip_address=ip_address,
        user_agent=user_agent,
        metadata={"requested_by_id": str(requested_by.id)},
    )
    result: dict[str, Any] = {"id": str(instance.pk), "model": target_model}
    if hasattr(instance, "code"):
        result["code"] = instance.code
    return result


def _execute_constituency_update(
    *,
    instance: Constituency,
    payload: dict[str, Any],
    actor: AdministrativeUser,
    reason: str,
    ip_address: str | None,
    user_agent: str,
) -> dict[str, Any]:
    exec_payload = dict(payload)
    if "parent_na_constituency" in exec_payload:
        exec_payload["parent_na_constituency"] = _resolve_optional_fk(
            exec_payload["parent_na_constituency"],
            Constituency,
        )
    updated = update_constituency(
        actor=actor,
        constituency=instance,
        validated_data=exec_payload,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    updated.version = (updated.version or 1) + 1
    updated.save(update_fields=["version", "updated_at"])
    record_audit_event(
        action="CONSTITUENCY_APPROVED_UPDATE",
        resource_type="Constituency",
        resource_id=str(updated.id),
        actor=actor,
        reason=reason,
        ip_address=ip_address,
        user_agent=user_agent,
        metadata={"changed_fields": sorted(payload.keys())},
    )
    return {"id": str(updated.id), "code": updated.code}


def _execute_election_update(
    *,
    instance: Election,
    payload: dict[str, Any],
    actor: AdministrativeUser,
    reason: str,
    ip_address: str | None,
    user_agent: str,
) -> dict[str, Any]:
    from elections.services import update_election  # noqa: PLC0415

    exec_payload = dict(payload)
    for dt_field in ("scheduled_start_at", "scheduled_end_at"):
        if dt_field in exec_payload:
            exec_payload[dt_field] = _parse_iso_datetime(exec_payload[dt_field], field_name=dt_field)
    updated = update_election(
        actor=actor,
        election=instance,
        validated_data=exec_payload,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    updated.version = (updated.version or 1) + 1
    updated.save(update_fields=["version", "updated_at"])
    record_audit_event(
        action="ELECTION_APPROVED_UPDATE",
        resource_type="Election",
        resource_id=str(updated.id),
        actor=actor,
        reason=reason,
        ip_address=ip_address,
        user_agent=user_agent,
        metadata={"changed_fields": sorted(payload.keys())},
    )
    return {"id": str(updated.id), "code": updated.code}


def _apply_master_update_fields(instance: Any, payload: dict[str, Any]) -> None:
    for field, raw_value in payload.items():
        if field in MEDIA_UPLOAD_FIELDS:
            if isinstance(raw_value, dict) and STAGED_UPLOAD_PATH_KEY in raw_value:
                filename, data = _load_and_validate_staged_media(raw_value)
                getattr(instance, field).save(filename, ContentFile(data), save=False)
            else:
                setattr(instance, field, "")
            continue
        assigned_value = _resolve_optional_fk(raw_value, PoliticalParty) if field == "party" else raw_value
        setattr(instance, field, assigned_value)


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
    _validate_approval_payload(
        request_type=ApprovalRequestType.MASTER_UPDATE,
        target_model=target_model,
        payload=payload,
        allow_staged_uploads=True,
        for_execution=True,
    )

    if target_model == "NadraCitizen":
        return _execute_citizen_update(
            target_id=target_id,
            payload=payload,
            actor=actor,
            ip_address=ip_address,
            user_agent=user_agent,
        )

    model_cls = GOVERNED_MASTER_MODELS.get(target_model)
    if model_cls is None:
        raise DomainError(detail=f"Unsupported target model '{target_model}'.", code="INVALID_TARGET_MODEL")

    instance = _get_target_object(model_cls, target_id)
    assert_master_record_not_frozen(instance, action_label="update")

    if target_model == "Constituency":
        return _execute_constituency_update(
            instance=instance,
            payload=payload,
            actor=actor,
            reason=reason,
            ip_address=ip_address,
            user_agent=user_agent,
        )

    if target_model == "Election":
        return _execute_election_update(
            instance=instance,
            payload=payload,
            actor=actor,
            reason=reason,
            ip_address=ip_address,
            user_agent=user_agent,
        )

    _apply_master_update_fields(instance, payload)
    instance.updated_by = actor
    if hasattr(instance, "version"):
        instance.version = (instance.version or 1) + 1
    instance.save()
    if (
        target_model == "ElectoralSymbol"
        and instance.symbol_image
        and instance.image_path != instance.symbol_image.name
    ):
        instance.image_path = instance.symbol_image.name
        instance.save(update_fields=["image_path", "updated_at"])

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
    _validate_approval_payload(
        request_type=ApprovalRequestType.CITIZEN_CREATE,
        target_model="NadraCitizen",
        payload=payload,
        for_execution=True,
    )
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
        exec_payload["block_code"] = _get_target_object(BlockCode, block_val)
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
    _validate_approval_payload(
        request_type=ApprovalRequestType.CITIZEN_UPDATE,
        target_model="NadraCitizen",
        payload=payload,
        for_execution=True,
    )
    citizen = _get_target_object(NadraCitizen, target_id)
    exec_payload = dict(payload)

    # Re-enforce election freeze before mutating; permit ONLY deceased-marking per US-005.
    is_deceased_only_update = (
        bool(exec_payload)
        and set(exec_payload.keys()) <= {"is_deceased", "civil_status"}
        and exec_payload.get("is_deceased") is True
    )
    if not is_deceased_only_update:
        assert_master_record_not_frozen(citizen, action_label="update")

    block_val = exec_payload.get("block_code")
    if block_val and not isinstance(block_val, BlockCode):
        target_block = _get_target_object(BlockCode, block_val)
        exec_payload["block_code"] = target_block
    elif isinstance(block_val, BlockCode):
        target_block = block_val
    else:
        target_block = None

    if target_block is not None and target_block.id != citizen.block_code_id:
        assert_master_record_not_frozen(target_block, action_label="reassign citizen to")

    updated_citizen = update_nadra_citizen(
        actor=actor,
        citizen=citizen,
        validated_data=exec_payload,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    return {"citizen_id": str(updated_citizen.id), "civil_status": updated_citizen.civil_status}


def _execute_citizen_soft_delete(
    *,
    target_id: str,
    actor: AdministrativeUser,
    reason: str,
    ip_address: str | None,
    user_agent: str,
) -> dict[str, Any]:
    citizen = _get_target_object(NadraCitizen, target_id)
    assert_master_record_not_frozen(citizen, action_label="soft-delete")
    assert_citizen_soft_deletable(citizen)
    soft_delete_governed_record(
        instance=citizen,
        actor=actor,
        reason=reason,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    return {"deleted_id": str(citizen.id), "model": "NadraCitizen", "is_deleted": True}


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

        election = _get_target_object(Election, req.target_id)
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
        data_import = _get_target_object(DataImport, req.target_id)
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

    if req.request_type == ApprovalRequestType.CITIZEN_SOFT_DELETE:
        return _execute_citizen_soft_delete(
            target_id=req.target_id,
            actor=actor,
            reason=combined_reason,
            ip_address=ip_address,
            user_agent=user_agent,
        )

    if req.request_type == ApprovalRequestType.MASTER_SOFT_DELETE:
        model_cls = GOVERNED_MASTER_MODELS.get(req.target_model)
        if model_cls is None:
            raise DomainError(detail=f"Unsupported soft-delete model '{req.target_model}'.", code="INVALID_TARGET")
        instance = _get_target_object(model_cls, req.target_id)
        soft_delete_governed_record(
            instance=instance,
            actor=actor,
            reason=combined_reason,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return {"deleted_id": str(instance.pk), "model": req.target_model, "is_deleted": True}

    if req.request_type == ApprovalRequestType.MASTER_CREATE:
        return _execute_master_create(
            target_model=req.target_model,
            payload=payload,
            requested_by=req.requested_by,
            actor=actor,
            reason=combined_reason,
            ip_address=ip_address,
            user_agent=user_agent,
        )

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

    staged_paths: list[str] = []
    with transaction.atomic():
        locked = ChangeApprovalRequest.objects.select_for_update().get(id=request_obj.id)
        if locked.status != ApprovalStatus.PENDING:
            raise ConflictError(
                detail=f"Approval request is already '{locked.status}' and cannot be approved.",
                code="APPROVAL_ALREADY_RESOLVED",
            )

        staged_paths = _extract_staged_upload_paths(locked.proposed_payload)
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
        locked.executed_result = json_safe(result)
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
    delete_staged_files(staged_paths)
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

    staged_paths: list[str] = []
    with transaction.atomic():
        locked = ChangeApprovalRequest.objects.select_for_update().get(id=request_obj.id)
        if locked.status != ApprovalStatus.PENDING:
            raise ConflictError(
                detail=f"Approval request is already '{locked.status}'.",
                code="APPROVAL_ALREADY_RESOLVED",
            )
        staged_paths = _extract_staged_upload_paths(locked.proposed_payload)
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
    delete_staged_files(staged_paths)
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
    staged_paths: list[str] = []
    with transaction.atomic():
        locked = ChangeApprovalRequest.objects.select_for_update().get(id=request_obj.id)
        if locked.status != ApprovalStatus.PENDING:
            raise ConflictError(
                detail=f"Approval request is already '{locked.status}' and cannot be withdrawn.",
                code="APPROVAL_ALREADY_RESOLVED",
            )
        staged_paths = _extract_staged_upload_paths(locked.proposed_payload)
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
    delete_staged_files(staged_paths)
    return locked
