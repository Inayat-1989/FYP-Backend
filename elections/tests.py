from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AdministrativeUser
from audit.models import AuditEvent
from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency
from core.enums import AdminRole, AssemblyType, ElectionStatus
from elections.models import Election, ElectionEvent


def _make_admin(username: str, role: str) -> AdministrativeUser:
    user = AdministrativeUser.objects.create_user(
        username=username,
        email=f"{username}@example.com",
        password="StrongTestPassword123!",
        role=role,
    )
    user.set_pin("123456")
    user.save(update_fields=["pin_hash", "pin_updated_at"])
    return user


def _build_reconciled_election(
    *,
    actor: AdministrativeUser,
    code: str,
    na_expected: int = 100,
    pa1_expected: int = 60,
    pa2_expected: int = 40,
    block1_na: int = 60,
    block1_pa: int = 60,
    block2_na: int = 40,
    block2_pa: int = 40,
) -> Election:
    now = timezone.now()
    election = Election.objects.create(
        code=code,
        title=f"Election {code}",
        timezone_name="Asia/Karachi",
        scheduled_start_at=now + timedelta(hours=1),
        scheduled_end_at=now + timedelta(hours=9),
        created_by=actor,
        updated_by=actor,
    )
    na, _ = Constituency.objects.get_or_create(
        code=f"NA-{code}",
        defaults={"name": f"National {code}", "assembly_type": AssemblyType.NATIONAL, "province": "Punjab"},
    )
    pa1, _ = Constituency.objects.get_or_create(
        code=f"PP-{code}-1",
        defaults={
            "name": f"Provincial 1 {code}",
            "assembly_type": AssemblyType.PROVINCIAL,
            "parent_na_constituency": na,
            "province": "Punjab",
        },
    )
    pa2, _ = Constituency.objects.get_or_create(
        code=f"PP-{code}-2",
        defaults={
            "name": f"Provincial 2 {code}",
            "assembly_type": AssemblyType.PROVINCIAL,
            "parent_na_constituency": na,
            "province": "Punjab",
        },
    )
    ec_na = ElectionConstituency.objects.create(
        election=election,
        constituency=na,
        assembly_type=AssemblyType.NATIONAL,
        expected_eligible_voters=na_expected,
        created_by=actor,
        updated_by=actor,
    )
    ec_pa1 = ElectionConstituency.objects.create(
        election=election,
        constituency=pa1,
        assembly_type=AssemblyType.PROVINCIAL,
        expected_eligible_voters=pa1_expected,
        created_by=actor,
        updated_by=actor,
    )
    ec_pa2 = ElectionConstituency.objects.create(
        election=election,
        constituency=pa2,
        assembly_type=AssemblyType.PROVINCIAL,
        expected_eligible_voters=pa2_expected,
        created_by=actor,
        updated_by=actor,
    )
    blk1, _ = BlockCode.objects.get_or_create(
        code=f"BLK-{code}-1",
        defaults={"province": "Punjab", "city": "Lahore"},
    )
    blk2, _ = BlockCode.objects.get_or_create(
        code=f"BLK-{code}-2",
        defaults={"province": "Punjab", "city": "Lahore"},
    )
    ElectionBlockMapping.objects.create(
        election=election,
        block_code=blk1,
        na_election_constituency=ec_na,
        pa_election_constituency=ec_pa1,
        na_voter_count=block1_na,
        pa_voter_count=block1_pa,
        created_by=actor,
        updated_by=actor,
    )
    ElectionBlockMapping.objects.create(
        election=election,
        block_code=blk2,
        na_election_constituency=ec_na,
        pa_election_constituency=ec_pa2,
        na_voter_count=block2_na,
        pa_voter_count=block2_pa,
        created_by=actor,
        updated_by=actor,
    )
    return election


@pytest.mark.django_db
def test_strict_na_vs_pa_reconciliation_blocks_and_unblocks_scheduling():
    manager = _make_admin("elec_mgr", AdminRole.ELECTION_MANAGER)
    client = APIClient()
    client.force_authenticate(user=manager)

    # Mismatched NA (100) vs child PA sum (60 + 30 = 90)
    election = _build_reconciled_election(
        actor=manager,
        code="RECON-1",
        na_expected=100,
        pa1_expected=60,
        pa2_expected=30,
        block2_na=30,
        block2_pa=30,
    )

    recon_resp = client.get(f"/api/v1/elections/{election.id}/reconciliation/")
    assert recon_resp.status_code == 200
    recon_data = recon_resp.json()
    assert recon_data["is_reconciled"] is False
    codes = {item["code"] for item in recon_data["discrepancies"]}
    assert "NA_PA_ELIGIBLE_COUNT_MISMATCH" in codes

    # Transition DRAFT -> SCHEDULED MUST be strictly blocked
    blocked = client.post(
        f"/api/v1/elections/{election.id}/transition/",
        {"target_status": ElectionStatus.SCHEDULED, "reason": "Try schedule with mismatch"},
        format="json",
    )
    assert blocked.status_code == 400
    assert blocked.json()["error"]["code"] == "RECONCILIATION_MISMATCH"
    assert AuditEvent.objects.filter(action="ELECTION_SCHEDULE_BLOCKED_RECONCILIATION").exists()
    election.refresh_from_db()
    assert election.status == ElectionStatus.DRAFT

    # Fix underlying PA constituency & block mapping counts
    pa2_ec = ElectionConstituency.objects.get(election=election, constituency__code="PP-RECON-1-2")
    assert client.patch(
        f"/api/v1/constituencies/election-constituencies/{pa2_ec.id}/",
        {"expected_eligible_voters": 40},
        format="json",
    ).status_code == 200

    blk2_map = ElectionBlockMapping.objects.get(election=election, block_code__code="BLK-RECON-1-2")
    assert client.patch(
        f"/api/v1/constituencies/block-mappings/{blk2_map.id}/",
        {"na_voter_count": 40, "pa_voter_count": 40},
        format="json",
    ).status_code == 200

    # Reconciliation now passes and scheduling succeeds & freezes election
    recon_ok = client.get(f"/api/v1/elections/{election.id}/reconciliation/")
    assert recon_ok.status_code == 200
    assert recon_ok.json()["is_reconciled"] is True

    scheduled = client.post(
        f"/api/v1/elections/{election.id}/transition/",
        {"target_status": ElectionStatus.SCHEDULED, "reason": "All counts reconciled"},
        format="json",
    )
    assert scheduled.status_code == 200, scheduled.json()
    assert scheduled.json()["status"] == ElectionStatus.SCHEDULED
    assert scheduled.json()["is_configuration_frozen"] is True
    assert scheduled.json()["frozen_at"] is not None

    # Configuration freeze blocks modifying Election or ElectionConstituency after SCHEDULED
    freeze_elec = client.patch(
        f"/api/v1/elections/{election.id}/",
        {"title": "Tampered After Schedule"},
        format="json",
    )
    assert freeze_elec.status_code == 400
    assert freeze_elec.json()["error"]["code"] == "ELECTION_FROZEN"

    freeze_ec = client.patch(
        f"/api/v1/constituencies/election-constituencies/{pa2_ec.id}/",
        {"expected_eligible_voters": 99},
        format="json",
    )
    assert freeze_ec.status_code == 400
    assert freeze_ec.json()["error"]["code"] == "ELECTION_FROZEN"


@pytest.mark.django_db
def test_single_open_election_db_constraint_and_lifecycle_transitions():
    manager = _make_admin("life_mgr", AdminRole.ELECTION_MANAGER)
    client = APIClient()
    client.force_authenticate(user=manager)

    e1 = _build_reconciled_election(actor=manager, code="OPEN-1")
    e2 = _build_reconciled_election(actor=manager, code="OPEN-2")

    # Schedule both elections
    assert client.post(f"/api/v1/elections/{e1.id}/transition/", {"target_status": ElectionStatus.SCHEDULED}, format="json").status_code == 200
    assert client.post(f"/api/v1/elections/{e2.id}/transition/", {"target_status": ElectionStatus.SCHEDULED}, format="json").status_code == 200

    # Open e1
    open1 = client.post(f"/api/v1/elections/{e1.id}/transition/", {"target_status": ElectionStatus.OPEN}, format="json")
    assert open1.status_code == 200
    assert open1.json()["status"] == ElectionStatus.OPEN

    # Attempting to open e2 concurrently returns 409 CONCURRENT_OPEN_ELECTION
    open2 = client.post(f"/api/v1/elections/{e2.id}/transition/", {"target_status": ElectionStatus.OPEN}, format="json")
    assert open2.status_code == 409
    assert open2.json()["error"]["code"] == "CONCURRENT_OPEN_ELECTION"

    # Direct DB constraint uq_single_open_election also enforces at most one OPEN election
    now = timezone.now()
    with pytest.raises(IntegrityError), transaction.atomic():
        Election.objects.create(
            code="DIRECT-OPEN-VIOLATION",
            title="Should Fail DB Constraint",
            status=ElectionStatus.OPEN,
            scheduled_start_at=now,
            scheduled_end_at=now + timedelta(hours=2),
        )

    # Suspend -> Reopen -> Close -> Tallying -> Certified
    for target in (
        ElectionStatus.SUSPENDED,
        ElectionStatus.OPEN,
        ElectionStatus.CLOSED,
        ElectionStatus.TALLYING,
        ElectionStatus.CERTIFIED,
    ):
        resp = client.post(f"/api/v1/elections/{e1.id}/transition/", {"target_status": target}, format="json")
        assert resp.status_code == 200, resp.json()
        assert resp.json()["status"] == target

    # Now e2 can open cleanly
    open2_ok = client.post(f"/api/v1/elections/{e2.id}/transition/", {"target_status": ElectionStatus.OPEN}, format="json")
    assert open2_ok.status_code == 200

    # Summary endpoint reflects active OPEN election
    summary = client.get("/api/v1/elections/summary/")
    assert summary.status_code == 200
    assert summary.json()["open_election_code"] == "OPEN-2"
    assert summary.json()["total_elections"] == 2

    # Immutable ElectionEvent timeline recorded all transitions
    events = client.get(f"/api/v1/elections/{e1.id}/events/")
    assert events.status_code == 200
    assert events.json()["count"] >= 6


@pytest.mark.django_db
@override_settings(MIN_ELECTION_LEAD_HOURS=24)
def test_configurable_lead_time_immutability_and_viewer_rbac():
    manager = _make_admin("lead_mgr", AdminRole.ELECTION_MANAGER)
    viewer = _make_admin("lead_viewer", AdminRole.VIEWER)

    mgr_client = APIClient()
    mgr_client.force_authenticate(user=manager)
    viewer_client = APIClient()
    viewer_client.force_authenticate(user=viewer)

    now = timezone.now()

    # Too soon (< 24 hours lead time) -> blocked
    too_soon = mgr_client.post(
        "/api/v1/elections/",
        {
            "code": "LEAD-FAIL",
            "title": "Too Soon",
            "scheduled_start_at": (now + timedelta(hours=2)).isoformat(),
            "scheduled_end_at": (now + timedelta(hours=10)).isoformat(),
        },
        format="json",
    )
    assert too_soon.status_code == 400
    assert too_soon.json()["error"]["code"] == "INSUFFICIENT_ELECTION_LEAD_TIME"

    # Valid (>= 24 hours lead time) -> created
    created = mgr_client.post(
        "/api/v1/elections/",
        {
            "code": "LEAD-OK",
            "title": "Future Election",
            "scheduled_start_at": (now + timedelta(hours=30)).isoformat(),
            "scheduled_end_at": (now + timedelta(hours=38)).isoformat(),
        },
        format="json",
    )
    assert created.status_code == 201, created.json()
    election_id = created.json()["id"]

    # VIEWER can read but cannot write or transition
    assert viewer_client.get("/api/v1/elections/").status_code == 200
    assert viewer_client.get(f"/api/v1/elections/{election_id}/reconciliation/").status_code == 200
    assert viewer_client.patch(f"/api/v1/elections/{election_id}/", {"title": "No"}, format="json").status_code == 403
    assert viewer_client.post(
        f"/api/v1/elections/{election_id}/transition/",
        {"target_status": ElectionStatus.CANCELLED},
        format="json",
    ).status_code == 403

    # Election DELETE is strictly blocked (405 DELETE_FORBIDDEN + ORM PermissionDenied)
    del_resp = mgr_client.delete(f"/api/v1/elections/{election_id}/")
    assert del_resp.status_code == 405
    assert del_resp.json()["error"]["code"] == "DELETE_FORBIDDEN"

    election_obj = Election.objects.get(id=election_id)
    with pytest.raises(PermissionDenied):
        election_obj.delete()

    # ElectionEvent is strictly immutable via API (405) and ORM
    ev = ElectionEvent.objects.filter(election=election_obj).first()
    assert ev is not None
    assert mgr_client.patch(f"/api/v1/elections/events/{ev.id}/", {"reason": "tamper"}, format="json").status_code == 405
    assert mgr_client.delete(f"/api/v1/elections/events/{ev.id}/").status_code == 405
    with pytest.raises(PermissionDenied):
        ev.delete()
