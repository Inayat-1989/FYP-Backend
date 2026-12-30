import re
from datetime import timedelta

import pytest
from django.core import mail
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from constituencies.models import BlockCode
from core.enums import AdminRole, AssemblyType, ElectionStatus
from elections.models import Election
from polling.selectors import resolve_polling_station_for_serial


def _login_via_3_layers(client: APIClient, *, identifier: str, password: str, pin: str) -> str:
    mail.outbox.clear()
    s1 = client.post(
        "/api/v1/accounts/auth/login/password/",
        {"identifier": identifier, "password": password},
        format="json",
    )
    assert s1.status_code == 200, s1.json()
    challenge_token = s1.json()["challenge_token"]
    otp_match = re.search(r"\b(\d{6})\b", mail.outbox[-1].body)
    assert otp_match is not None
    otp_code = otp_match.group(1)

    s2 = client.post(
        "/api/v1/accounts/auth/login/otp/",
        {"challenge_token": challenge_token, "otp_code": otp_code},
        format="json",
    )
    assert s2.status_code == 200, s2.json()

    s3 = client.post(
        "/api/v1/accounts/auth/login/pin/",
        {"challenge_token": challenge_token, "pin": pin},
        format="json",
    )
    assert s3.status_code == 200, s3.json()
    token = s3.json()["access_token"]
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return token


@pytest.mark.integration
@pytest.mark.django_db
def test_integration_end_to_end_sprint2_and_sprint3_electoral_lifecycle():
    # 1. Bootstrap CREATOR_SUPERUSER and complete 3-layer login
    call_command(
        "bootstrap_admin",
        username="int_creator",
        email="int_creator@evoting.local",
        otp_email="int_creator_otp@evoting.local",
        password="CreatorIntPassword123!",
        pin="112233",
        role=AdminRole.CREATOR_SUPERUSER,
    )
    creator_client = APIClient()
    _login_via_3_layers(
        creator_client,
        identifier="int_creator",
        password="CreatorIntPassword123!",
        pin="112233",
    )

    # 2. CREATOR creates SUPER_ADMIN; SUPER_ADMIN logs in via 3 layers and creates ELECTION_MANAGER + VIEWER
    r_super = creator_client.post(
        "/api/v1/accounts/admins/",
        {
            "username": "int_super",
            "email": "int_super@evoting.local",
            "role": AdminRole.SUPER_ADMIN,
            "password": "SuperIntPassword123!",
            "pin": "223344",
        },
        format="json",
    )
    assert r_super.status_code == 201

    super_client = APIClient()
    _login_via_3_layers(super_client, identifier="int_super", password="SuperIntPassword123!", pin="223344")

    assert (
        super_client.post(
            "/api/v1/accounts/admins/",
            {
                "username": "int_mgr",
                "email": "int_mgr@evoting.local",
                "role": AdminRole.ELECTION_MANAGER,
                "password": "MgrIntPassword123!",
                "pin": "334455",
            },
            format="json",
        ).status_code
        == 201
    )
    assert (
        super_client.post(
            "/api/v1/accounts/admins/",
            {
                "username": "int_viewer",
                "email": "int_viewer@evoting.local",
                "role": AdminRole.VIEWER,
                "password": "ViewerIntPassword123!",
                "pin": "445566",
            },
            format="json",
        ).status_code
        == 201
    )

    mgr_client = APIClient()
    _login_via_3_layers(mgr_client, identifier="int_mgr", password="MgrIntPassword123!", pin="334455")

    viewer_client = APIClient()
    _login_via_3_layers(viewer_client, identifier="int_viewer", password="ViewerIntPassword123!", pin="445566")

    # 3. SUPER_ADMIN creates election, NA/PA hierarchy, blocks, mappings (initially mismatched), candidates, polling
    # (while ELECTION_MANAGER additions queue via 202 Maker-Checker per US-019 AC #2)
    now = timezone.now()
    mgr_queued_elec = mgr_client.post(
        "/api/v1/elections/",
        {
            "code": "INT-GE-MGR-QUEUE",
            "title": "Manager Queued Election",
            "timezone_name": "Asia/Karachi",
            "scheduled_start_at": (now + timedelta(minutes=10)).isoformat(),
            "scheduled_end_at": (now + timedelta(hours=8)).isoformat(),
        },
        format="json",
    )
    assert mgr_queued_elec.status_code == 202

    elec_resp = super_client.post(
        "/api/v1/elections/",
        {
            "code": "INT-GE-2026",
            "title": "Integration General Election 2026",
            "title_ur": "انٹیگریشن عام انتخابات 2026",
            "timezone_name": "Asia/Karachi",
            "scheduled_start_at": (now + timedelta(minutes=10)).isoformat(),
            "scheduled_end_at": (now + timedelta(hours=8)).isoformat(),
        },
        format="json",
    )
    assert elec_resp.status_code == 201
    eid = elec_resp.json()["id"]

    na_id = super_client.post(
        "/api/v1/constituencies/",
        {"code": "NA-201", "name": "Lahore Central", "assembly_type": AssemblyType.NATIONAL, "province": "Punjab"},
        format="json",
    ).json()["id"]
    pa1_id = super_client.post(
        "/api/v1/constituencies/",
        {
            "code": "PP-201-A",
            "name": "Lahore Central A",
            "assembly_type": AssemblyType.PROVINCIAL,
            "parent_na_constituency": na_id,
            "province": "Punjab",
        },
        format="json",
    ).json()["id"]
    pa2_id = super_client.post(
        "/api/v1/constituencies/",
        {
            "code": "PP-201-B",
            "name": "Lahore Central B",
            "assembly_type": AssemblyType.PROVINCIAL,
            "parent_na_constituency": na_id,
            "province": "Punjab",
        },
        format="json",
    ).json()["id"]

    blk1_id = super_client.post(
        "/api/v1/constituencies/blocks/",
        {"code": "BLK-INT-01", "province": "Punjab", "city": "Lahore"},
        format="json",
    ).json()["id"]
    blk2_id = super_client.post(
        "/api/v1/constituencies/blocks/",
        {"code": "BLK-INT-02", "province": "Punjab", "city": "Lahore"},
        format="json",
    ).json()["id"]

    ec_na_id = mgr_client.post(
        "/api/v1/constituencies/election-constituencies/",
        {"election": eid, "constituency": na_id, "expected_eligible_voters": 200},
        format="json",
    ).json()["id"]
    ec_pa1_id = mgr_client.post(
        "/api/v1/constituencies/election-constituencies/",
        {"election": eid, "constituency": pa1_id, "expected_eligible_voters": 100},
        format="json",
    ).json()["id"]
    ec_pa2_id = mgr_client.post(
        "/api/v1/constituencies/election-constituencies/",
        {"election": eid, "constituency": pa2_id, "expected_eligible_voters": 90},
        format="json",
    ).json()["id"]

    mgr_client.post(
        "/api/v1/constituencies/block-mappings/",
        {
            "election": eid,
            "block_code": blk1_id,
            "na_election_constituency": ec_na_id,
            "pa_election_constituency": ec_pa1_id,
            "na_voter_count": 100,
            "pa_voter_count": 100,
        },
        format="json",
    )
    bm2_id = mgr_client.post(
        "/api/v1/constituencies/block-mappings/",
        {
            "election": eid,
            "block_code": blk2_id,
            "na_election_constituency": ec_na_id,
            "pa_election_constituency": ec_pa2_id,
            "na_voter_count": 100,
            "pa_voter_count": 90,
        },
        format="json",
    ).json()["id"]

    # 4. Nominate bilingual candidates & set up polling stations with non-overlapping 100-voter ranges
    party_id = super_client.post(
        "/api/v1/candidates/parties/",
        {"code": "INTP", "name": "Integration Party", "name_ur": "انٹیگریشن پارٹی"},
        format="json",
    ).json()["id"]
    sym_id = super_client.post(
        "/api/v1/candidates/symbols/",
        {
            "code": "SYM-CRESCENT",
            "name": "Crescent",
            "tts_label": "Silver Crescent",
            "tts_label_ur": "ہلال",
            "accessible_description": "A silver crescent moon symbol.",
        },
        format="json",
    ).json()["id"]
    cand_id = super_client.post(
        "/api/v1/candidates/",
        {"full_name": "Zainab Noor", "full_name_ur": "زینب نور", "party": party_id},
        format="json",
    ).json()["id"]
    nom_resp = mgr_client.post(
        "/api/v1/candidates/nominations/",
        {"election_constituency": ec_na_id, "candidate": cand_id, "symbol": sym_id, "ballot_position": 1},
        format="json",
    )
    assert nom_resp.status_code == 201
    assert "Zainab Noor" in nom_resp.json()["tts_label"]
    assert "زینب نور" in nom_resp.json()["tts_label_ur"]

    ps1_id = super_client.post(
        "/api/v1/polling/",
        {"code": "PS-INT-01", "name": "Accessible Center 1", "province": "Punjab", "city": "Lahore"},
        format="json",
    ).json()["id"]
    eps1_id = mgr_client.post(
        "/api/v1/polling/election-stations/",
        {"election": eid, "polling_station": ps1_id, "booth_count": 3},
        format="json",
    ).json()["id"]
    psc_na_id = mgr_client.post(
        "/api/v1/polling/station-constituencies/",
        {"election_polling_station": eps1_id, "election_constituency": ec_na_id},
        format="json",
    ).json()["id"]
    assert (
        mgr_client.post(
            "/api/v1/polling/serial-ranges/",
            {
                "polling_station_constituency": psc_na_id,
                "block_code": blk1_id,
                "serial_start": 1,
                "serial_end": 100,
            },
            format="json",
        ).status_code
        == 201
    )
    resolved = resolve_polling_station_for_serial(
        election=Election.objects.get(id=eid),
        block_code=BlockCode.objects.get(id=blk1_id),
        assembly_type=AssemblyType.NATIONAL,
        serial_number=55,
    )
    assert resolved is not None

    # 5. Reconciliation blocks scheduling until counts match; then full lifecycle completes
    assert (
        mgr_client.post(
            f"/api/v1/elections/{eid}/transition/",
            {"target_status": ElectionStatus.SCHEDULED},
            format="json",
        ).status_code
        == 400
    )

    assert (
        mgr_client.patch(
            f"/api/v1/constituencies/election-constituencies/{ec_pa2_id}/",
            {"expected_eligible_voters": 100},
            format="json",
        ).status_code
        == 200
    )
    assert (
        mgr_client.patch(
            f"/api/v1/constituencies/block-mappings/{bm2_id}/",
            {"pa_voter_count": 100},
            format="json",
        ).status_code
        == 200
    )

    for target in (
        ElectionStatus.SCHEDULED,
        ElectionStatus.OPEN,
        ElectionStatus.SUSPENDED,
        ElectionStatus.OPEN,
        ElectionStatus.CLOSED,
        ElectionStatus.TALLYING,
        ElectionStatus.CERTIFIED,
    ):
        # Maker-Checker (F2-86): ELECTION_MANAGER submits transition -> 202 Pending Approval -> SUPER_ADMIN approves
        tr = mgr_client.post(
            f"/api/v1/elections/{eid}/transition/",
            {"target_status": target, "reason": f"Integration step -> {target}"},
            format="json",
        )
        assert tr.status_code == 202, tr.json()
        approval_id = tr.json()["approval_request"]["id"]
        approved = super_client.post(
            f"/api/v1/governance/approvals/{approval_id}/approve/",
            {"review_note": f"Approved -> {target}"},
            format="json",
        )
        assert approved.status_code == 200, approved.json()

    # 6. VIEWER reads certified election, reconciliation, summary & events; CREATOR checks governance analytics & audit
    assert viewer_client.get(f"/api/v1/elections/{eid}/").json()["status"] == ElectionStatus.CERTIFIED
    assert viewer_client.get(f"/api/v1/elections/{eid}/reconciliation/").json()["is_reconciled"] is True
    assert viewer_client.get("/api/v1/elections/summary/").json()["total_elections"] == 1
    assert viewer_client.get(f"/api/v1/elections/{eid}/events/").json()["count"] == 8

    dash = creator_client.get("/api/v1/accounts/dashboard/summary/")
    assert dash.status_code == 200
    assert dash.json()["total_admins"] == 4
    assert creator_client.get("/api/v1/audit/events/").json()["count"] >= 15
