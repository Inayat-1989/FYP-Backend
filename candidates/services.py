from typing import Any

from django.db import transaction

from accounts.models import AdministrativeUser
from audit.services import record_audit_event
from candidates.models import Candidate, ElectionCandidate, ElectoralSymbol, PoliticalParty
from core.exceptions import ConflictError, DomainError
from core.validators import compute_cnic_lookup_hash, normalize_cnic
from elections.services import assert_election_mutable


def build_bilingual_candidate_tts(
    *,
    ballot_position: int,
    candidate: Candidate,
    party: PoliticalParty | None,
    symbol: ElectoralSymbol,
) -> dict[str, str]:
    """Generate privacy-preserving numbered bilingual English + Urdu TTS prompts (ADR-019/021/022)."""
    party_en = party.name if party else "Independent"
    party_ur = (party.name_ur or party.name) if party else "آزاد امیدوار"
    cand_ur = candidate.full_name_ur or candidate.full_name
    sym_en = symbol.tts_label or symbol.name
    sym_ur = symbol.tts_label_ur or symbol.name_ur or sym_en

    tts_label = f"Option {ballot_position}: {candidate.full_name}, {party_en}, symbol {sym_en}."
    tts_label_ur = f"آپشن {ballot_position}: {cand_ur}، {party_ur}، انتخابی نشان {sym_ur}۔"
    accessible_desc = (
        f"Ballot option {ballot_position} for {candidate.full_name} representing {party_en}. "
        f"Symbol: {symbol.accessible_description}"
    )
    accessible_desc_ur = (
        f"بیلٹ آپشن {ballot_position}، امیدوار {cand_ur}، جماعت {party_ur}۔ "
        f"نشان: {symbol.accessible_description_ur or sym_ur}"
    )
    confirmation_prompt = (
        f"You selected Option {ballot_position}, {candidate.full_name}, symbol {sym_en}. "
        "Say confirm or press the big center Spacebar button to cast, or Escape to go back."
    )
    confirmation_prompt_ur = (
        f"آپ نے آپشن {ballot_position}، {cand_ur}، نشان {sym_ur} منتخب کیا ہے۔ "
        "تصدیق کے لیے ہاں بولیں یا درمیان والا بڑا بٹن دبائیں، یا واپس جانے کے لیے اوپر بائیں بٹن دبائیں۔"
    )
    return {
        "tts_label": tts_label[:300],
        "tts_label_ur": tts_label_ur[:300],
        "accessible_description": accessible_desc,
        "accessible_description_ur": accessible_desc_ur,
        "confirmation_prompt": confirmation_prompt[:400],
        "confirmation_prompt_ur": confirmation_prompt_ur[:400],
    }


def create_political_party(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> PoliticalParty:
    with transaction.atomic():
        party = PoliticalParty.objects.create(
            code=validated_data["code"].strip().upper(),
            name=validated_data["name"].strip(),
            name_ur=validated_data.get("name_ur", "").strip(),
            short_name=validated_data.get("short_name", "").strip(),
            flag_image=validated_data.get("flag_image") or "",
            is_independent_group=validated_data.get("is_independent_group", False),
            is_active=validated_data.get("is_active", True),
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="POLITICAL_PARTY_CREATED",
            resource_type="PoliticalParty",
            resource_id=str(party.id),
            actor=actor,
            reason=f"Created political party '{party.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
    return party


def create_electoral_symbol(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> ElectoralSymbol:
    with transaction.atomic():
        uploaded_symbol = validated_data.get("symbol_image")
        symbol = ElectoralSymbol.objects.create(
            code=validated_data["code"].strip().upper(),
            name=validated_data["name"].strip(),
            name_ur=validated_data.get("name_ur", "").strip(),
            party=validated_data.get("party"),
            image_path=validated_data.get("image_path", "").strip(),
            symbol_image=uploaded_symbol or "",
            tts_label=validated_data["tts_label"].strip(),
            tts_label_ur=validated_data.get("tts_label_ur", "").strip(),
            accessible_description=validated_data["accessible_description"].strip(),
            accessible_description_ur=validated_data.get("accessible_description_ur", "").strip(),
            is_active=validated_data.get("is_active", True),
            created_by=actor,
            updated_by=actor,
        )
        if symbol.symbol_image and not symbol.image_path:
            symbol.image_path = symbol.symbol_image.name
            symbol.save(update_fields=["image_path", "updated_at"])
        record_audit_event(
            action="ELECTORAL_SYMBOL_CREATED",
            resource_type="ElectoralSymbol",
            resource_id=str(symbol.id),
            actor=actor,
            reason=f"Created electoral symbol '{symbol.code}'.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
    return symbol


def create_candidate(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> Candidate:
    raw_cnic = (validated_data.get("cnic") or "").strip()
    cnic_hash = compute_cnic_lookup_hash(normalize_cnic(raw_cnic)) if raw_cnic else ""

    with transaction.atomic():
        candidate = Candidate.objects.create(
            full_name=validated_data["full_name"].strip(),
            full_name_ur=validated_data.get("full_name_ur", "").strip(),
            cnic_lookup_hash=cnic_hash,
            party=validated_data.get("party"),
            biography=validated_data.get("biography", ""),
            is_active=validated_data.get("is_active", True),
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="CANDIDATE_CREATED",
            resource_type="Candidate",
            resource_id=str(candidate.id),
            actor=actor,
            reason=f"Created candidate '{candidate.full_name}'.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
    return candidate


def create_election_candidate(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> ElectionCandidate:
    election_constituency = validated_data["election_constituency"]
    election = validated_data.get("election") or election_constituency.election

    if election_constituency.election_id != election.id:
        raise DomainError(
            detail="election_constituency does not belong to the specified election.",
            code="ELECTION_SCOPE_MISMATCH",
        )

    assert_election_mutable(election)

    candidate = validated_data["candidate"]
    party = validated_data.get("party", candidate.party)
    symbol = validated_data["symbol"]
    ballot_position = validated_data["ballot_position"]

    if ElectionCandidate.objects.filter(election_constituency=election_constituency, candidate=candidate).exists():
        raise ConflictError(
            detail=(
                f"Candidate '{candidate.full_name}' is already nominated in "
                f"{election_constituency.constituency.code}."
            ),
            code="DUPLICATE_CANDIDATE_NOMINATION",
        )
    if ElectionCandidate.objects.filter(election_constituency=election_constituency, symbol=symbol).exists():
        raise ConflictError(
            detail=f"Symbol '{symbol.code}' is already assigned in {election_constituency.constituency.code}.",
            code="DUPLICATE_CONSTITUENCY_SYMBOL",
        )
    if ElectionCandidate.objects.filter(
        election_constituency=election_constituency,
        ballot_position=ballot_position,
    ).exists():
        raise ConflictError(
            detail=(
                f"Ballot position {ballot_position} is already occupied in "
                f"{election_constituency.constituency.code}."
            ),
            code="DUPLICATE_BALLOT_POSITION",
        )

    defaults = build_bilingual_candidate_tts(
        ballot_position=ballot_position,
        candidate=candidate,
        party=party,
        symbol=symbol,
    )

    with transaction.atomic():
        nomination = ElectionCandidate.objects.create(
            election=election,
            election_constituency=election_constituency,
            candidate=candidate,
            party=party,
            symbol=symbol,
            ballot_position=ballot_position,
            is_approved=validated_data.get("is_approved", True),
            tts_label=(validated_data.get("tts_label") or defaults["tts_label"]).strip(),
            tts_label_ur=(validated_data.get("tts_label_ur") or defaults["tts_label_ur"]).strip(),
            accessible_description=(
                validated_data.get("accessible_description") or defaults["accessible_description"]
            ).strip(),
            accessible_description_ur=(
                validated_data.get("accessible_description_ur") or defaults["accessible_description_ur"]
            ).strip(),
            confirmation_prompt=(
                validated_data.get("confirmation_prompt") or defaults["confirmation_prompt"]
            ).strip(),
            confirmation_prompt_ur=(
                validated_data.get("confirmation_prompt_ur") or defaults["confirmation_prompt_ur"]
            ).strip(),
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="ELECTION_CANDIDATE_NOMINATED",
            resource_type="ElectionCandidate",
            resource_id=str(nomination.id),
            actor=actor,
            reason=(
                f"Nominated '{candidate.full_name}' at position #{ballot_position} "
                f"in {election_constituency.constituency.code} ({election.code})."
            ),
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "constituency_code": election_constituency.constituency.code,
                "ballot_position": ballot_position,
                "symbol_code": symbol.code,
            },
        )
    return nomination


def update_election_candidate(
    *,
    actor: AdministrativeUser,
    nomination: ElectionCandidate,
    validated_data: dict[str, Any],
    ip_address: str | None = None,
    user_agent: str = "",
) -> ElectionCandidate:
    assert_election_mutable(nomination.election)

    ec = nomination.election_constituency
    if (
        "symbol" in validated_data
        and validated_data["symbol"].id != nomination.symbol_id
        and ElectionCandidate.objects.filter(election_constituency=ec, symbol=validated_data["symbol"]).exists()
    ):
        raise ConflictError(
            detail=f"Symbol '{validated_data['symbol'].code}' is already assigned in {ec.constituency.code}.",
            code="DUPLICATE_CONSTITUENCY_SYMBOL",
        )
    if (
        "ballot_position" in validated_data
        and validated_data["ballot_position"] != nomination.ballot_position
        and ElectionCandidate.objects.filter(
            election_constituency=ec,
            ballot_position=validated_data["ballot_position"],
        ).exists()
    ):
        raise ConflictError(
            detail=f"Ballot position {validated_data['ballot_position']} is already occupied.",
            code="DUPLICATE_BALLOT_POSITION",
        )

    with transaction.atomic():
        for field in (
            "party",
            "symbol",
            "ballot_position",
            "is_approved",
            "tts_label",
            "tts_label_ur",
            "accessible_description",
            "accessible_description_ur",
            "confirmation_prompt",
            "confirmation_prompt_ur",
        ):
            if field in validated_data:
                setattr(nomination, field, validated_data[field])
        nomination.updated_by = actor
        nomination.save()
        record_audit_event(
            action="ELECTION_CANDIDATE_UPDATED",
            resource_type="ElectionCandidate",
            resource_id=str(nomination.id),
            actor=actor,
            reason=f"Updated nomination '{nomination.candidate.full_name}' in {ec.constituency.code}.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
    return nomination
