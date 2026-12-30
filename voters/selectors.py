from typing import Any

from django.db.models import Count, Q, QuerySet
from django.utils import timezone

from core.enums import CivilStatus
from core.validators import compute_cnic_lookup_hash, normalize_cnic
from voters.models import BiometricCredential, BlockSerialAssignment, NadraCitizen, Voter


def get_citizens_queryset() -> QuerySet[NadraCitizen]:
    return NadraCitizen.objects.select_related("block_code", "created_by", "updated_by").order_by(
        "full_name",
        "serial_number",
    )


def get_citizen_by_raw_cnic(raw_cnic: str) -> NadraCitizen | None:
    normalized = normalize_cnic(raw_cnic)
    lookup_hash = compute_cnic_lookup_hash(normalized)
    return get_citizens_queryset().filter(cnic_lookup_hash=lookup_hash).first()


def get_election_voters_queryset() -> QuerySet[Voter]:
    return Voter.objects.select_related(
        "election",
        "citizen",
        "citizen__block_code",
        "na_election_constituency__constituency",
        "pa_election_constituency__constituency",
        "polling_assignment",
        "polling_assignment__na_polling_station__polling_station",
        "polling_assignment__pa_polling_station__polling_station",
        "created_by",
        "updated_by",
    ).order_by("-created_at")


def get_biometric_credentials_queryset() -> QuerySet[BiometricCredential]:
    return BiometricCredential.objects.select_related(
        "citizen",
        "created_by",
        "updated_by",
        "revoked_by",
    ).order_by("-created_at")


def get_block_serial_assignments_queryset() -> QuerySet[BlockSerialAssignment]:
    return BlockSerialAssignment.objects.select_related(
        "block_code",
        "citizen",
        "created_by",
        "updated_by",
    ).order_by("block_code__code", "serial_number")


def get_voters_summary() -> dict[str, Any]:
    """Server-aggregated citizen, biometric enrollment & materialized voter KPIs for Admin Portal (ADR-023)."""
    agg = NadraCitizen.objects.aggregate(
        total_citizens=Count("id"),
        disabled_citizens=Count("id", filter=Q(is_disabled=True)),
        deceased_citizens=Count("id", filter=Q(is_deceased=True)),
        eligible_mvp_citizens=Count(
            "id",
            filter=Q(is_disabled=True, is_deceased=False, civil_status=CivilStatus.ACTIVE),
        ),
    )
    enrolled_citizens = (
        BiometricCredential.objects.filter(revoked_at__isnull=True)
        .values("citizen_id")
        .distinct()
        .count()
    )
    total_materialized_voters = Voter.objects.count()
    return {
        "generated_at": timezone.now(),
        "total_citizens": agg["total_citizens"] or 0,
        "disabled_citizens": agg["disabled_citizens"] or 0,
        "deceased_citizens": agg["deceased_citizens"] or 0,
        "eligible_mvp_citizens": agg["eligible_mvp_citizens"] or 0,
        "enrolled_biometric_citizens": enrolled_citizens,
        "total_materialized_voters": total_materialized_voters,
    }
