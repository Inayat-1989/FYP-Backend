import csv
import hashlib
import io
import re
import uuid
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import AdministrativeUser
from audit.services import record_audit_event
from candidates.models import Candidate, ElectionCandidate, ElectoralSymbol, PoliticalParty
from candidates.services import build_bilingual_candidate_tts
from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency
from core.enums import AssemblyType, CivilStatus, ElectionStatus
from core.exceptions import (
    ConflictError,
    DomainError,
    ElectionFrozenError,
    PreconditionFailedError,
    ResourceNotFoundError,
)
from core.validators import compute_cnic_lookup_hash, normalize_cnic, validate_csv_file_extension
from elections.models import Election
from imports.models import DataImport, DataImportStatus, DataImportType, ImportRowError, ImportStagingRow
from polling.models import (
    ElectionPollingStation,
    PollingStation,
    PollingStationConstituency,
    PollingStationSerialRange,
)
from polling.services import create_serial_range
from voters.models import BlockSerialAssignment, NadraCitizen
from voters.services import sync_block_serial_assignment
from voters.utils import encrypt_cnic
from voting.models import VoterSession

FORMULA_PREFIX_RE = re.compile(r"^[=+@\t\r]|^-\s*[A-Za-z(=+@]")
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

REQUIRED_HEADERS: dict[str, set[str]] = {
    DataImportType.NADRA_CITIZENS: {
        "cnic",
        "full_name",
        "province",
        "city",
        "block_code",
        "serial_number",
        "is_disabled",
        "is_deceased",
    },
    DataImportType.CONSTITUENCIES: {"code", "name", "assembly_type", "province"},
    DataImportType.BLOCK_MAPPINGS: {
        "block_code",
        "na_constituency_code",
        "pa_constituency_code",
        "na_voter_count",
        "pa_voter_count",
    },
    DataImportType.PARTIES: {"code", "name"},
    DataImportType.CANDIDATES: {"constituency_code", "full_name", "symbol_code", "ballot_position"},
    DataImportType.POLLING_STATIONS: {"code", "name", "province", "city"},
    DataImportType.SERIAL_RANGES: {
        "polling_station_code",
        "constituency_code",
        "block_code",
        "serial_start",
        "serial_end",
    },
}

ELECTION_REQUIRED_TYPES = {
    DataImportType.BLOCK_MAPPINGS,
    DataImportType.CANDIDATES,
    DataImportType.SERIAL_RANGES,
}


def _parse_bool(raw: str | None, *, default: bool = False) -> bool:
    if raw is None or raw.strip() == "":
        return default
    cleaned = raw.strip().lower()
    if cleaned in {"1", "true", "yes", "y"}:
        return True
    if cleaned in {"0", "false", "no", "n"}:
        return False
    raise ValueError(f"Invalid boolean value '{raw}'. Use true/false or 1/0.")


def _parse_positive_int(raw: str | None, *, field_name: str, allow_zero: bool = False) -> int:
    if raw is None or raw.strip() == "":
        raise ValueError(f"Field '{field_name}' is required.")
    val = int(raw.strip())
    min_val = 0 if allow_zero else 1
    if val < min_val:
        raise ValueError(f"Field '{field_name}' must be >= {min_val}.")
    return val


def _check_formula_injection(row: dict[str, Any]) -> list[tuple[str, str]]:
    flagged: list[tuple[str, str]] = []
    for key, val in row.items():
        if key is None or val is None:
            continue
        text = str(val).strip()
        if text and FORMULA_PREFIX_RE.match(text):
            flagged.append((key, f"Potential CSV formula injection blocked in field '{key}'."))
    return flagged


def _get_private_imports_root() -> Path:
    return Path(getattr(settings, "PRIVATE_IMPORTS_ROOT", Path(settings.BASE_DIR) / "private_imports"))


def _safe_resolve_under_root(root: Path, rel_path: str) -> Path:
    cleaned = (rel_path or "").strip()
    if not cleaned:
        raise ResourceNotFoundError(
            detail="Stored CSV file path is empty.",
            code="IMPORT_FILE_NOT_FOUND",
            accessible_message="The retained CSV file path is missing.",
        )
    rel = Path(cleaned)
    if rel.is_absolute() or ".." in rel.parts:
        raise DomainError(
            detail="Invalid stored CSV file path (path traversal rejected).",
            code="INVALID_IMPORT_FILE_PATH",
            accessible_message="Invalid CSV file path.",
        )
    resolved_root = root.resolve()
    candidate = (resolved_root / rel).resolve()
    if not candidate.is_relative_to(resolved_root):
        raise DomainError(
            detail="Invalid stored CSV file path (escapes storage root).",
            code="INVALID_IMPORT_FILE_PATH",
            accessible_message="Invalid CSV file path.",
        )
    return candidate


def resolve_stored_import_path(data_import: DataImport) -> Path:
    """Resolve retained CSV path from PRIVATE_IMPORTS_ROOT (with legacy MEDIA_ROOT fallback, blocking traversal)."""
    rel_path = data_import.stored_file_path
    private_candidate = _safe_resolve_under_root(_get_private_imports_root(), rel_path)
    if private_candidate.is_file():
        return private_candidate

    legacy_media_candidate = _safe_resolve_under_root(Path(settings.MEDIA_ROOT), rel_path)
    if legacy_media_candidate.is_file():
        return legacy_media_candidate

    raise ResourceNotFoundError(
        detail=f"Retained CSV file for import '{data_import.id}' was not found on disk.",
        code="IMPORT_FILE_NOT_FOUND",
        accessible_message="The retained CSV file could not be found on the server.",
    )


def _persist_csv_permanently(*, import_type: str, original_filename: str, raw_bytes: bytes) -> tuple[str, str]:
    """Save raw CSV permanently under PRIVATE_IMPORTS_ROOT/imports/ and return (relative_path, sha256)."""
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    safe_name = SAFE_FILENAME_RE.sub("_", Path(original_filename).name)[:100] or "upload.csv"
    rel_dir = Path("imports") / import_type.lower()
    private_root = _get_private_imports_root()
    abs_dir = private_root / rel_dir
    abs_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex[:12]}_{safe_name}"
    rel_path = (rel_dir / stored_name).as_posix()
    (private_root / rel_path).write_bytes(raw_bytes)
    return rel_path, sha256


def upload_and_stage_csv(
    *,
    actor: AdministrativeUser,
    import_type: str,
    original_filename: str,
    raw_bytes: bytes,
    election: Election | None = None,
    notes: str = "",
    async_mode: bool = False,
    ip_address: str | None = None,
    user_agent: str = "",
) -> DataImport:
    """Validate extension, permanently save CSV with SHA-256, and stage+validate rows (US-004..006)."""
    try:
        validate_csv_file_extension(original_filename)
    except DjangoValidationError as exc:
        raise DomainError(
            detail="; ".join(exc.messages),
            code="INVALID_CSV_FILE_EXTENSION",
            accessible_message="Only .csv files are accepted for electoral and citizen imports.",
        ) from exc

    if not raw_bytes or not raw_bytes.strip():
        raise DomainError(
            detail="Uploaded CSV file is empty.",
            code="EMPTY_CSV_FILE",
            accessible_message="The uploaded CSV file is empty.",
        )

    if import_type in ELECTION_REQUIRED_TYPES and election is None:
        raise PreconditionFailedError(
            detail=f"Import type '{import_type}' requires an election UUID.",
            code="ELECTION_REQUIRED_FOR_IMPORT",
            accessible_message="Please select an election before uploading this electoral setup CSV.",
        )
    if election is not None and election.is_configuration_frozen and import_type != DataImportType.NADRA_CITIZENS:
        raise ElectionFrozenError(
            detail=f"Election '{election.code}' is frozen; electoral setup CSV imports are blocked.",
            code="ELECTION_FROZEN",
        )

    stored_rel_path, file_sha256 = _persist_csv_permanently(
        import_type=import_type,
        original_filename=original_filename,
        raw_bytes=raw_bytes,
    )

    with transaction.atomic():
        data_import = DataImport.objects.create(
            import_type=import_type,
            election=election,
            original_filename=Path(original_filename).name,
            stored_file_path=stored_rel_path,
            file_sha256=file_sha256,
            file_size_bytes=len(raw_bytes),
            status=DataImportStatus.UPLOADED,
            notes=notes.strip(),
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="DATA_IMPORT_UPLOADED",
            resource_type="DataImport",
            resource_id=str(data_import.id),
            actor=actor,
            reason=f"Uploaded {import_type} CSV '{data_import.original_filename}' (sha256={file_sha256[:12]}...).",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"import_type": import_type, "file_sha256": file_sha256},
        )
        if async_mode:
            from imports.tasks import validate_data_import_task  # noqa: PLC0415

            transaction.on_commit(lambda: validate_data_import_task.delay(str(data_import.id)))

    if not async_mode:
        data_import = validate_data_import(data_import)
    return data_import


def _check_nadra_block_serial(
    *,
    block_code_val: str,
    block_codes: dict[str, str],
    serial_number: int,
    cnic_hash: str,
    row_number: int,
    seen_block_serials: dict[tuple[str, int], str],
    existing_block_serials: dict[tuple[str, int], str],
) -> list[tuple[str, str, str]]:
    if block_code_val not in block_codes or serial_number < 1 or not cnic_hash:
        return []
    errors: list[tuple[str, str, str]] = []
    bs_key = (block_codes[block_code_val], serial_number)
    prior_csv_cnic = seen_block_serials.get(bs_key)
    if prior_csv_cnic is not None and prior_csv_cnic != cnic_hash:
        errors.append(
            (
                "serial_number",
                "DUPLICATE_BLOCK_SERIAL_IN_CSV",
                f"Duplicate serial number {serial_number} in block '{block_code_val}' at row {row_number}.",
            ),
        )
    else:
        seen_block_serials[bs_key] = cnic_hash

    existing_owner_hash = existing_block_serials.get(bs_key)
    if existing_owner_hash is not None and existing_owner_hash != cnic_hash:
        errors.append(
            (
                "serial_number",
                "DUPLICATE_BLOCK_SERIAL_NUMBER",
                f"Serial number {serial_number} in block '{block_code_val}' is already assigned.",
            ),
        )
    return errors


def _validate_nadra_row(
    cleaned: dict[str, str],
    row_number: int,
    seen_keys: set[str],
    seen_block_serials: dict[tuple[str, int], str],
    existing_block_serials: dict[tuple[str, int], str],
    block_codes: dict[str, str],
) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    errors: list[tuple[str, str, str]] = []
    cnic = ""
    cnic_hash = ""
    try:
        cnic = normalize_cnic(cleaned.get("cnic", ""))
        cnic_hash = compute_cnic_lookup_hash(cnic)
        if cnic_hash in seen_keys:
            errors.append(("cnic", "DUPLICATE_CNIC_IN_CSV", f"Duplicate CNIC detected at row {row_number}."))
        seen_keys.add(cnic_hash)
    except DjangoValidationError as exc:
        errors.append(("cnic", "INVALID_CNIC", "; ".join(exc.messages)))

    errors.extend(
        (req_field, "REQUIRED_FIELD", f"{req_field} is required.")
        for req_field in ("full_name", "province", "city")
        if not cleaned.get(req_field)
    )

    block_code_val = cleaned.get("block_code", "").upper()
    if not block_code_val or block_code_val not in block_codes:
        errors.append(("block_code", "UNKNOWN_BLOCK_CODE", f"Block code '{block_code_val}' does not exist."))

    serial_number = 0
    try:
        serial_number = _parse_positive_int(cleaned.get("serial_number"), field_name="serial_number")
    except ValueError as exc:
        errors.append(("serial_number", "INVALID_INTEGER", str(exc)))

    errors.extend(
        _check_nadra_block_serial(
            block_code_val=block_code_val,
            block_codes=block_codes,
            serial_number=serial_number,
            cnic_hash=cnic_hash,
            row_number=row_number,
            seen_block_serials=seen_block_serials,
            existing_block_serials=existing_block_serials,
        ),
    )

    is_disabled = False
    is_deceased = False
    try:
        is_disabled = _parse_bool(cleaned.get("is_disabled"), default=True)
        is_deceased = _parse_bool(cleaned.get("is_deceased"), default=False)
    except ValueError as exc:
        errors.append(("is_disabled", "INVALID_BOOLEAN", str(exc)))

    civil_status = (cleaned.get("civil_status") or CivilStatus.ACTIVE).upper()
    if civil_status not in set(CivilStatus.values):
        errors.append(("civil_status", "INVALID_CHOICE", f"Invalid civil_status '{civil_status}'."))
    preferred_language = (cleaned.get("preferred_language") or "ur").lower()
    if preferred_language not in {"en", "ur"}:
        errors.append(("preferred_language", "INVALID_CHOICE", "preferred_language must be 'en' or 'ur'."))

    if errors:
        return {}, errors
    return {
        "cnic_encrypted": encrypt_cnic(cnic),
        "cnic_lookup_hash": cnic_hash,
        "cnic_last4": cnic[-4:],
        "full_name": cleaned["full_name"],
        "full_name_ur": cleaned.get("full_name_ur", ""),
        "province": cleaned["province"],
        "city": cleaned["city"],
        "district": cleaned.get("district", ""),
        "block_code_id": block_codes[block_code_val],
        "serial_number": serial_number,
        "is_disabled": is_disabled,
        "is_deceased": is_deceased,
        "civil_status": civil_status,
        "preferred_language": preferred_language,
    }, []


def _validate_constituency_row(
    cleaned: dict[str, str],
    seen_keys: set[str],
) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    errors: list[tuple[str, str, str]] = []
    code = cleaned.get("code", "").upper()
    assembly_type = cleaned.get("assembly_type", "").upper()
    if not code:
        errors.append(("code", "REQUIRED_FIELD", "code is required."))
    elif code in seen_keys:
        errors.append(("code", "DUPLICATE_CODE_IN_CSV", f"Duplicate constituency code '{code}'."))
    seen_keys.add(code)
    if not cleaned.get("name"):
        errors.append(("name", "REQUIRED_FIELD", "name is required."))
    if assembly_type not in set(AssemblyType.values):
        errors.append(("assembly_type", "INVALID_CHOICE", "assembly_type must be NATIONAL or PROVINCIAL."))
    if not cleaned.get("province"):
        errors.append(("province", "REQUIRED_FIELD", "province is required."))
    expected_voters = 0
    try:
        expected_voters = _parse_positive_int(
            cleaned.get("expected_eligible_voters") or "0",
            field_name="expected_eligible_voters",
            allow_zero=True,
        )
    except ValueError as exc:
        errors.append(("expected_eligible_voters", "INVALID_INTEGER", str(exc)))
    if errors:
        return {}, errors
    return {
        "code": code,
        "name": cleaned["name"],
        "name_ur": cleaned.get("name_ur", ""),
        "assembly_type": assembly_type,
        "parent_na_code": cleaned.get("parent_na_code", "").upper(),
        "province": cleaned["province"],
        "district": cleaned.get("district", ""),
        "expected_eligible_voters": expected_voters,
    }, []


def _validate_block_mapping_row(
    cleaned: dict[str, str],
    seen_keys: set[str],
) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    errors: list[tuple[str, str, str]] = []
    block_val = cleaned.get("block_code", "").upper()
    na_code = cleaned.get("na_constituency_code", "").upper()
    pa_code = cleaned.get("pa_constituency_code", "").upper()
    if not block_val:
        errors.append(("block_code", "REQUIRED_FIELD", "block_code is required."))
    elif block_val in seen_keys:
        errors.append(("block_code", "DUPLICATE_BLOCK_IN_CSV", f"Duplicate block_code '{block_val}'."))
    seen_keys.add(block_val)
    if not na_code or not pa_code:
        errors.append(("na_constituency_code", "REQUIRED_FIELD", "Both NA and PA constituency codes are required."))
    na_count = pa_count = 0
    try:
        na_count = _parse_positive_int(cleaned.get("na_voter_count"), field_name="na_voter_count", allow_zero=True)
        pa_count = _parse_positive_int(cleaned.get("pa_voter_count"), field_name="pa_voter_count", allow_zero=True)
    except ValueError as exc:
        errors.append(("na_voter_count", "INVALID_INTEGER", str(exc)))
    if errors:
        return {}, errors
    return {
        "block_code": block_val,
        "province": cleaned.get("province", "") or "Punjab",
        "city": cleaned.get("city", "") or "Lahore",
        "district": cleaned.get("district", ""),
        "area_name": cleaned.get("area_name", ""),
        "na_constituency_code": na_code,
        "pa_constituency_code": pa_code,
        "na_voter_count": na_count,
        "pa_voter_count": pa_count,
    }, []


def _validate_party_row(
    cleaned: dict[str, str],
    seen_keys: set[str],
) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    errors: list[tuple[str, str, str]] = []
    code = cleaned.get("code", "").upper()
    if not code:
        errors.append(("code", "REQUIRED_FIELD", "code is required."))
    elif code in seen_keys:
        errors.append(("code", "DUPLICATE_CODE_IN_CSV", f"Duplicate party code '{code}'."))
    seen_keys.add(code)
    if not cleaned.get("name"):
        errors.append(("name", "REQUIRED_FIELD", "name is required."))
    if errors:
        return {}, errors
    return {
        "code": code,
        "name": cleaned["name"],
        "name_ur": cleaned.get("name_ur", ""),
        "short_name": cleaned.get("short_name", "") or code,
        "symbol_code": cleaned.get("symbol_code", "").upper(),
        "symbol_name": cleaned.get("symbol_name", ""),
        "symbol_name_ur": cleaned.get("symbol_name_ur", ""),
    }, []


def _validate_candidate_row(
    cleaned: dict[str, str],
    election: Election | None,
    seen_keys: set[str],
) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    errors: list[tuple[str, str, str]] = []
    const_code = cleaned.get("constituency_code", "").upper()
    full_name = cleaned.get("full_name", "")
    symbol_code = cleaned.get("symbol_code", "").upper()
    ballot_pos = 0
    try:
        ballot_pos = _parse_positive_int(cleaned.get("ballot_position"), field_name="ballot_position")
    except ValueError as exc:
        errors.append(("ballot_position", "INVALID_INTEGER", str(exc)))
    if not const_code or not full_name or not symbol_code:
        errors.append(("full_name", "REQUIRED_FIELD", "constituency_code, full_name, and symbol_code are required."))
    pos_key = f"{const_code}:{ballot_pos}"
    if pos_key in seen_keys:
        errors.append(("ballot_position", "DUPLICATE_BALLOT_POSITION", f"Duplicate ballot position {pos_key}."))
    seen_keys.add(pos_key)
    if election and not ElectionConstituency.objects.filter(
        election=election,
        constituency__code__iexact=const_code,
    ).exists():
        errors.append(("constituency_code", "UNKNOWN_ELECTION_CONSTITUENCY", f"'{const_code}' not in election."))
    if errors:
        return {}, errors
    return {
        "constituency_code": const_code,
        "full_name": full_name,
        "full_name_ur": cleaned.get("full_name_ur", ""),
        "party_code": cleaned.get("party_code", "").upper(),
        "symbol_code": symbol_code,
        "symbol_name": cleaned.get("symbol_name", "") or symbol_code.title(),
        "symbol_name_ur": cleaned.get("symbol_name_ur", ""),
        "ballot_position": ballot_pos,
    }, []


def _validate_polling_station_row(
    cleaned: dict[str, str],
    seen_keys: set[str],
) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    errors: list[tuple[str, str, str]] = []
    code = cleaned.get("code", "").upper()
    if not code or not cleaned.get("name") or not cleaned.get("province") or not cleaned.get("city"):
        errors.append(("code", "REQUIRED_FIELD", "code, name, province, and city are required."))
    if code in seen_keys:
        errors.append(("code", "DUPLICATE_CODE_IN_CSV", f"Duplicate polling station code '{code}'."))
    seen_keys.add(code)
    booth_count = 1
    is_accessible_venue = True
    try:
        booth_count = _parse_positive_int(cleaned.get("booth_count") or "1", field_name="booth_count")
    except ValueError as exc:
        errors.append(("booth_count", "INVALID_INTEGER", str(exc)))
    try:
        is_accessible_venue = _parse_bool(cleaned.get("is_accessible_venue"), default=True)
    except ValueError as exc:
        errors.append(("is_accessible_venue", "INVALID_BOOLEAN", str(exc)))
    if errors:
        return {}, errors
    return {
        "code": code,
        "name": cleaned["name"],
        "name_ur": cleaned.get("name_ur", ""),
        "province": cleaned["province"],
        "city": cleaned["city"],
        "address": cleaned.get("address", ""),
        "is_accessible_venue": is_accessible_venue,
        "booth_count": booth_count,
        "constituency_code": cleaned.get("constituency_code", "").upper(),
    }, []


def _validate_serial_range_row(cleaned: dict[str, str]) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    errors: list[tuple[str, str, str]] = []
    ps_code = cleaned.get("polling_station_code", "").upper()
    const_code = cleaned.get("constituency_code", "").upper()
    block_val = cleaned.get("block_code", "").upper()
    serial_start = serial_end = 0
    try:
        serial_start = _parse_positive_int(cleaned.get("serial_start"), field_name="serial_start")
        serial_end = _parse_positive_int(cleaned.get("serial_end"), field_name="serial_end")
        if serial_end < serial_start:
            errors.append(("serial_end", "INVALID_RANGE", "serial_end must be >= serial_start."))
    except ValueError as exc:
        errors.append(("serial_start", "INVALID_INTEGER", str(exc)))
    if not ps_code or not const_code or not block_val:
        errors.append(
            ("polling_station_code", "REQUIRED_FIELD", "polling_station_code, constituency_code, block_code required."),
        )
    if errors:
        return {}, errors
    return {
        "polling_station_code": ps_code,
        "constituency_code": const_code,
        "block_code": block_val,
        "serial_start": serial_start,
        "serial_end": serial_end,
    }, []


def _validate_single_row(
    *,
    import_type: str,
    election: Election | None,
    row_number: int,
    raw_row: dict[str, str],
    seen_keys: set[str],
    seen_block_serials: dict[tuple[str, int], str],
    existing_block_serials: dict[tuple[str, int], str],
    block_codes_by_code: dict[str, str],
) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    inj_errors = [(f, "CSV_FORMULA_INJECTION", m) for f, m in _check_formula_injection(raw_row)]
    if inj_errors:
        return {}, inj_errors

    cleaned = {k.strip().lower(): (v.strip() if isinstance(v, str) else "") for k, v in raw_row.items() if k}
    validators = {
        DataImportType.NADRA_CITIZENS: lambda: _validate_nadra_row(
            cleaned,
            row_number,
            seen_keys,
            seen_block_serials,
            existing_block_serials,
            block_codes_by_code,
        ),
        DataImportType.CONSTITUENCIES: lambda: _validate_constituency_row(cleaned, seen_keys),
        DataImportType.BLOCK_MAPPINGS: lambda: _validate_block_mapping_row(cleaned, seen_keys),
        DataImportType.PARTIES: lambda: _validate_party_row(cleaned, seen_keys),
        DataImportType.CANDIDATES: lambda: _validate_candidate_row(cleaned, election, seen_keys),
        DataImportType.POLLING_STATIONS: lambda: _validate_polling_station_row(cleaned, seen_keys),
        DataImportType.SERIAL_RANGES: lambda: _validate_serial_range_row(cleaned),
    }
    handler = validators.get(import_type)
    if handler is None:
        return {}, [("import_type", "UNSUPPORTED_IMPORT_TYPE", f"Unsupported import_type '{import_type}'.")]
    return handler()


def _fail_import(data_import: DataImport, *, field: str, code: str, message: str) -> DataImport:
    with transaction.atomic():
        ImportRowError.objects.filter(data_import=data_import).delete()
        ImportStagingRow.objects.filter(data_import=data_import).delete()
        ImportRowError.objects.create(
            data_import=data_import,
            row_number=0,
            field_name=field,
            error_code=code,
            message=message,
        )
        data_import.status = DataImportStatus.FAILED
        data_import.total_rows = 0
        data_import.valid_rows = 0
        data_import.error_rows = 1
        data_import.save(update_fields=["status", "total_rows", "valid_rows", "error_rows", "updated_at"])
    return data_import


def validate_data_import(data_import: DataImport) -> DataImport:
    """Parse stored CSV file, validate headers & rows into ImportStagingRow + ImportRowError."""
    abs_path = resolve_stored_import_path(data_import)
    try:
        text = abs_path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        return _fail_import(
            data_import,
            field="file",
            code="INVALID_UTF8_ENCODING",
            message="CSV file must be UTF-8 encoded.",
        )

    reader = csv.DictReader(io.StringIO(text))
    headers = {h.strip().lower() for h in (reader.fieldnames or []) if h}
    missing = sorted(REQUIRED_HEADERS.get(data_import.import_type, set()) - headers)
    if missing:
        return _fail_import(
            data_import,
            field="headers",
            code="MISSING_REQUIRED_HEADERS",
            message=f"Missing required CSV headers: {', '.join(missing)}.",
        )

    block_codes_by_code = {b.code.upper(): str(b.id) for b in BlockCode.objects.all()}
    existing_block_serials: dict[tuple[str, int], str] = {}
    if data_import.import_type == DataImportType.NADRA_CITIZENS:
        for b_id, s_num, c_hash in BlockSerialAssignment.objects.values_list(
            "block_code_id",
            "serial_number",
            "citizen__cnic_lookup_hash",
        ):
            existing_block_serials[(str(b_id), s_num)] = c_hash
        for b_id, s_num, c_hash in NadraCitizen.objects.values_list(
            "block_code_id",
            "serial_number",
            "cnic_lookup_hash",
        ):
            existing_block_serials.setdefault((str(b_id), s_num), c_hash)
    seen_keys: set[str] = set()
    seen_block_serials: dict[tuple[str, int], str] = {}
    staging_objs: list[ImportStagingRow] = []
    error_objs: list[ImportRowError] = []
    total = valid = invalid = 0

    for idx, raw_row in enumerate(reader, start=2):
        if not any((v or "").strip() for v in raw_row.values() if v is not None):
            continue
        total += 1
        normalized, row_errors = _validate_single_row(
            import_type=data_import.import_type,
            election=data_import.election,
            row_number=idx,
            raw_row=raw_row,
            seen_keys=seen_keys,
            seen_block_serials=seen_block_serials,
            existing_block_serials=existing_block_serials,
            block_codes_by_code=block_codes_by_code,
        )
        safe_raw = {
            k: ("***MASKED***" if k and k.strip().lower() == "cnic" else v)
            for k, v in raw_row.items()
            if k
        }
        staging_objs.append(
            ImportStagingRow(
                data_import=data_import,
                row_number=idx,
                raw_payload=safe_raw,
                normalized_payload=normalized if not row_errors else {},
                is_valid=not row_errors,
            ),
        )
        if row_errors:
            invalid += 1
            error_objs.extend(
                ImportRowError(data_import=data_import, row_number=idx, field_name=f, error_code=c, message=m)
                for f, c, m in row_errors
            )
        else:
            valid += 1

    if total == 0:
        return _fail_import(
            data_import,
            field="file",
            code="NO_DATA_ROWS",
            message="CSV file contains headers but zero data rows.",
        )

    with transaction.atomic():
        ImportRowError.objects.filter(data_import=data_import).delete()
        ImportStagingRow.objects.filter(data_import=data_import).delete()
        ImportStagingRow.objects.bulk_create(staging_objs)
        ImportRowError.objects.bulk_create(error_objs)
        data_import.total_rows = total
        data_import.valid_rows = valid
        data_import.error_rows = invalid
        data_import.status = DataImportStatus.VALIDATED if invalid == 0 else DataImportStatus.FAILED
        data_import.save(update_fields=["status", "total_rows", "valid_rows", "error_rows", "updated_at"])
    return data_import


def _get_sealed_election_codes_for_block(block_code_id: Any) -> list[str]:
    """Return election codes of any active SCHEDULED or OPEN elections mapped to this block code."""
    return sorted(
        ElectionBlockMapping.objects.filter(
            block_code_id=block_code_id,
            election__is_deleted=False,
            election__status__in=[ElectionStatus.SCHEDULED, ElectionStatus.OPEN],
        )
        .values_list("election__code", flat=True)
        .distinct(),
    )


def _assert_new_nadra_citizen_allowed_in_block(*, target_block_id: Any, payload: dict[str, Any]) -> None:
    sealed_codes = _get_sealed_election_codes_for_block(target_block_id)
    if sealed_codes and payload["is_disabled"] and not payload["is_deceased"]:
        codes_str = ", ".join(sealed_codes[:5])
        en_msg = (
            f"Cannot add a new eligible disabled citizen into a sealed election block ({codes_str}). "
            "The eligible voter snapshot is frozen until the election closes."
        )
        ur_msg = (
            f"مقفل الیکشن بلاک ({codes_str}) میں نیا اہل معذور شہری شامل نہیں کیا جا سکتا۔ "
            "الیکشن بند ہونے تک اہل ووٹرز کا ریکارڈ منجمد ہے۔"
        )
        raise ConflictError(
            detail=(
                f"Block is mapped to sealed/open election(s) [{codes_str}]; "
                "cannot add a new eligible disabled citizen via NADRA CSV promotion."
            ),
            code="ELECTION_SEALED_BLOCK_FROZEN",
            accessible_message=en_msg,
            details={
                "sealed_elections": sealed_codes,
                "accessible_message_en": en_msg,
                "accessible_message_ur": ur_msg,
            },
        )


def _assert_existing_nadra_citizen_mutation_allowed(
    *,
    existing: NadraCitizen,
    payload: dict[str, Any],
) -> None:
    target_block_id = payload["block_code_id"]
    current_sealed = _get_sealed_election_codes_for_block(existing.block_code_id)
    block_changed = str(existing.block_code_id) != str(target_block_id)
    target_sealed = _get_sealed_election_codes_for_block(target_block_id) if block_changed else current_sealed
    sealed_codes = sorted(set(current_sealed) | set(target_sealed))
    if not sealed_codes:
        return

    flipping_disabled_true = not existing.is_disabled and payload["is_disabled"]
    reviving_deceased = existing.is_deceased and not payload["is_deceased"]
    reactivating_suspended = (
        existing.civil_status != CivilStatus.ACTIVE
        and payload["civil_status"] == CivilStatus.ACTIVE
        and payload["is_disabled"]
        and not payload["is_deceased"]
    )
    if block_changed or flipping_disabled_true or reviving_deceased or reactivating_suspended:
        codes_str = ", ".join(sealed_codes[:5])
        en_msg = (
            f"Cannot modify citizen eligibility or block assignment in sealed election(s) ({codes_str}). "
            "Only marking an existing citizen deceased or suspended is permitted while polls are sealed or open."
        )
        ur_msg = (
            f"مقفل یا جاری الیکشن ({codes_str}) کے دوران شہری کی اہلیت یا بلاک کوڈ تبدیل نہیں کیا جا سکتا۔ "
            "اس دوران صرف موجودہ شہری کو وفات شدہ یا معطل قرار دینے کی اجازت ہے۔"
        )
        raise ConflictError(
            detail=(
                f"Citizen '{existing.masked_cnic}' is bound to sealed/open election(s) [{codes_str}]; "
                "changing block_code, enabling disability eligibility, or reviving a deceased/suspended "
                "citizen during a sealed election is forbidden to preserve 4-way voter conservation."
            ),
            code="ELECTION_SEALED_BLOCK_FROZEN",
            accessible_message=en_msg,
            details={
                "sealed_elections": sealed_codes,
                "accessible_message_en": en_msg,
                "accessible_message_ur": ur_msg,
            },
        )


def _promote_nadra_row(*, payload: dict[str, Any], actor: AdministrativeUser) -> None:
    existing = NadraCitizen.objects.filter(cnic_lookup_hash=payload["cnic_lookup_hash"]).first()
    if existing is None:
        _assert_new_nadra_citizen_allowed_in_block(target_block_id=payload["block_code_id"], payload=payload)
        citizen = NadraCitizen.objects.create(**payload, created_by=actor, updated_by=actor)
        sync_block_serial_assignment(citizen=citizen, actor=actor)
        return

    _assert_existing_nadra_citizen_mutation_allowed(existing=existing, payload=payload)

    for attr in (
        "full_name",
        "full_name_ur",
        "civil_status",
        "is_disabled",
        "is_deceased",
        "province",
        "city",
        "district",
        "block_code_id",
        "serial_number",
        "preferred_language",
    ):
        setattr(existing, attr, payload[attr])
    existing.updated_by = actor
    existing.save()
    sync_block_serial_assignment(citizen=existing, actor=actor)

    if not existing.is_eligible_for_mvp_voting:
        now = timezone.now()
        VoterSession.objects.filter(voter__citizen=existing, revoked_at__isnull=True).update(
            revoked_at=now,
            revocation_reason="Citizen marked deceased or ineligible during NADRA CSV re-upload.",
            updated_at=now,
        )


def _promote_constituency_row(locked: DataImport, p: dict[str, Any], actor: AdministrativeUser) -> None:
    parent_na = (
        Constituency.objects.filter(code__iexact=p["parent_na_code"]).first()
        if p.get("parent_na_code")
        else None
    )
    const_defaults = {
        "name": p["name"],
        "name_ur": p["name_ur"],
        "assembly_type": p["assembly_type"],
        "parent_na_constituency": parent_na,
        "province": p["province"],
        "district": p["district"],
        "updated_by": actor,
    }
    const, _ = Constituency.objects.update_or_create(
        code=p["code"],
        defaults=const_defaults,
        create_defaults={**const_defaults, "created_by": actor},
    )
    if locked.election is not None:
        ec_defaults = {
            "assembly_type": const.assembly_type,
            "expected_eligible_voters": p["expected_eligible_voters"],
            "updated_by": actor,
        }
        ElectionConstituency.objects.update_or_create(
            election=locked.election,
            constituency=const,
            defaults=ec_defaults,
            create_defaults={**ec_defaults, "created_by": actor},
        )


def _promote_block_mapping_row(
    locked: DataImport,
    row: ImportStagingRow,
    p: dict[str, Any],
    actor: AdministrativeUser,
) -> None:
    block, _ = BlockCode.objects.get_or_create(
        code=p["block_code"],
        defaults={
            "province": p["province"],
            "city": p["city"],
            "district": p["district"],
            "area_name": p["area_name"],
            "created_by": actor,
            "updated_by": actor,
        },
    )
    ec_na = ElectionConstituency.objects.filter(
        election=locked.election,
        constituency__code__iexact=p["na_constituency_code"],
    ).first()
    ec_pa = ElectionConstituency.objects.filter(
        election=locked.election,
        constituency__code__iexact=p["pa_constituency_code"],
    ).first()
    if ec_na is None or ec_pa is None:
        raise PreconditionFailedError(
            detail=f"Row {row.row_number}: NA or PA constituency not assigned to election.",
            code="MISSING_ELECTION_CONSTITUENCY",
        )
    mapping_defaults = {
        "na_election_constituency": ec_na,
        "pa_election_constituency": ec_pa,
        "na_voter_count": p["na_voter_count"],
        "pa_voter_count": p["pa_voter_count"],
        "updated_by": actor,
    }
    ElectionBlockMapping.objects.update_or_create(
        election=locked.election,
        block_code=block,
        defaults=mapping_defaults,
        create_defaults={**mapping_defaults, "created_by": actor},
    )


def _promote_party_row(p: dict[str, Any], actor: AdministrativeUser) -> None:
    party_defaults = {
        "name": p["name"],
        "name_ur": p["name_ur"],
        "short_name": p["short_name"],
        "updated_by": actor,
    }
    party, _ = PoliticalParty.objects.update_or_create(
        code=p["code"],
        defaults=party_defaults,
        create_defaults={**party_defaults, "created_by": actor},
    )
    if p.get("symbol_code"):
        sym_name = p.get("symbol_name") or p["symbol_code"].title()
        symbol_defaults = {
            "name": sym_name,
            "name_ur": p.get("symbol_name_ur", ""),
            "party": party,
            "tts_label": sym_name,
            "tts_label_ur": p.get("symbol_name_ur", ""),
            "accessible_description": f"Electoral symbol {sym_name} for {party.name}.",
            "updated_by": actor,
        }
        ElectoralSymbol.objects.update_or_create(
            code=p["symbol_code"],
            defaults=symbol_defaults,
            create_defaults={**symbol_defaults, "created_by": actor},
        )


def _promote_candidate_row(locked: DataImport, p: dict[str, Any], actor: AdministrativeUser) -> None:
    ec = ElectionConstituency.objects.select_related("constituency").get(
        election=locked.election,
        constituency__code__iexact=p["constituency_code"],
    )
    party = PoliticalParty.objects.filter(code__iexact=p["party_code"]).first() if p.get("party_code") else None
    symbol, _ = ElectoralSymbol.objects.get_or_create(
        code=p["symbol_code"],
        defaults={
            "name": p["symbol_name"],
            "name_ur": p["symbol_name_ur"],
            "party": party,
            "tts_label": p["symbol_name"],
            "tts_label_ur": p["symbol_name_ur"],
            "accessible_description": f"Ballot symbol {p['symbol_name']}.",
            "created_by": actor,
            "updated_by": actor,
        },
    )
    cand, _ = Candidate.objects.get_or_create(
        full_name=p["full_name"],
        defaults={"full_name_ur": p["full_name_ur"], "party": party, "created_by": actor, "updated_by": actor},
    )
    tts = build_bilingual_candidate_tts(
        ballot_position=p["ballot_position"],
        candidate=cand,
        party=party,
        symbol=symbol,
    )
    ec_candidate_defaults = {
        "election": locked.election,
        "candidate": cand,
        "party": party,
        "symbol": symbol,
        **tts,
        "updated_by": actor,
    }
    ElectionCandidate.objects.update_or_create(
        election_constituency=ec,
        ballot_position=p["ballot_position"],
        defaults=ec_candidate_defaults,
        create_defaults={**ec_candidate_defaults, "created_by": actor},
    )


def _promote_polling_station_row(locked: DataImport, p: dict[str, Any], actor: AdministrativeUser) -> None:
    ps_defaults = {
        "name": p["name"],
        "name_ur": p["name_ur"],
        "province": p["province"],
        "city": p["city"],
        "address": p["address"],
        "is_accessible_venue": p.get("is_accessible_venue", True),
        "updated_by": actor,
    }
    ps, _ = PollingStation.objects.update_or_create(
        code=p["code"],
        defaults=ps_defaults,
        create_defaults={**ps_defaults, "created_by": actor},
    )
    if locked.election is None:
        return
    eps_defaults = {"booth_count": p["booth_count"], "updated_by": actor}
    eps, _ = ElectionPollingStation.objects.update_or_create(
        election=locked.election,
        polling_station=ps,
        defaults=eps_defaults,
        create_defaults={**eps_defaults, "created_by": actor},
    )
    if p.get("constituency_code"):
        ec = ElectionConstituency.objects.filter(
            election=locked.election,
            constituency__code__iexact=p["constituency_code"],
        ).first()
        if ec is not None:
            PollingStationConstituency.objects.get_or_create(
                election_polling_station=eps,
                election_constituency=ec,
                defaults={"created_by": actor, "updated_by": actor},
            )


def _promote_serial_range_row(
    locked: DataImport,
    row: ImportStagingRow,
    p: dict[str, Any],
    actor: AdministrativeUser,
    ip_address: str | None,
    user_agent: str,
) -> None:
    psc = PollingStationConstituency.objects.filter(
        election_polling_station__election=locked.election,
        election_polling_station__polling_station__code__iexact=p["polling_station_code"],
        election_constituency__constituency__code__iexact=p["constituency_code"],
    ).first()
    block = BlockCode.objects.filter(code__iexact=p["block_code"]).first()
    if psc is None or block is None:
        raise PreconditionFailedError(
            detail=f"Row {row.row_number}: PollingStationConstituency or BlockCode not found.",
            code="MISSING_POLLING_OR_BLOCK",
        )
    if not PollingStationSerialRange.objects.filter(
        election=locked.election,
        polling_station_constituency=psc,
        block_code=block,
        serial_start=p["serial_start"],
        serial_end=p["serial_end"],
    ).exists():
        create_serial_range(
            actor=actor,
            validated_data={
                "polling_station_constituency": psc,
                "block_code": block,
                "serial_start": p["serial_start"],
                "serial_end": p["serial_end"],
            },
            ip_address=ip_address,
            user_agent=user_agent,
        )


def _promote_single_row(
    *,
    locked: DataImport,
    row: ImportStagingRow,
    actor: AdministrativeUser,
    ip_address: str | None,
    user_agent: str,
) -> None:
    p = row.normalized_payload
    promoters = {
        DataImportType.NADRA_CITIZENS: lambda: _promote_nadra_row(payload=p, actor=actor),
        DataImportType.CONSTITUENCIES: lambda: _promote_constituency_row(locked, p, actor),
        DataImportType.BLOCK_MAPPINGS: lambda: _promote_block_mapping_row(locked, row, p, actor),
        DataImportType.PARTIES: lambda: _promote_party_row(p, actor),
        DataImportType.CANDIDATES: lambda: _promote_candidate_row(locked, p, actor),
        DataImportType.POLLING_STATIONS: lambda: _promote_polling_station_row(locked, p, actor),
        DataImportType.SERIAL_RANGES: lambda: _promote_serial_range_row(locked, row, p, actor, ip_address, user_agent),
    }
    handler = promoters.get(locked.import_type)
    if handler is not None:
        handler()


def promote_data_import(
    *,
    data_import: DataImport,
    actor: AdministrativeUser,
    ip_address: str | None = None,
    user_agent: str = "",
) -> DataImport:
    """Atomically promote all validated staging rows into production electoral/NADRA tables."""
    with transaction.atomic():
        locked = DataImport.objects.select_for_update(of=("self",)).select_related("election").get(id=data_import.id)
        if locked.status == DataImportStatus.PROMOTED:
            raise PreconditionFailedError(
                detail="This CSV import has already been promoted.",
                code="IMPORT_ALREADY_PROMOTED",
            )
        if locked.status != DataImportStatus.VALIDATED or locked.error_rows > 0:
            raise PreconditionFailedError(
                detail="Cannot promote a CSV import with validation errors. Fix and re-upload first.",
                code="IMPORT_HAS_VALIDATION_ERRORS",
                details={"error_rows": locked.error_rows, "status": locked.status},
            )
        if (
            locked.election
            and locked.election.is_configuration_frozen
            and locked.import_type != DataImportType.NADRA_CITIZENS
        ):
            raise ElectionFrozenError(
                detail=f"Election '{locked.election.code}' is frozen and can no longer receive setup imports.",
            )

        rows = list(ImportStagingRow.objects.filter(data_import=locked, is_valid=True).order_by("row_number"))
        for row in rows:
            _promote_single_row(
                locked=locked,
                row=row,
                actor=actor,
                ip_address=ip_address,
                user_agent=user_agent,
            )

        promoted = len(rows)
        locked.status = DataImportStatus.PROMOTED
        locked.promoted_rows = promoted
        locked.promoted_at = timezone.now()
        locked.updated_by = actor
        locked.save(update_fields=["status", "promoted_rows", "promoted_at", "updated_by", "updated_at"])

        record_audit_event(
            action="DATA_IMPORT_PROMOTED",
            resource_type="DataImport",
            resource_id=str(locked.id),
            actor=actor,
            reason=f"Promoted {promoted} rows from {locked.import_type} CSV '{locked.original_filename}'.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"promoted_rows": promoted, "import_type": locked.import_type},
        )
        return locked
