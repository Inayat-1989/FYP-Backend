from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.utils import timezone

from accounts.authentication import hash_session_token
from accounts.models import AdministrativeUser
from accounts.services import generate_numeric_otp, mask_email
from candidates.services import build_bilingual_candidate_tts
from core.enums import ADMIN_ROLE_RANK, AdminRole
from core.exceptions import DomainError, PreconditionFailedError
from core.resilience import execute_with_retry
from core.validators import (
    compute_cnic_lookup_hash,
    normalize_cnic,
    validate_admin_pin,
    validate_csv_file_extension,
)
from elections.services import validate_election_schedule
from polling.models import PollingStationSerialRange


@pytest.mark.unit
@pytest.mark.parametrize("valid_pin", ["1234", "000000", "98765432"])
def test_unit_validate_admin_pin_accepts_4_to_8_digits(valid_pin: str):
    validate_admin_pin(valid_pin)


@pytest.mark.unit
@pytest.mark.parametrize("invalid_pin", ["", "123", "123456789", "12ab", "12-34", "abcd"])
def test_unit_validate_admin_pin_rejects_malformed_values(invalid_pin: str):
    with pytest.raises(ValidationError):
        validate_admin_pin(invalid_pin)


@pytest.mark.unit
def test_unit_cnic_normalization_and_hmac_consistency():
    cleaned = normalize_cnic(" 35202-1234567-9 ")
    assert cleaned == "3520212345679"
    assert len(compute_cnic_lookup_hash(cleaned)) == 64
    assert compute_cnic_lookup_hash(cleaned) == compute_cnic_lookup_hash("3520212345679")
    assert compute_cnic_lookup_hash(cleaned) != compute_cnic_lookup_hash("3520212345678")

    with pytest.raises(ValidationError):
        normalize_cnic("35202-12345-X")


@pytest.mark.unit
def test_unit_csv_extension_validator():
    validate_csv_file_extension("voters_2026.CSV")
    for bad in ("voters.xlsx", "voters.json", "voters.txt", "no_extension"):
        with pytest.raises(ValidationError):
            validate_csv_file_extension(bad)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw_email", "expected"),
    [
        ("admin@example.com", "a***n@example.com"),
        ("ab@example.com", "a*@example.com"),
        ("a@example.com", "a*@example.com"),
        ("not-an-email", "***"),
    ],
)
def test_unit_mask_email_variants(raw_email: str, expected: str):
    assert mask_email(raw_email) == expected


@pytest.mark.unit
def test_unit_otp_generator_and_token_hash():
    otps = {generate_numeric_otp(6) for _ in range(25)}
    assert all(len(code) == 6 and code.isdigit() for code in otps)
    assert len(otps) > 1
    assert len(hash_session_token("sample-opaque-token")) == 64
    assert hash_session_token("a") != hash_session_token("b")


@pytest.mark.unit
def test_unit_4_tier_role_hierarchy_matrix():
    assert (
        ADMIN_ROLE_RANK[AdminRole.CREATOR_SUPERUSER]
        > ADMIN_ROLE_RANK[AdminRole.SUPER_ADMIN]
        > ADMIN_ROLE_RANK[AdminRole.ELECTION_MANAGER]
        > ADMIN_ROLE_RANK[AdminRole.VIEWER]
    )

    creator = AdministrativeUser(username="c", email="c@x.com", role=AdminRole.CREATOR_SUPERUSER)
    super_admin = AdministrativeUser(username="s", email="s@x.com", role=AdminRole.SUPER_ADMIN)
    manager = AdministrativeUser(username="m", email="m@x.com", role=AdminRole.ELECTION_MANAGER)
    viewer = AdministrativeUser(username="v", email="v@x.com", role=AdminRole.VIEWER)

    for role in AdminRole.values:
        assert creator.can_manage_role(role) is True
        assert manager.can_manage_role(role) is False
        assert viewer.can_manage_role(role) is False

    assert super_admin.can_manage_role(AdminRole.CREATOR_SUPERUSER) is False
    assert super_admin.can_manage_role(AdminRole.SUPER_ADMIN) is False
    assert super_admin.can_manage_role(AdminRole.ELECTION_MANAGER) is True
    assert super_admin.can_manage_role(AdminRole.VIEWER) is True


@pytest.mark.unit
def test_unit_bilingual_candidate_tts_builder_party_and_independent():
    cand = SimpleNamespace(full_name="Bilal Khan", full_name_ur="بلال خان")
    party = SimpleNamespace(name="Unity Party", name_ur="اتحاد پارٹی")
    sym = SimpleNamespace(
        name="Scale",
        name_ur="ترازو",
        tts_label="Balance Scale",
        tts_label_ur="ترازو",
        accessible_description="A golden balance scale.",
        accessible_description_ur="سنہری ترازو۔",
    )

    with_party = build_bilingual_candidate_tts(ballot_position=2, candidate=cand, party=party, symbol=sym)
    assert "Option 2: Bilal Khan, Unity Party, symbol Balance Scale." == with_party["tts_label"]
    assert "آپشن 2: بلال خان" in with_party["tts_label_ur"]
    assert "Spacebar" in with_party["confirmation_prompt"]
    assert "درمیان والا بڑا بٹن" in with_party["confirmation_prompt_ur"]

    indep = build_bilingual_candidate_tts(ballot_position=3, candidate=cand, party=None, symbol=sym)
    assert "Independent" in indep["tts_label"]
    assert "آزاد امیدوار" in indep["tts_label_ur"]


@pytest.mark.unit
def test_unit_schedule_validation_and_serial_range_capacity():
    now = timezone.now()
    validate_election_schedule(
        scheduled_start_at=now + timedelta(hours=1),
        scheduled_end_at=now + timedelta(hours=5),
        timezone_name="Asia/Karachi",
        enforce_lead_time=False,
    )

    with pytest.raises(DomainError) as bad_tz:
        validate_election_schedule(
            scheduled_start_at=now + timedelta(hours=1),
            scheduled_end_at=now + timedelta(hours=5),
            timezone_name="Mars/Olympus_Mons",
        )
    assert bad_tz.value.error_code == "INVALID_TIMEZONE"

    with pytest.raises(DomainError) as bad_window:
        validate_election_schedule(
            scheduled_start_at=now + timedelta(hours=5),
            scheduled_end_at=now + timedelta(hours=1),
            timezone_name="UTC",
        )
    assert bad_window.value.error_code == "INVALID_SCHEDULE_WINDOW"

    with override_settings(MIN_ELECTION_LEAD_HOURS=24), pytest.raises(PreconditionFailedError) as bad_lead:
        validate_election_schedule(
            scheduled_start_at=now + timedelta(hours=2),
            scheduled_end_at=now + timedelta(hours=10),
            timezone_name="UTC",
            enforce_lead_time=True,
        )
    assert bad_lead.value.error_code == "INSUFFICIENT_ELECTION_LEAD_TIME"

    rng = PollingStationSerialRange(serial_start=101, serial_end=200)
    assert rng.capacity == 100


@pytest.mark.unit
def test_unit_execute_with_retry_handles_invalid_max_attempts_and_fallback():
    with pytest.raises(ValueError, match="max_attempts"):
        execute_with_retry(lambda: 1, operation_name="invalid", retryable_exceptions=(RuntimeError,), max_attempts=0)

    attempts = {"n": 0}

    def always_fail():
        attempts["n"] += 1
        raise TimeoutError("down")

    result = execute_with_retry(
        always_fail,
        operation_name="fallback_check",
        retryable_exceptions=(TimeoutError,),
        max_attempts=2,
        base_delay_seconds=0.0,
        fallback=lambda exc: f"recovered:{type(exc).__name__}",
    )
    assert attempts["n"] == 2
    assert result == "recovered:TimeoutError"
