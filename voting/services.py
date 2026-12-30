import hashlib
import secrets
from typing import Any

from django.db import IntegrityError, transaction

from audit.services import record_audit_event
from blind_crypto.models import ConstituencySigningKey
from blind_crypto.services import (
    compute_token_hash,
    get_or_create_signing_key,
    sign_blinded_token,
    verify_unblinded_signature,
)
from candidates.models import ElectionCandidate
from candidates.serializers import _media_url_for_file
from constituencies.models import ElectionConstituency
from core.enums import AssemblyType, ElectionStatus
from core.exceptions import (
    AuthenticationError,
    ConflictError,
    DomainError,
    PreconditionFailedError,
)
from voters.models import ParticipationStage, Voter
from voting.models import (
    GENESIS_BALLOT_HASH,
    AnonymousBallot,
    BallotIssuance,
    VoterSession,
    VotingParticipation,
    compute_anonymous_ballot_hash,
    minute_bucket_now,
)
from voting.selectors import get_voter_assembly_ballot_candidates, get_voter_participation_flags


def _ensure_session_shuffle_seed(session: VoterSession) -> str:
    if not session.ballot_shuffle_seed:
        session.ballot_shuffle_seed = secrets.token_hex(16)
        session.save(update_fields=["ballot_shuffle_seed", "updated_at"])
    return session.ballot_shuffle_seed


def _order_candidates_for_session(
    candidates: list[ElectionCandidate],
    *,
    seed: str,
    assembly_type: str,
) -> list[ElectionCandidate]:
    """Cryptographically randomize candidate ordering per VoterSession (EVOT-67; zero link to AnonymousBallot)."""
    return sorted(
        candidates,
        key=lambda c: hashlib.sha256(f"{seed}:{assembly_type}:{c.id}".encode()).hexdigest(),
    )


def update_voter_participation_stage(
    *,
    session: VoterSession,
    assembly_type: str,
    stage: str,
) -> dict[str, Any]:
    """Record anonymous voter progress stage (DRAFT / CONFIRMED) with ZERO candidate linkage (EVOT-66)."""
    if stage not in {ParticipationStage.DRAFT, ParticipationStage.CONFIRMED}:
        raise DomainError(
            detail="Progress stage must be DRAFT or CONFIRMED.",
            code="INVALID_PARTICIPATION_STAGE",
        )
    with transaction.atomic():
        voter = Voter.objects.select_for_update(of=("self",)).get(id=session.voter_id)
        field = "na_participation_stage" if assembly_type == AssemblyType.NATIONAL else "pa_participation_stage"
        current_stage = getattr(voter, field)
        if current_stage != ParticipationStage.CAST:
            setattr(voter, field, stage)
            voter.save(update_fields=[field, "updated_at"])
    return {
        "assembly_type": assembly_type,
        "stage": getattr(voter, field),
        "na_participation_stage": voter.na_participation_stage,
        "pa_participation_stage": voter.pa_participation_stage,
    }


def get_voter_ballots_overview(*, session: VoterSession) -> dict[str, Any]:
    """Return voter's eligible NA & PA ballots, bilingual candidate TTS, and RSA public keys for blinding."""
    voter = (
        Voter.objects.select_related(
            "election",
            "na_election_constituency__constituency",
            "pa_election_constituency__constituency",
        )
        .get(id=session.voter_id)
    )
    flags = get_voter_participation_flags(voter)
    na_ec = voter.na_election_constituency
    pa_ec = voter.pa_election_constituency

    na_key = get_or_create_signing_key(election=voter.election, election_constituency=na_ec)
    pa_key = get_or_create_signing_key(election=voter.election, election_constituency=pa_ec)
    shuffle_seed = _ensure_session_shuffle_seed(session)

    def _serialize_ballot(ec: ElectionConstituency, key: ConstituencySigningKey, *, voted: bool) -> dict[str, Any]:
        candidates = _order_candidates_for_session(
            list(get_voter_assembly_ballot_candidates(ec)),
            seed=shuffle_seed,
            assembly_type=ec.assembly_type,
        )
        serialized_candidates = []
        for idx, c in enumerate(candidates, start=1):
            party_en = c.party.name if c.party else "Independent"
            party_ur = c.party.name_ur if c.party else "آزاد امیدوار"
            symbol_en = c.symbol.name
            symbol_ur = c.symbol.name_ur or c.symbol.name
            name_ur = c.candidate.full_name_ur or c.candidate.full_name
            party_flag_url = _media_url_for_file(c.party.flag_image) if c.party else None
            symbol_image_url = _media_url_for_file(c.symbol.symbol_image, c.symbol.image_path)
            serialized_candidates.append(
                {
                    "id": str(c.id),
                    "display_number": idx,
                    "ballot_position": c.ballot_position,
                    "full_name": c.candidate.full_name,
                    "full_name_ur": c.candidate.full_name_ur,
                    "party_name": party_en,
                    "party_name_ur": party_ur,
                    "party_flag_url": party_flag_url,
                    "symbol_name": symbol_en,
                    "symbol_name_ur": c.symbol.name_ur,
                    "symbol_image_url": symbol_image_url,
                    "tts_label": f"Number {idx}: {c.candidate.full_name}, {party_en}, electoral symbol {symbol_en}.",
                    "tts_label_ur": f"نمبر {idx}: {name_ur}، {party_ur}، انتخابی نشان {symbol_ur}۔",
                    "confirmation_prompt": (
                        f"You selected number {idx}: {c.candidate.full_name} ({party_en}), symbol {symbol_en}."
                    ),
                    "confirmation_prompt_ur": (
                        f"آپ نے نمبر {idx}، {name_ur}، {party_ur}، نشان {symbol_ur} منتخب کیا ہے۔"
                    ),
                },
            )
        return {
            "election_constituency_id": str(ec.id),
            "constituency_code": ec.constituency.code,
            "constituency_name": ec.constituency.name,
            "constituency_name_ur": ec.constituency.name_ur,
            "assembly_type": ec.assembly_type,
            "already_voted": voted,
            "randomized_for_session": True,
            "signing_public_key": {
                "public_modulus_hex": key.public_modulus_hex,
                "public_exponent": key.public_exponent,
                "key_fingerprint_sha256": key.key_fingerprint_sha256,
            },
            "candidates": serialized_candidates,
        }

    return {
        "election_id": str(voter.election_id),
        "election_code": voter.election.code,
        "election_title": voter.election.title,
        "election_title_ur": voter.election.title_ur,
        "already_voted_na": flags["already_voted_na"],
        "already_voted_pa": flags["already_voted_pa"],
        "na_participation_stage": (
            ParticipationStage.CAST if flags["already_voted_na"] else voter.na_participation_stage
        ),
        "pa_participation_stage": (
            ParticipationStage.CAST if flags["already_voted_pa"] else voter.pa_participation_stage
        ),
        "national_ballot": _serialize_ballot(na_ec, na_key, voted=flags["already_voted_na"]),
        "provincial_ballot": _serialize_ballot(pa_ec, pa_key, voted=flags["already_voted_pa"]),
    }


def authorize_and_blind_sign_ballot(
    *,
    session: VoterSession,
    assembly_type: str,
    blinded_token_hex: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Atomically lock VotingParticipation for (election, voter, assembly_type) and blind-sign token."""
    with transaction.atomic():
        voter = (
            Voter.objects.select_for_update(of=("self",))
            .select_related("election", "citizen", "na_election_constituency", "pa_election_constituency")
            .get(id=session.voter_id)
        )
        if voter.election.status != ElectionStatus.OPEN:
            en_msg = "Voting is currently closed for this election."
            ur_msg = "اس الیکشن کے لیے ووٹنگ بند ہو چکی ہے۔"
            raise PreconditionFailedError(
                detail=f"Election '{voter.election.code}' is not OPEN (status={voter.election.status}).",
                code="ELECTION_NOT_OPEN",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            )
        if not voter.citizen.is_eligible_for_mvp_voting:
            en_msg = "Your voter eligibility is no longer active."
            ur_msg = "آپ کی ووٹنگ کی اہلیت اب فعال نہیں رہی۔"
            raise PreconditionFailedError(
                detail="Voter citizen is no longer eligible to vote.",
                code="VOTER_INELIGIBLE",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            )

        target_ec = (
            voter.na_election_constituency if assembly_type == AssemblyType.NATIONAL else voter.pa_election_constituency
        )

        if VotingParticipation.objects.filter(
            election=voter.election,
            voter=voter,
            assembly_type=assembly_type,
        ).exists():
            label_en = "National Assembly" if assembly_type == AssemblyType.NATIONAL else "Provincial Assembly"
            label_ur = "قومی اسمبلی" if assembly_type == AssemblyType.NATIONAL else "صوبائی اسمبلی"
            en_msg = f"You have already received your {label_en} ballot for this election."
            ur_msg = f"آپ اس الیکشن میں {label_ur} کا ووٹ پہلے ہی حاصل کر چکے ہیں۔"
            raise ConflictError(
                detail=f"Voter already authorized for {assembly_type} in election '{voter.election.code}'.",
                code="ALREADY_VOTED",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            )

        signing_key = get_or_create_signing_key(election=voter.election, election_constituency=target_ec)
        blinded_signature_hex = sign_blinded_token(
            signing_key=signing_key,
            blinded_token_hex=blinded_token_hex,
        )

        try:
            VotingParticipation.objects.create(
                election=voter.election,
                voter=voter,
                election_constituency=target_ec,
                assembly_type=assembly_type,
            )
        except IntegrityError as exc:
            en_msg = "You have already voted for this assembly in this election."
            ur_msg = "آپ اس اسمبلی کے لیے پہلے ہی ووٹ ڈال چکے ہیں۔"
            raise ConflictError(
                detail="Duplicate ballot authorization blocked by unique constraint.",
                code="ALREADY_VOTED",
                accessible_message=en_msg,
                details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
            ) from exc

        BallotIssuance.objects.create(
            election=voter.election,
            election_constituency=target_ec,
            assembly_type=assembly_type,
            key_fingerprint=signing_key.key_fingerprint_sha256,
        )

        stage_field = "na_participation_stage" if assembly_type == AssemblyType.NATIONAL else "pa_participation_stage"
        setattr(voter, stage_field, ParticipationStage.CAST)
        voter.save(update_fields=[stage_field, "updated_at"])

        record_audit_event(
            action="BALLOT_BLIND_AUTHORIZED",
            resource_type="VotingParticipation",
            resource_id=str(voter.id),
            reason=f"Authorized blind-signed {assembly_type} ballot token (zero ballot linkage).",
            ip_address=ip_address,
            metadata={"assembly_type": assembly_type, "election_code": voter.election.code},
        )

    return {
        "assembly_type": assembly_type,
        "election_constituency": str(target_ec.id),
        "blinded_signature_hex": blinded_signature_hex,
        "key_fingerprint_sha256": signing_key.key_fingerprint_sha256,
    }


def cast_anonymous_ballot(
    *,
    election_constituency: ElectionConstituency,
    election_candidate: ElectionCandidate,
    token_hex: str,
    unblinded_signature_hex: str,
) -> AnonymousBallot:
    """UNAUTHENTICATED anonymous ballot cast verifying RSA blind signature + unique token_hash (ADR-012)."""
    election = election_constituency.election
    if election.status != ElectionStatus.OPEN:
        en_msg = "This election is no longer open for ballot submission."
        ur_msg = "یہ الیکشن اب ووٹ جمع کرانے کے لیے کھلا نہیں ہے۔"
        raise PreconditionFailedError(
            detail=f"Cannot cast ballot while election '{election.code}' is {election.status}.",
            code="ELECTION_NOT_OPEN",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        )

    if election_candidate.election_constituency_id != election_constituency.id or not election_candidate.is_approved:
        en_msg = "The selected candidate does not belong to this constituency ballot."
        ur_msg = "منتخب کردہ امیدوار اس حلقے کے بیلٹ پیپر کا حصہ نہیں ہے۔"
        raise DomainError(
            detail="Candidate does not match the specified election constituency or is not approved.",
            code="CANDIDATE_CONSTITUENCY_MISMATCH",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        )

    signing_key = ConstituencySigningKey.objects.filter(
        election=election,
        election_constituency=election_constituency,
        is_active=True,
    ).first()
    if signing_key is None:
        raise PreconditionFailedError(
            detail="Signing key not initialized for this constituency.",
            code="SIGNING_KEY_MISSING",
        )

    if not verify_unblinded_signature(
        signing_key=signing_key,
        token_hex=token_hex,
        unblinded_signature_hex=unblinded_signature_hex,
    ):
        en_msg = "Ballot cryptographic signature verification failed."
        ur_msg = "بیلٹ کی خفیہ تصدیق ناکام ہو گئی، ووٹ قبول نہیں کیا گیا۔"
        raise AuthenticationError(
            detail="Invalid RSA blind signature for the submitted ballot token.",
            code="INVALID_BLIND_SIGNATURE",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        )

    token_hash = compute_token_hash(token_hex)
    receipt_code = f"RCPT-{secrets.token_hex(6).upper()}"

    try:
        with transaction.atomic():
            # Lock the constituency row to serialize SHA-256 chain sequence assignment cleanly (ADR-024)
            ElectionConstituency.objects.select_for_update().get(id=election_constituency.id)

            if AnonymousBallot.objects.filter(token_hash=token_hash).exists():
                en_msg = "This ballot token has already been used to cast a vote."
                ur_msg = "یہ بیلٹ ٹوکن پہلے ہی ووٹ ڈالنے کے لیے استعمال ہو چکا ہے۔"
                raise ConflictError(
                    detail="Replay detected: ballot token_hash already exists in AnonymousBallot.",
                    code="BALLOT_TOKEN_REPLAY",
                    accessible_message=en_msg,
                    details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
                )

            latest_ballot = (
                AnonymousBallot.objects.filter(
                    election=election,
                    election_constituency=election_constituency,
                )
                .order_by("-chain_sequence")
                .first()
            )
            next_seq = (latest_ballot.chain_sequence + 1) if latest_ballot is not None else 1
            prev_hash = (
                latest_ballot.ballot_hash
                if (latest_ballot and latest_ballot.ballot_hash)
                else GENESIS_BALLOT_HASH
            )
            ballot_hash = compute_anonymous_ballot_hash(
                previous_ballot_hash=prev_hash,
                chain_sequence=next_seq,
                election_id=str(election.id),
                election_constituency_id=str(election_constituency.id),
                assembly_type=election_constituency.assembly_type,
                election_candidate_id=str(election_candidate.id),
                token_hash=token_hash,
                receipt_code=receipt_code,
            )

            ballot = AnonymousBallot.objects.create(
                election=election,
                election_constituency=election_constituency,
                assembly_type=election_constituency.assembly_type,
                election_candidate=election_candidate,
                token_hash=token_hash,
                receipt_code=receipt_code,
                signature_verified=True,
                chain_sequence=next_seq,
                previous_ballot_hash=prev_hash,
                ballot_hash=ballot_hash,
                cast_at=minute_bucket_now(),
            )
    except IntegrityError as exc:
        en_msg = "This ballot token has already been used."
        ur_msg = "یہ بیلٹ ٹوکن پہلے ہی استعمال ہو چکا ہے۔"
        raise ConflictError(
            detail="Duplicate ballot token_hash rejected by unique constraint.",
            code="BALLOT_TOKEN_REPLAY",
            accessible_message=en_msg,
            details={"accessible_message_en": en_msg, "accessible_message_ur": ur_msg},
        ) from exc

    return ballot
