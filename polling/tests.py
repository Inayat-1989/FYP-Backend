from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AdministrativeUser
from constituencies.models import BlockCode, Constituency, ElectionConstituency
from core.enums import AdminRole, AssemblyType, ElectionStatus
from elections.models import Election
from polling.selectors import resolve_polling_station_for_serial


def _make_manager() -> AdministrativeUser:
    user = AdministrativeUser.objects.create_user(
        username="poll_mgr",
        email="poll@example.com",
        password="StrongTestPassword123!",
        role=AdminRole.ELECTION_MANAGER,
    )
    user.set_pin("123456")
    user.save(update_fields=["pin_hash", "pin_updated_at"])
    return user


@pytest.mark.django_db
def test_non_overlapping_serial_ranges_resolution_and_freeze():
    manager = _make_manager()
    client = APIClient()
    client.force_authenticate(user=manager)

    now = timezone.now()
    election = Election.objects.create(
        code="POLL-2026",
        title="Polling Test",
        scheduled_start_at=now + timedelta(hours=1),
        scheduled_end_at=now + timedelta(hours=6),
        created_by=manager,
        updated_by=manager,
    )
    na = Constituency.objects.create(code="NA-140", name="NA 140", assembly_type=AssemblyType.NATIONAL, province="Punjab")
    pa = Constituency.objects.create(
        code="PP-170",
        name="PP 170",
        assembly_type=AssemblyType.PROVINCIAL,
        parent_na_constituency=na,
        province="Punjab",
    )
    ec_na = ElectionConstituency.objects.create(
        election=election,
        constituency=na,
        assembly_type=AssemblyType.NATIONAL,
        expected_eligible_voters=200,
    )
    ec_pa = ElectionConstituency.objects.create(
        election=election,
        constituency=pa,
        assembly_type=AssemblyType.PROVINCIAL,
        expected_eligible_voters=200,
    )
    block = BlockCode.objects.create(code="BLK-POLL-01", province="Punjab", city="Lahore")

    ps1 = client.post(
        "/api/v1/polling/",
        {"code": "PS-001", "name": "Govt Accessible School 1", "province": "Punjab", "city": "Lahore"},
        format="json",
    )
    ps2 = client.post(
        "/api/v1/polling/",
        {"code": "PS-002", "name": "Govt Accessible School 2", "province": "Punjab", "city": "Lahore"},
        format="json",
    )
    assert ps1.status_code == 201 and ps2.status_code == 201

    eps1 = client.post(
        "/api/v1/polling/election-stations/",
        {"election": str(election.id), "polling_station": ps1.json()["id"], "booth_count": 2},
        format="json",
    )
    eps2 = client.post(
        "/api/v1/polling/election-stations/",
        {"election": str(election.id), "polling_station": ps2.json()["id"], "booth_count": 2},
        format="json",
    )
    assert eps1.status_code == 201 and eps2.status_code == 201

    psc1_na = client.post(
        "/api/v1/polling/station-constituencies/",
        {"election_polling_station": eps1.json()["id"], "election_constituency": str(ec_na.id)},
        format="json",
    )
    psc2_na = client.post(
        "/api/v1/polling/station-constituencies/",
        {"election_polling_station": eps2.json()["id"], "election_constituency": str(ec_na.id)},
        format="json",
    )
    psc1_pa = client.post(
        "/api/v1/polling/station-constituencies/",
        {"election_polling_station": eps1.json()["id"], "election_constituency": str(ec_pa.id)},
        format="json",
    )
    assert psc1_na.status_code == 201 and psc2_na.status_code == 201 and psc1_pa.status_code == 201

    # Create non-overlapping 100-voter ranges [1-100] and [101-200] for NATIONAL
    r1 = client.post(
        "/api/v1/polling/serial-ranges/",
        {
            "polling_station_constituency": psc1_na.json()["id"],
            "block_code": str(block.id),
            "serial_start": 1,
            "serial_end": 100,
        },
        format="json",
    )
    assert r1.status_code == 201
    assert r1.json()["capacity"] == 100

    r2 = client.post(
        "/api/v1/polling/serial-ranges/",
        {
            "polling_station_constituency": psc2_na.json()["id"],
            "block_code": str(block.id),
            "serial_start": 101,
            "serial_end": 200,
        },
        format="json",
    )
    assert r2.status_code == 201

    # Overlapping range [100-150] on NATIONAL MUST return 409 OVERLAPPING_SERIAL_RANGE
    overlap = client.post(
        "/api/v1/polling/serial-ranges/",
        {
            "polling_station_constituency": psc2_na.json()["id"],
            "block_code": str(block.id),
            "serial_start": 100,
            "serial_end": 150,
        },
        format="json",
    )
    assert overlap.status_code == 409
    assert overlap.json()["error"]["code"] == "OVERLAPPING_SERIAL_RANGE"

    # Same [1-100] on PROVINCIAL assembly for same block is independent and allowed
    r1_pa = client.post(
        "/api/v1/polling/serial-ranges/",
        {
            "polling_station_constituency": psc1_pa.json()["id"],
            "block_code": str(block.id),
            "serial_start": 1,
            "serial_end": 100,
        },
        format="json",
    )
    assert r1_pa.status_code == 201

    # Selector resolves serial 42 -> PS-001 and serial 150 -> PS-002
    resolved_42 = resolve_polling_station_for_serial(
        election=election,
        block_code=block,
        assembly_type=AssemblyType.NATIONAL,
        serial_number=42,
    )
    resolved_150 = resolve_polling_station_for_serial(
        election=election,
        block_code=block,
        assembly_type=AssemblyType.NATIONAL,
        serial_number=150,
    )
    assert resolved_42 is not None
    assert resolved_42.polling_station_constituency.election_polling_station.polling_station.code == "PS-001"
    assert resolved_150 is not None
    assert resolved_150.polling_station_constituency.election_polling_station.polling_station.code == "PS-002"

    # Freeze blocks updating range; DELETE returns 405
    election.status = ElectionStatus.SCHEDULED
    election.save(update_fields=["status"])
    frozen = client.patch(
        f"/api/v1/polling/serial-ranges/{r1.json()['id']}/",
        {"serial_end": 90},
        format="json",
    )
    assert frozen.status_code == 400
    assert frozen.json()["error"]["code"] == "ELECTION_FROZEN"
    assert client.delete(f"/api/v1/polling/serial-ranges/{r1.json()['id']}/").status_code == 405
