from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AdministrativeUser
from constituencies.models import BlockCode, Constituency, ElectionConstituency
from core.enums import AdminRole, AssemblyType
from elections.models import Election


def _make_manager() -> AdministrativeUser:
    user = AdministrativeUser.objects.create_user(
        username="geo_mgr",
        email="geo@example.com",
        password="StrongTestPassword123!",
        role=AdminRole.ELECTION_MANAGER,
    )
    user.set_pin("123456")
    user.save(update_fields=["pin_hash", "pin_updated_at"])
    return user


@pytest.mark.django_db
def test_constituency_hierarchy_block_mappings_search_and_immutability():
    manager = _make_manager()
    client = APIClient()
    client.force_authenticate(user=manager)

    # Create NA-128 & NA-129
    na1 = client.post(
        "/api/v1/constituencies/",
        {"code": "NA-128", "name": "Lahore XII", "assembly_type": AssemblyType.NATIONAL, "province": "Punjab"},
        format="json",
    )
    assert na1.status_code == 201
    na1_id = na1.json()["id"]

    na2 = client.post(
        "/api/v1/constituencies/",
        {"code": "NA-129", "name": "Lahore XIII", "assembly_type": AssemblyType.NATIONAL, "province": "Punjab"},
        format="json",
    )
    assert na2.status_code == 201
    na2_id = na2.json()["id"]

    # NA constituency cannot have a parent_na_constituency
    bad_na = client.post(
        "/api/v1/constituencies/",
        {
            "code": "NA-999",
            "name": "Invalid NA",
            "assembly_type": AssemblyType.NATIONAL,
            "parent_na_constituency": na1_id,
            "province": "Punjab",
        },
        format="json",
    )
    assert bad_na.status_code == 400
    assert bad_na.json()["error"]["code"] == "INVALID_CONSTITUENCY_HIERARCHY"

    # Create PA under NA-128
    pa1 = client.post(
        "/api/v1/constituencies/",
        {
            "code": "PP-160",
            "name": "Lahore PP-160",
            "assembly_type": AssemblyType.PROVINCIAL,
            "parent_na_constituency": na1_id,
            "province": "Punjab",
        },
        format="json",
    )
    assert pa1.status_code == 201
    pa1_id = pa1.json()["id"]

    # Create block code & DRAFT election
    blk = client.post(
        "/api/v1/constituencies/blocks/",
        {"code": "BLK-35202-01", "province": "Punjab", "city": "Lahore"},
        format="json",
    )
    assert blk.status_code == 201
    blk_id = blk.json()["id"]

    now = timezone.now()
    election = Election.objects.create(
        code="GEO-2026",
        title="Geo Test",
        scheduled_start_at=now + timedelta(hours=1),
        scheduled_end_at=now + timedelta(hours=6),
        created_by=manager,
        updated_by=manager,
    )

    ec_na1 = client.post(
        "/api/v1/constituencies/election-constituencies/",
        {"election": str(election.id), "constituency": na1_id, "expected_eligible_voters": 50},
        format="json",
    )
    ec_na2 = client.post(
        "/api/v1/constituencies/election-constituencies/",
        {"election": str(election.id), "constituency": na2_id, "expected_eligible_voters": 50},
        format="json",
    )
    ec_pa1 = client.post(
        "/api/v1/constituencies/election-constituencies/",
        {"election": str(election.id), "constituency": pa1_id, "expected_eligible_voters": 50},
        format="json",
    )
    assert ec_na1.status_code == 201
    assert ec_na2.status_code == 201
    assert ec_pa1.status_code == 201

    # Mapping PA-160 (child of NA-128) against NA-129 MUST fail with NA_PA_HIERARCHY_MISMATCH
    bad_map = client.post(
        "/api/v1/constituencies/block-mappings/",
        {
            "election": str(election.id),
            "block_code": blk_id,
            "na_election_constituency": ec_na2.json()["id"],
            "pa_election_constituency": ec_pa1.json()["id"],
            "na_voter_count": 50,
            "pa_voter_count": 50,
        },
        format="json",
    )
    assert bad_map.status_code == 400
    assert bad_map.json()["error"]["code"] == "NA_PA_HIERARCHY_MISMATCH"

    # Correct mapping succeeds; duplicate returns 409
    good_map = client.post(
        "/api/v1/constituencies/block-mappings/",
        {
            "election": str(election.id),
            "block_code": blk_id,
            "na_election_constituency": ec_na1.json()["id"],
            "pa_election_constituency": ec_pa1.json()["id"],
            "na_voter_count": 50,
            "pa_voter_count": 50,
        },
        format="json",
    )
    assert good_map.status_code == 201

    dup_map = client.post(
        "/api/v1/constituencies/block-mappings/",
        {
            "election": str(election.id),
            "block_code": blk_id,
            "na_election_constituency": ec_na1.json()["id"],
            "pa_election_constituency": ec_pa1.json()["id"],
            "na_voter_count": 50,
            "pa_voter_count": 50,
        },
        format="json",
    )
    assert dup_map.status_code == 409
    assert dup_map.json()["error"]["code"] == "DUPLICATE_BLOCK_MAPPING"

    # Paginated search works
    search_resp = client.get("/api/v1/constituencies/?search=NA-128&page_size=10")
    assert search_resp.status_code == 200
    assert search_resp.json()["count"] == 1
    assert search_resp.json()["page_size"] == 10

    # DELETE forbidden at API and ORM layers
    assert client.delete(f"/api/v1/constituencies/{na1_id}/").status_code == 405
    with pytest.raises(PermissionDenied):
        Constituency.objects.get(id=na1_id).delete()
    with pytest.raises(PermissionDenied):
        BlockCode.objects.get(id=blk_id).delete()
    with pytest.raises(PermissionDenied):
        ElectionConstituency.objects.get(id=ec_na1.json()["id"]).delete()
