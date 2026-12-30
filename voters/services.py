import secrets
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.authentication import hash_session_token
from accounts.models import AdministrativeUser
from audit.services import record_audit_event
from constituencies.models import ElectionBlockMapping
from core.enums import AssemblyType, AuthMethod, BiometricProvider, CivilStatus
from core.exceptions import (
    AuthenticationError,
    BiometricVerificationError,
    ConflictError,
    DomainError,
    PreconditionFailedError,
    VoterIneligibleError,
)
from core.validators import compute_cnic_lookup_hash, normalize_cnic
from elections.models import Election
from elections.selectors import get_active_open_election
from polling.selectors import resolve_polling_station_for_serial
from voters.biometrics import (
    build_webauthn_authentication_options,
    build_webauthn_registration_options,
    verify_biometric_authentication,
    verify_biometric_registration,
)
from voters.models import (
    BiometricCredential,
    BlockSerialAssignment,
    NadraCitizen,
    Voter,
    VoterPollingAssignment,
    VoterStatus,
    WebAuthnChallenge,
    WebAuthnChallengePurpose,
)
from voters.selectors import get_citizen_by_raw_cnic
from voters.utils import encrypt_cnic
from voting.models import VoterSession, VotingParticipation


def assert_voter_not_both_votes_cast(*, election: Election, citizen: NadraCitizen) -> None:
    """Block voter login/access with 409 BOTH_VOTES_ALREADY_CAST once both NA & PA votes are cast (EVOT-66)."""
    voter = Voter.objects.filter(election=election, citizen=citizen).first()
    if voter is None:
        return
    cast_assemblies = set(
        VotingParticipation.objects.filter(election=election, voter=voter).values_list("assembly_type", flat=True),
    )
    if AssemblyType.NATIONAL in cast_assemblies and AssemblyType.PROVINCIAL in cast_assemblies:
        en_msg = "You have already cast both your National Assembly and Provincial Assembly votes for this election."
        ur_msg = "آپ اس الیکشن میں قومی اور صوبائی اسمبلی دونوں کے ووٹ پہلے ہی کاسٹ کر چکے ہیں۔"
        raise ConflictError(
            detail=f"Voter has already cast both NA and PA ballots in election '{election.code}'.",
            code="BOTH_VOTES_ALREADY_CAST",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        )


def assert_citizen_eligible_for_voting(citizen: NadraCitizen) -> None:
    """Enforce MVP eligibility: living, disabled/visually impaired, and ACTIVE civil status (DEC-002/005)."""
    if citizen.is_deceased:
        raise VoterIneligibleError(
            detail="Deceased citizens are strictly blocked from biometric login and voting.",
            code="CITIZEN_DECEASED",
            accessible_message="This national identity record is marked deceased and cannot vote.",
            details={
                "accessible_message_en": "This national identity record is marked deceased and cannot vote.",
                "accessible_message_ur": "یہ شناختی کارڈ ریکارڈ وفات شدہ کے طور پر درج ہے، اس لیے لاگ ان ممکن نہیں۔",
            },
        )
    if not citizen.is_disabled:
        en_msg = "You are not registered as a disabled or visually impaired voter and cannot log in."
        ur_msg = (
            "معذرت، آپ کا شناختی کارڈ بصارت سے محروم یا معذور ووٹر کے طور پر درج نہیں ہے، "
            "اس لیے آپ لاگ ان نہیں کر سکتے۔"
        )
        raise VoterIneligibleError(
            detail="Core MVP voting is restricted to registered disabled / visually impaired citizens.",
            code="CITIZEN_NOT_DISABLED_MVP",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        )
    if citizen.civil_status != CivilStatus.ACTIVE:
        en_msg = "Your civil registry status is not active. Please contact an election official."
        ur_msg = "آپ کا شناختی ریکارڈ فعال نہیں ہے۔ براہ کرم الیکشن افسر سے رابطہ کریں۔"
        raise VoterIneligibleError(
            detail=f"Citizen civil status '{citizen.civil_status}' is not ACTIVE.",
            code="CITIZEN_CIVIL_STATUS_INACTIVE",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        )


def sync_block_serial_assignment(
    *,
    citizen: NadraCitizen,
    actor: AdministrativeUser | None,
) -> BlockSerialAssignment:
    """Atomically reserve (block_code, serial_number) -> citizen, rejecting duplicate per-block serials (EVOT-90)."""
    conflict = (
        BlockSerialAssignment.objects.select_for_update()
        .select_related("block_code", "citizen")
        .filter(block_code=citizen.block_code, serial_number=citizen.serial_number)
        .exclude(citizen=citizen)
        .first()
    )
    if conflict is not None:
        block_label = conflict.block_code.code
        en_msg = (
            f"Serial number {citizen.serial_number} is already assigned in block {block_label}. "
            "Please enter a different serial number."
        )
        ur_msg = (
            f"بلاک {block_label} میں سیریل نمبر {citizen.serial_number} پہلے ہی کسی اور شہری کو تفویض ہے۔ "
            "براہ کرم کوئی اور سیریل نمبر درج کریں۔"
        )
        raise ConflictError(
            detail=(
                f"Serial number {citizen.serial_number} is already assigned in block '{block_label}' "
                f"to citizen '{conflict.citizen.masked_cnic}'."
            ),
            code="DUPLICATE_BLOCK_SERIAL_NUMBER",
            accessible_message=en_msg,
            details={
                "field": "serial_number",
                "block_code": block_label,
                "serial_number": citizen.serial_number,
                "accessible_message_en": en_msg,
                "accessible_message_ur": ur_msg,
            },
        )

    existing_for_citizen = BlockSerialAssignment.all_objects.select_for_update().filter(citizen=citizen).first()
    try:
        if existing_for_citizen is None:
            assignment = BlockSerialAssignment.objects.create(
                block_code=citizen.block_code,
                serial_number=citizen.serial_number,
                citizen=citizen,
                created_by=actor,
                updated_by=actor,
            )
        else:
            needs_update = (
                existing_for_citizen.block_code_id != citizen.block_code_id
                or existing_for_citizen.serial_number != citizen.serial_number
                or existing_for_citizen.is_deleted
            )
            if needs_update:
                existing_for_citizen.block_code = citizen.block_code
                existing_for_citizen.serial_number = citizen.serial_number
                existing_for_citizen.is_deleted = False
                existing_for_citizen.deleted_at = None
                existing_for_citizen.deleted_by = None
                existing_for_citizen.deletion_reason = ""
                existing_for_citizen.updated_by = actor
                existing_for_citizen.version = (existing_for_citizen.version or 1) + 1
                existing_for_citizen.save(
                    update_fields=[
                        "block_code",
                        "serial_number",
                        "is_deleted",
                        "deleted_at",
                        "deleted_by",
                        "deletion_reason",
                        "updated_by",
                        "version",
                        "updated_at",
                    ],
                )
            assignment = existing_for_citizen
    except IntegrityError as exc:
        block_label = citizen.block_code.code
        en_msg = f"Serial number {citizen.serial_number} is already assigned in block {block_label}."
        ur_msg = f"بلاک {block_label} میں سیریل نمبر {citizen.serial_number} پہلے ہی تفویض ہے۔"
        raise ConflictError(
            detail=f"Duplicate block serial number ({block_label}, {citizen.serial_number}).",
            code="DUPLICATE_BLOCK_SERIAL_NUMBER",
            accessible_message=en_msg,
            details={
                "field": "serial_number",
                "block_code": block_label,
                "serial_number": citizen.serial_number,
                "accessible_message_en": en_msg,
                "accessible_message_ur": ur_msg,
            },
        ) from exc
    else:
        return assignment


def create_or_update_nadra_citizen(
    *,
    actor: AdministrativeUser | None,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> tuple[NadraCitizen, bool]:
    """Create a NadraCitizen with encrypted CNIC, HMAC lookup hash, and unique block serial (EVOT-90)."""
    normalized_cnic = normalize_cnic(validated_data["cnic"])
    lookup_hash = compute_cnic_lookup_hash(normalized_cnic)
    encrypted_cnic = encrypt_cnic(normalized_cnic)

    if NadraCitizen.objects.filter(cnic_lookup_hash=lookup_hash).exists():
        raise ConflictError(
            detail="A NADRA citizen record with this CNIC already exists.",
            code="DUPLICATE_CITIZEN_CNIC",
        )

    with transaction.atomic():
        citizen = NadraCitizen.objects.create(
            cnic_encrypted=encrypted_cnic,
            cnic_lookup_hash=lookup_hash,
            cnic_last4=normalized_cnic[-4:],
            full_name=validated_data["full_name"].strip(),
            full_name_ur=validated_data.get("full_name_ur", "").strip(),
            civil_status=validated_data.get("civil_status", CivilStatus.ACTIVE),
            is_disabled=validated_data.get("is_disabled", False),
            is_deceased=validated_data.get("is_deceased", False),
            province=validated_data["province"].strip(),
            city=validated_data["city"].strip(),
            district=validated_data.get("district", "").strip(),
            block_code=validated_data["block_code"],
            serial_number=validated_data["serial_number"],
            preferred_language=validated_data.get("preferred_language", "en"),
            created_by=actor,
            updated_by=actor,
        )
        sync_block_serial_assignment(citizen=citizen, actor=actor)
        record_audit_event(
            action="NADRA_CITIZEN_CREATED",
            resource_type="NadraCitizen",
            resource_id=str(citizen.id),
            actor=actor,
            reason=f"Registered NADRA citizen '{citizen.full_name}' ({citizen.masked_cnic}).",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "is_disabled": citizen.is_disabled,
                "is_deceased": citizen.is_deceased,
                "block_code": citizen.block_code.code,
                "serial_number": citizen.serial_number,
            },
        )
    return citizen, True


def update_nadra_citizen(
    *,
    actor: AdministrativeUser,
    citizen: NadraCitizen,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> NadraCitizen:
    """Update mutable NADRA citizen attributes (e.g., marking newly deceased revokes active sessions)."""
    updatable_fields = (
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
    )
    with transaction.atomic():
        for field in updatable_fields:
            if field in validated_data:
                setattr(citizen, field, validated_data[field])
        citizen.updated_by = actor
        citizen.save()
        sync_block_serial_assignment(citizen=citizen, actor=actor)

        if not citizen.is_eligible_for_mvp_voting:
            now = timezone.now()
            VoterSession.objects.filter(voter__citizen=citizen, revoked_at__isnull=True).update(
                revoked_at=now,
                revocation_reason="Citizen eligibility revoked after NADRA update.",
                updated_at=now,
            )

        record_audit_event(
            action="NADRA_CITIZEN_UPDATED",
            resource_type="NadraCitizen",
            resource_id=str(citizen.id),
            actor=actor,
            reason=f"Updated NADRA citizen '{citizen.full_name}' ({citizen.masked_cnic}).",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"is_disabled": citizen.is_disabled, "is_deceased": citizen.is_deceased},
        )
    return citizen


def materialize_election_voter(
    *,
    election: Election,
    citizen: NadraCitizen,
    actor: AdministrativeUser | None = None,
) -> Voter:
    """Ensure a unique (election, citizen) Voter row & polling station assignment exist (US-008)."""
    assert_citizen_eligible_for_voting(citizen)

    block_mapping = (
        ElectionBlockMapping.objects.select_related(
            "na_election_constituency",
            "pa_election_constituency",
        )
        .filter(election=election, block_code=citizen.block_code)
        .first()
    )
    if block_mapping is None:
        en_msg = "Your residential block is not mapped in this election. Please ask a polling officer for assistance."
        ur_msg = "آپ کا رہائشی بلاک اس الیکشن کے حلقوں سے منسلک نہیں ہے۔ براہ کرم پولنگ افسر سے مدد لیں۔"
        raise PreconditionFailedError(
            detail=(
                f"Block code '{citizen.block_code.code}' is not mapped to NA/PA constituencies "
                f"in election '{election.code}'."
            ),
            code="BLOCK_NOT_MAPPED_IN_ELECTION",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        )

    with transaction.atomic():
        voter, _created = Voter.objects.get_or_create(
            election=election,
            citizen=citizen,
            defaults={
                "na_election_constituency": block_mapping.na_election_constituency,
                "pa_election_constituency": block_mapping.pa_election_constituency,
                "voter_status": VoterStatus.ELIGIBLE,
                "created_by": actor,
                "updated_by": actor,
            },
        )
        if voter.voter_status != VoterStatus.ELIGIBLE:
            en_msg = "Your voter record is currently suspended for this election. Please contact a polling officer."
            ur_msg = "اس الیکشن کے لیے آپ کا ووٹر ریکارڈ فی الحال معطل ہے۔ براہ کرم پولنگ افسر سے رابطہ کریں۔"
            raise VoterIneligibleError(
                detail="This voter record is suspended for the active election.",
                code="VOTER_SUSPENDED",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            )

        na_range = resolve_polling_station_for_serial(
            election=election,
            block_code=citizen.block_code,
            assembly_type=AssemblyType.NATIONAL,
            serial_number=citizen.serial_number,
        )
        pa_range = resolve_polling_station_for_serial(
            election=election,
            block_code=citizen.block_code,
            assembly_type=AssemblyType.PROVINCIAL,
            serial_number=citizen.serial_number,
        )
        assignment_defaults = {
            "na_serial_range": na_range,
            "pa_serial_range": pa_range,
            "na_polling_station": (
                na_range.polling_station_constituency.election_polling_station if na_range else None
            ),
            "pa_polling_station": (
                pa_range.polling_station_constituency.election_polling_station if pa_range else None
            ),
            "updated_by": actor,
        }
        VoterPollingAssignment.objects.update_or_create(
            voter=voter,
            defaults=assignment_defaults,
            create_defaults={**assignment_defaults, "created_by": actor},
        )

    return (
        Voter.objects.select_related(
            "election",
            "citizen",
            "citizen__block_code",
            "na_election_constituency__constituency",
            "pa_election_constituency__constituency",
            "polling_assignment",
            "polling_assignment__na_polling_station__polling_station",
            "polling_assignment__pa_polling_station__polling_station",
        )
        .get(id=voter.id)
    )


def create_biometric_registration_challenge(
    *,
    citizen: NadraCitizen,
    actor: AdministrativeUser,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Generate WebAuthn enrollment options bound to a permanent NadraCitizen (US-009)."""
    assert_citizen_eligible_for_voting(citizen)

    existing_ids = list(
        BiometricCredential.objects.filter(citizen=citizen, revoked_at__isnull=True).values_list(
            "credential_id",
            flat=True,
        ),
    )
    options_dict, challenge_b64 = build_webauthn_registration_options(
        user_id_bytes=citizen.id.bytes,
        user_name=citizen.masked_cnic,
        user_display_name=citizen.full_name,
        existing_credential_ids=existing_ids,
    )
    raw_token = secrets.token_urlsafe(32)
    ttl = getattr(settings, "WEBAUTHN_CHALLENGE_TTL_SECONDS", 180)
    expires_at = timezone.now() + timedelta(seconds=ttl)

    WebAuthnChallenge.objects.create(
        challenge_token_hash=hash_session_token(raw_token),
        challenge_b64=challenge_b64,
        purpose=WebAuthnChallengePurpose.REGISTRATION,
        citizen=citizen,
        expires_at=expires_at,
        ip_address=ip_address,
    )
    record_audit_event(
        action="BIOMETRIC_ENROLLMENT_CHALLENGE_ISSUED",
        resource_type="NadraCitizen",
        resource_id=str(citizen.id),
        actor=actor,
        reason=f"Issued WebAuthn enrollment challenge for '{citizen.full_name}'.",
        ip_address=ip_address,
    )
    return {
        "challenge_token": raw_token,
        "challenge": challenge_b64,
        "expires_at": expires_at,
        "citizen_id": str(citizen.id),
        "public_key_options": options_dict,
    }


def complete_biometric_registration(
    *,
    challenge_token: str,
    credential_payload: dict[str, Any],
    provider: str,
    device_label: str,
    actor: AdministrativeUser,
    ip_address: str | None = None,
    user_agent: str = "",
) -> BiometricCredential:
    """Verify WebAuthn registration response and persist public key on NadraCitizen (US-009)."""
    error: DomainError | None = None
    credential: BiometricCredential | None = None

    with transaction.atomic():
        challenge = (
            WebAuthnChallenge.objects.select_for_update(of=("self",))
            .select_related("citizen")
            .filter(challenge_token_hash=hash_session_token(challenge_token))
            .first()
        )
        if challenge is None or challenge.purpose != WebAuthnChallengePurpose.REGISTRATION:
            en_msg = "The fingerprint registration request is invalid. Please start enrollment again."
            ur_msg = "فنگر پرنٹ رجسٹریشن کی درخواست درست نہیں ہے۔ براہ کرم رجسٹریشن کا عمل دوبارہ شروع کریں۔"
            error = BiometricVerificationError(
                detail="Invalid biometric registration challenge token.",
                code="INVALID_WEBAUTHN_CHALLENGE",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            )
        elif challenge.is_consumed or challenge.is_expired:
            en_msg = "The fingerprint verification session has expired. Please try again."
            ur_msg = "فنگر پرنٹ تصدیق کا وقت ختم ہو گیا ہے۔ براہ کرم دوبارہ کوشش کریں۔"
            error = BiometricVerificationError(
                detail="Biometric registration challenge has expired or already been used.",
                code="WEBAUTHN_CHALLENGE_EXPIRED",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            )
        elif challenge.citizen is None:
            en_msg = "The fingerprint registration request is invalid. Please start enrollment again."
            ur_msg = "فنگر پرنٹ رجسٹریشن کی درخواست درست نہیں ہے۔ براہ کرم رجسٹریشن کا عمل دوبارہ شروع کریں۔"
            error = BiometricVerificationError(
                detail="Registration challenge is missing its citizen binding.",
                code="INVALID_WEBAUTHN_CHALLENGE",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            )
        else:
            verified = verify_biometric_registration(
                expected_challenge_b64=challenge.challenge_b64,
                credential_payload=credential_payload,
                provider=provider,
            )
            if BiometricCredential.objects.filter(credential_id=verified.credential_id).exists():
                error = ConflictError(
                    detail="This biometric credential ID is already registered.",
                    code="DUPLICATE_BIOMETRIC_CREDENTIAL",
                )
            else:
                challenge.consumed_at = timezone.now()
                challenge.save(update_fields=["consumed_at", "updated_at"])
                credential = BiometricCredential.objects.create(
                    citizen=challenge.citizen,
                    credential_id=verified.credential_id,
                    public_key=verified.public_key,
                    sign_count=verified.sign_count,
                    aaguid=verified.aaguid,
                    device_label=device_label.strip(),
                    biometric_provider=verified.biometric_provider,
                    created_by=actor,
                    updated_by=actor,
                )
                record_audit_event(
                    action="BIOMETRIC_CREDENTIAL_ENROLLED",
                    resource_type="BiometricCredential",
                    resource_id=str(credential.id),
                    actor=actor,
                    reason=f"Enrolled {verified.biometric_provider} credential for '{challenge.citizen.full_name}'.",
                    ip_address=ip_address,
                    user_agent=user_agent,
                    metadata={"citizen_id": str(challenge.citizen.id), "provider": verified.biometric_provider},
                )

    if error is not None:
        raise error
    if credential is None:
        raise BiometricVerificationError(detail="Failed to enroll biometric credential.")
    return credential


def create_voter_auth_challenge(
    *,
    auth_method: str,
    raw_cnic: str = "",
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Initiate Fingerprint-First (discoverable) or CNIC-First (targeted) WebAuthn auth (US-010)."""
    open_election = get_active_open_election()
    if open_election is None:
        en_msg = "Voting is not currently open. Please check with a polling officer."
        ur_msg = "اس وقت کوئی الیکشن ووٹنگ کے لیے کھلا نہیں ہے۔ براہ کرم پولنگ افسر کا انتظار کریں۔"
        raise PreconditionFailedError(
            detail="There is currently no OPEN election accepting voters.",
            code="NO_OPEN_ELECTION",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        )

    citizen: NadraCitizen | None = None
    allowed_cred_ids: list[str] = []
    has_hardware_biometric = False

    if auth_method == AuthMethod.CNIC_FIRST:
        if not raw_cnic.strip():
            en_msg = "Please enter your 13-digit CNIC first."
            ur_msg = "براہ کرم پہلے اپنا تیرہ ہندسوں کا شناختی کارڈ نمبر درج کریں۔"
            raise DomainError(
                detail="CNIC is required for CNIC_FIRST biometric authentication.",
                code="CNIC_REQUIRED",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            )
        citizen = get_citizen_by_raw_cnic(raw_cnic)
        if citizen is None:
            record_audit_event(
                action="VOTER_AUTH_CNIC_NOT_FOUND",
                resource_type="NadraCitizen",
                reason="CNIC-first voter lookup did not match any citizen.",
                ip_address=ip_address,
            )
            en_msg = "Your CNIC was not found in the voter registry. Please check and try again."
            ur_msg = "یہ شناختی کارڈ نمبر ووٹر ریکارڈ میں موجود نہیں ہے۔ براہ کرم نمبر چیک کر کے دوبارہ درج کریں۔"
            raise AuthenticationError(
                detail="No registered citizen found matching the provided CNIC.",
                code="CITIZEN_NOT_FOUND",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            )
        assert_citizen_eligible_for_voting(citizen)
        assert_voter_not_both_votes_cast(election=open_election, citizen=citizen)
        active_creds = list(
            BiometricCredential.objects.filter(citizen=citizen, revoked_at__isnull=True).values_list(
                "credential_id",
                "biometric_provider",
            ),
        )
        webauthn_cred_ids = [cid for cid, prov in active_creds if prov == BiometricProvider.WEBAUTHN]
        has_hardware_biometric = bool(webauthn_cred_ids)
        allowed_cred_ids = webauthn_cred_ids or [cid for cid, _ in active_creds]
        if not allowed_cred_ids:
            en_msg = "Your fingerprint is not enrolled yet. Please ask a polling operator to enroll it."
            ur_msg = "آپ کا فنگر پرنٹ ابھی رجسٹر نہیں ہوا۔ براہ کرم پولنگ افسر سے اپنا فنگر پرنٹ رجسٹر کروائیں۔"
            raise PreconditionFailedError(
                detail="No active fingerprint credential is enrolled for this citizen.",
                code="BIOMETRIC_NOT_ENROLLED",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            )
    else:
        has_hardware_biometric = BiometricCredential.objects.filter(
            revoked_at__isnull=True,
            biometric_provider=BiometricProvider.WEBAUTHN,
        ).exists()

    options_dict, challenge_b64 = build_webauthn_authentication_options(
        allowed_credential_ids=allowed_cred_ids,
    )
    raw_token = secrets.token_urlsafe(32)
    ttl = getattr(settings, "WEBAUTHN_CHALLENGE_TTL_SECONDS", 180)
    expires_at = timezone.now() + timedelta(seconds=ttl)

    WebAuthnChallenge.objects.create(
        challenge_token_hash=hash_session_token(raw_token),
        challenge_b64=challenge_b64,
        purpose=WebAuthnChallengePurpose.AUTHENTICATION,
        auth_method=auth_method,
        citizen=citizen,
        expires_at=expires_at,
        ip_address=ip_address,
    )
    return {
        "challenge_token": raw_token,
        "challenge": challenge_b64,
        "auth_method": auth_method,
        "election_code": open_election.code,
        "expires_at": expires_at,
        "public_key_options": options_dict,
        "citizen_name": citizen.full_name if citizen else None,
        "citizen_name_ur": (citizen.full_name_ur or citizen.full_name) if citizen else None,
        "has_hardware_biometric": has_hardware_biometric,
    }


def _resolve_and_verify_assertion(
    *,
    challenge: WebAuthnChallenge,
    credential_payload: dict[str, Any],
    provider: str,
) -> tuple[BiometricCredential | None, DomainError | None]:
    provided_cred_id = (credential_payload.get("id") or credential_payload.get("credential_id") or "").strip()
    if not provided_cred_id:
        en_msg = "Fingerprint data was not received. Please place your finger firmly on the sensor and try again."
        ur_msg = "فنگر پرنٹ کی معلومات موصول نہیں ہوئیں۔ براہ کرم اپنی انگلی سینسر پر اچھی طرح رکھ کر دوبارہ کوشش کریں۔"
        return None, BiometricVerificationError(
            detail="Biometric assertion payload is missing credential_id.",
            code="BIOMETRIC_CREDENTIAL_REQUIRED",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        )

    credential = (
        BiometricCredential.objects.select_for_update()
        .select_related("citizen", "citizen__block_code")
        .filter(credential_id=provided_cred_id, revoked_at__isnull=True)
        .first()
    )
    if credential is None:
        en_msg = "This fingerprint is not recognized or has been revoked. Please ask the polling officer for help."
        ur_msg = "یہ فنگر پرنٹ شناخت نہیں ہو سکا یا منسوخ کر دیا گیا ہے۔ براہ کرم پولنگ افسر سے مدد لیں۔"
        return None, BiometricVerificationError(
            detail="Unrecognized or revoked biometric credential.",
            code="BIOMETRIC_CREDENTIAL_NOT_FOUND",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        )
    if challenge.citizen_id is not None and credential.citizen_id != challenge.citizen_id:
        en_msg = "The scanned fingerprint does not match the CNIC number entered. Please try again."
        ur_msg = "اسکین کیا گیا فنگر پرنٹ درج کردہ شناختی کارڈ نمبر سے مطابقت نہیں رکھتا۔ براہ کرم دوبارہ کوشش کریں۔"
        return None, BiometricVerificationError(
            detail="Scanned fingerprint does not match the citizen identified by CNIC.",
            code="BIOMETRIC_CITIZEN_MISMATCH",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        )

    verified = verify_biometric_authentication(
        expected_challenge_b64=challenge.challenge_b64,
        credential_id=credential.credential_id,
        stored_public_key=credential.public_key,
        stored_sign_count=credential.sign_count,
        credential_payload=credential_payload,
        provider=provider,
    )
    now = timezone.now()
    credential.sign_count = verified.new_sign_count
    credential.last_used_at = now
    credential.save(update_fields=["sign_count", "last_used_at", "updated_at"])
    return credential, None


def verify_voter_auth_and_issue_session(
    *,
    challenge_token: str,
    credential_payload: dict[str, Any],
    provider: str = BiometricProvider.WEBAUTHN,
    ip_address: str | None = None,
    user_agent: str = "",
) -> tuple[VoterSession, str]:
    """Verify WebAuthn fingerprint assertion, materialize election Voter, and issue timed VoterSession."""
    open_election = get_active_open_election()
    if open_election is None:
        en_msg = "Voting is not currently open. Please check with a polling officer."
        ur_msg = "اس وقت کوئی الیکشن ووٹنگ کے لیے کھلا نہیں ہے۔ براہ کرم پولنگ افسر کا انتظار کریں۔"
        raise PreconditionFailedError(
            detail="There is currently no OPEN election accepting voters.",
            code="NO_OPEN_ELECTION",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        )

    error: DomainError | None = None
    voter_session: VoterSession | None = None
    raw_session_token = ""

    with transaction.atomic():
        challenge = (
            WebAuthnChallenge.objects.select_for_update(of=("self",))
            .select_related("citizen")
            .filter(challenge_token_hash=hash_session_token(challenge_token))
            .first()
        )
        if challenge is None or challenge.purpose != WebAuthnChallengePurpose.AUTHENTICATION:
            en_msg = "The fingerprint verification request is invalid. Please start verification again."
            ur_msg = "فنگر پرنٹ تصدیق کی درخواست درست نہیں ہے۔ براہ کرم تصدیق کا عمل دوبارہ شروع کریں۔"
            error = BiometricVerificationError(
                detail="Invalid voter authentication challenge token.",
                code="INVALID_WEBAUTHN_CHALLENGE",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            )
        elif challenge.is_consumed or challenge.is_expired:
            en_msg = "The fingerprint verification session has expired. Please try again."
            ur_msg = "فنگر پرنٹ تصدیق کا وقت ختم ہو گیا ہے۔ براہ کرم دوبارہ کوشش کریں۔"
            error = BiometricVerificationError(
                detail="Voter authentication challenge has expired or already been used.",
                code="WEBAUTHN_CHALLENGE_EXPIRED",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            )
        else:
            credential, err = _resolve_and_verify_assertion(
                challenge=challenge,
                credential_payload=credential_payload,
                provider=provider,
            )
            if err is not None:
                error = err
            elif credential is not None:
                citizen = credential.citizen
                assert_citizen_eligible_for_voting(citizen)
                assert_voter_not_both_votes_cast(election=open_election, citizen=citizen)
                voter = materialize_election_voter(election=open_election, citizen=citizen)

                now = timezone.now()
                challenge.consumed_at = now
                challenge.save(update_fields=["consumed_at", "updated_at"])

                VoterSession.objects.filter(voter=voter, revoked_at__isnull=True).update(
                    revoked_at=now,
                    revocation_reason="Superseded by new biometric booth login.",
                    updated_at=now,
                )

                raw_session_token = secrets.token_urlsafe(48)
                max_minutes = getattr(settings, "VOTER_SESSION_MAX_MINUTES", 10)
                voter_session = VoterSession.objects.create(
                    voter=voter,
                    auth_method=challenge.auth_method or AuthMethod.FINGERPRINT_FIRST,
                    token_hash=hash_session_token(raw_session_token),
                    ballot_shuffle_seed=secrets.token_hex(16),
                    last_activity_at=now,
                    expires_at=now + timedelta(minutes=max_minutes),
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                record_audit_event(
                    action="VOTER_BIOMETRIC_LOGIN_SUCCEEDED",
                    resource_type="VoterSession",
                    resource_id=str(voter_session.id),
                    reason=f"Voter authenticated via {voter_session.auth_method} for election '{open_election.code}'.",
                    ip_address=ip_address,
                    user_agent=user_agent,
                    metadata={"election_code": open_election.code, "auth_method": voter_session.auth_method},
                )

    if error is not None:
        raise error
    if voter_session is None:
        raise BiometricVerificationError(detail="Failed to issue timed voter session.")
    return voter_session, raw_session_token
