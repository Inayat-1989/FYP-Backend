import base64
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AdministrativeUser
from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency
from core.enums import AdminRole, AssemblyType, AuthMethod, BiometricProvider, ElectionStatus
from elections.models import Election
from polling.models import (
    ElectionPollingStation,
    PollingStation,
    PollingStationConstituency,
    PollingStationSerialRange,
)
from voters.models import BiometricCredential, NadraCitizen, Voter
from voters.utils import decrypt_cnic
from voting.models import VoterSession


def _make_manager(username: str = "voter_mgr") -> AdministrativeUser:
    user = AdministrativeUser.objects.create_user(
        username=username,
        email=f"{username}@evoting.local",
        password="StrongVoterMgrPassword123!",
        role=AdminRole.ELECTION_MANAGER,
    )
    user.set_pin("123456")
    user.save(update_fields=["pin_hash", "pin_updated_at"])
    return user


def _make_open_election_environment(*, actor: AdministrativeUser, code: str, block: BlockCode) -> Election:
    now = timezone.now()
    election = Election.objects.create(
        code=code,
        title=f"Accessible Election {code}",
        title_ur=f"الیکشن {code}",
        status=ElectionStatus.OPEN,
        scheduled_start_at=now - timedelta(minutes=10),
        scheduled_end_at=now + timedelta(hours=6),
        opened_at=now,
        frozen_at=now,
        created_by=actor,
        updated_by=actor,
    )
    na, _ = Constituency.objects.get_or_create(
        code=f"NA-{code}",
        defaults={"name": f"NA {code}", "assembly_type": AssemblyType.NATIONAL, "province": "Punjab"},
    )
    pa, _ = Constituency.objects.get_or_create(
        code=f"PP-{code}",
        defaults={
            "name": f"PP {code}",
            "assembly_type": AssemblyType.PROVINCIAL,
            "parent_na_constituency": na,
            "province": "Punjab",
        },
    )
    ec_na = ElectionConstituency.objects.create(
        election=election,
        constituency=na,
        assembly_type=AssemblyType.NATIONAL,
        expected_eligible_voters=100,
    )
    ec_pa = ElectionConstituency.objects.create(
        election=election,
        constituency=pa,
        assembly_type=AssemblyType.PROVINCIAL,
        expected_eligible_voters=100,
    )
    ElectionBlockMapping.objects.create(
        election=election,
        block_code=block,
        na_election_constituency=ec_na,
        pa_election_constituency=ec_pa,
        na_voter_count=100,
        pa_voter_count=100,
    )
    ps, _ = PollingStation.objects.get_or_create(
        code=f"PS-{code}",
        defaults={"name": f"Accessible Booth {code}", "province": "Punjab", "city": "Lahore"},
    )
    eps = ElectionPollingStation.objects.create(election=election, polling_station=ps, booth_count=2)
    psc_na = PollingStationConstituency.objects.create(election_polling_station=eps, election_constituency=ec_na)
    psc_pa = PollingStationConstituency.objects.create(election_polling_station=eps, election_constituency=ec_pa)
    PollingStationSerialRange.objects.create(
        election=election,
        polling_station_constituency=psc_na,
        block_code=block,
        serial_start=1,
        serial_end=100,
    )
    PollingStationSerialRange.objects.create(
        election=election,
        polling_station_constituency=psc_pa,
        block_code=block,
        serial_start=1,
        serial_end=100,
    )
    return election


def _sign_simulated_assertion(public_key: str, challenge_b64: str) -> str:
    return base64.urlsafe_b64encode(f"{public_key}:{challenge_b64}".encode()).decode("utf-8")


def _enroll_simulated_fingerprint(admin_client: APIClient, *, citizen_id: str, cred_id: str, pub_key: str) -> dict:
    opt_resp = admin_client.post(
        "/api/v1/voters/biometrics/register/options/",
        {"citizen": citizen_id},
        format="json",
    )
    assert opt_resp.status_code == 200, opt_resp.json()
    opt_data = opt_resp.json()
    assert opt_data["public_key_options"]["authenticatorSelection"]["residentKey"] == "required"
    assert opt_data["public_key_options"]["authenticatorSelection"]["authenticatorAttachment"] == "platform"
    assert opt_data["public_key_options"]["hints"] == ["client-device"]

    ver_resp = admin_client.post(
        "/api/v1/voters/biometrics/register/verify/",
        {
            "challenge_token": opt_data["challenge_token"],
            "biometric_provider": BiometricProvider.SIMULATED,
            "device_label": "Laptop Windows Hello Sensor",
            "credential": {
                "credential_id": cred_id,
                "public_key": pub_key,
                "challenge": opt_data["challenge"],
                "sign_count": 1,
            },
        },
        format="json",
    )
    assert ver_resp.status_code == 201, ver_resp.json()
    return ver_resp.json()


@pytest.mark.django_db
def test_dual_voter_auth_multi_election_isolation_and_timed_session_middleware():
    manager = _make_manager()
    admin_client = APIClient()
    admin_client.force_authenticate(user=manager)

    block = BlockCode.objects.create(code="BLK-VOT-01", province="Punjab", city="Lahore")
    election1 = _make_open_election_environment(actor=manager, code="E1-2026", block=block)

    # 1. Register disabled living citizen via Admin API (CNIC encrypted & masked)
    c_resp = admin_client.post(
        "/api/v1/voters/citizens/",
        {
            "cnic": "35202-1111111-1",
            "full_name": "Amina Tariq",
            "full_name_ur": "آمنہ طارق",
            "is_disabled": True,
            "is_deceased": False,
            "province": "Punjab",
            "city": "Lahore",
            "block_code": str(block.id),
            "serial_number": 25,
            "preferred_language": "ur",
        },
        format="json",
    )
    assert c_resp.status_code == 201, c_resp.json()
    citizen_data = c_resp.json()
    assert "cnic_encrypted" not in citizen_data
    assert "cnic_lookup_hash" not in citizen_data
    assert citizen_data["masked_cnic"].endswith("-1")
    citizen = NadraCitizen.objects.get(id=citizen_data["id"])
    assert decrypt_cnic(citizen.cnic_encrypted) == "3520211111111"

    # 2. Enroll permanent WebAuthn credential on NadraCitizen
    cred_id = "cred-amina-fp-001"
    pub_key = "pub-amina-cose-key"
    _enroll_simulated_fingerprint(admin_client, citizen_id=str(citizen.id), cred_id=cred_id, pub_key=pub_key)

    # 3. Pre-Voting Guidance returns bilingual TTS + ADR-022 tactile navigation hints
    booth = APIClient()
    guidance = booth.get("/api/v1/voters/auth/guidance/")
    assert guidance.status_code == 200
    g_data = guidance.json()
    assert g_data["has_open_election"] is True
    assert g_data["election_code"] == "E1-2026"
    assert len(g_data["navigation_hints"]) >= 5

    # 4. Fingerprint-First (Discoverable) Login -> materializes Voter + PollingAssignment + VoterSession
    fp_opt = booth.post(
        "/api/v1/voters/auth/options/",
        {"auth_method": AuthMethod.FINGERPRINT_FIRST},
        format="json",
    )
    assert fp_opt.status_code == 200
    fp_data = fp_opt.json()

    fp_verify = booth.post(
        "/api/v1/voters/auth/verify/",
        {
            "challenge_token": fp_data["challenge_token"],
            "biometric_provider": BiometricProvider.SIMULATED,
            "credential": {
                "credential_id": cred_id,
                "challenge": fp_data["challenge"],
                "simulated_signature": _sign_simulated_assertion(pub_key, fp_data["challenge"]),
                "sign_count": 2,
            },
        },
        format="json",
    )
    assert fp_verify.status_code == 200, fp_verify.json()
    login1 = fp_verify.json()
    assert login1["voter"]["election_code"] == "E1-2026"
    assert login1["voter"]["na_constituency_code"] == "NA-E1-2026"
    assert login1["voter"]["pa_constituency_code"] == "PP-E1-2026"
    assert login1["voter"]["na_polling_station_code"] == "PS-E1-2026"
    assert fp_verify.cookies["evoting_voter_session"]["httponly"] is True

    # TimedVoterSessionMiddleware allows /session/me/ while active
    voter_client = APIClient()
    voter_client.credentials(HTTP_AUTHORIZATION=f"Bearer {login1['access_token']}")
    me_resp = voter_client.get("/api/v1/voters/session/me/")
    assert me_resp.status_code == 200
    assert me_resp.json()["session"]["remaining_seconds"] > 0

    # Idle timeout -> TimedVoterSessionMiddleware rejects with 401 VOTER_SESSION_EXPIRED
    session_obj = VoterSession.objects.get(id=login1["session"]["id"])
    VoterSession.objects.filter(id=session_obj.id).update(last_activity_at=timezone.now() - timedelta(minutes=10))
    expired_resp = voter_client.get("/api/v1/voters/session/me/")
    assert expired_resp.status_code == 401
    assert expired_resp.json()["error"]["code"] == "VOTER_SESSION_EXPIRED"

    # 5. CNIC-First Login -> CNIC alone NEVER creates a session; valid fingerprint assertion required
    cnic_opt = booth.post(
        "/api/v1/voters/auth/options/",
        {"auth_method": AuthMethod.CNIC_FIRST, "cnic": "35202-1111111-1"},
        format="json",
    )
    assert cnic_opt.status_code == 200
    cnic_data = cnic_opt.json()

    # Replay stale sign_count=2 MUST be rejected (401 BIOMETRIC_REPLAY_DETECTED)
    replay = booth.post(
        "/api/v1/voters/auth/verify/",
        {
            "challenge_token": cnic_data["challenge_token"],
            "biometric_provider": BiometricProvider.SIMULATED,
            "credential": {
                "credential_id": cred_id,
                "challenge": cnic_data["challenge"],
                "simulated_signature": _sign_simulated_assertion(pub_key, cnic_data["challenge"]),
                "sign_count": 2,
            },
        },
        format="json",
    )
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "BIOMETRIC_REPLAY_DETECTED"

    # Advancing sign_count=3 succeeds
    cnic_ok = booth.post(
        "/api/v1/voters/auth/verify/",
        {
            "challenge_token": cnic_data["challenge_token"],
            "biometric_provider": BiometricProvider.SIMULATED,
            "credential": {
                "credential_id": cred_id,
                "challenge": cnic_data["challenge"],
                "simulated_signature": _sign_simulated_assertion(pub_key, cnic_data["challenge"]),
                "sign_count": 3,
            },
        },
        format="json",
    )
    assert cnic_ok.status_code == 200
    voter_client2 = APIClient()
    voter_client2.credentials(HTTP_AUTHORIZATION=f"Bearer {cnic_ok.json()['access_token']}")
    assert voter_client2.post("/api/v1/voters/session/logout/").status_code == 200
    assert voter_client2.get("/api/v1/voters/session/me/").status_code == 401

    # 6. Multi-Election Voter Isolation (DEC-005): Close E1, Open E2 -> SAME fingerprint creates 2nd Voter row!
    election1.status = ElectionStatus.CLOSED
    election1.save(update_fields=["status"])
    _make_open_election_environment(actor=manager, code="E2-2027", block=block)

    e2_opt = booth.post(
        "/api/v1/voters/auth/options/",
        {"auth_method": AuthMethod.FINGERPRINT_FIRST},
        format="json",
    ).json()
    e2_ok = booth.post(
        "/api/v1/voters/auth/verify/",
        {
            "challenge_token": e2_opt["challenge_token"],
            "biometric_provider": BiometricProvider.SIMULATED,
            "credential": {
                "credential_id": cred_id,
                "challenge": e2_opt["challenge"],
                "simulated_signature": _sign_simulated_assertion(pub_key, e2_opt["challenge"]),
                "sign_count": 4,
            },
        },
        format="json",
    )
    assert e2_ok.status_code == 200
    assert e2_ok.json()["voter"]["election_code"] == "E2-2027"
    assert Voter.objects.filter(citizen=citizen).count() == 2


@pytest.mark.django_db
def test_deceased_non_disabled_blocks_and_voter_immutability():
    manager = _make_manager("elig_mgr")
    admin_client = APIClient()
    admin_client.force_authenticate(user=manager)
    block = BlockCode.objects.create(code="BLK-ELIG-01", province="Punjab", city="Lahore")
    _make_open_election_environment(actor=manager, code="ELIG-2026", block=block)

    # Deceased citizen
    deceased = admin_client.post(
        "/api/v1/voters/citizens/",
        {
            "cnic": "35202-2222222-2",
            "full_name": "Deceased Citizen",
            "is_disabled": True,
            "is_deceased": True,
            "province": "Punjab",
            "city": "Lahore",
            "block_code": str(block.id),
            "serial_number": 10,
        },
        format="json",
    ).json()

    # Non-disabled citizen (MVP blocked)
    non_disabled = admin_client.post(
        "/api/v1/voters/citizens/",
        {
            "cnic": "35202-3333333-3",
            "full_name": "Non-Disabled Citizen",
            "is_disabled": False,
            "is_deceased": False,
            "province": "Punjab",
            "city": "Lahore",
            "block_code": str(block.id),
            "serial_number": 11,
        },
        format="json",
    ).json()

    # Living disabled citizen
    eligible = admin_client.post(
        "/api/v1/voters/citizens/",
        {
            "cnic": "35202-4444444-4",
            "full_name": "Eligible Citizen",
            "is_disabled": True,
            "is_deceased": False,
            "province": "Punjab",
            "city": "Lahore",
            "block_code": str(block.id),
            "serial_number": 12,
        },
        format="json",
    ).json()

    booth = APIClient()
    r_dec = booth.post(
        "/api/v1/voters/auth/options/",
        {"auth_method": AuthMethod.CNIC_FIRST, "cnic": "35202-2222222-2"},
        format="json",
    )
    assert r_dec.status_code == 403
    assert r_dec.json()["error"]["code"] == "CITIZEN_DECEASED"

    r_nondis = booth.post(
        "/api/v1/voters/auth/options/",
        {"auth_method": AuthMethod.CNIC_FIRST, "cnic": "35202-3333333-3"},
        format="json",
    )
    assert r_nondis.status_code == 403
    assert r_nondis.json()["error"]["code"] == "CITIZEN_NOT_DISABLED_MVP"

    # Enroll eligible citizen, log in, then mark them deceased -> active session immediately revoked!
    cred = _enroll_simulated_fingerprint(
        admin_client,
        citizen_id=eligible["id"],
        cred_id="cred-elig-01",
        pub_key="pub-elig-01",
    )
    opt = booth.post("/api/v1/voters/auth/options/", {"auth_method": AuthMethod.FINGERPRINT_FIRST}, format="json").json()
    ver = booth.post(
        "/api/v1/voters/auth/verify/",
        {
            "challenge_token": opt["challenge_token"],
            "biometric_provider": BiometricProvider.SIMULATED,
            "credential": {
                "credential_id": "cred-elig-01",
                "challenge": opt["challenge"],
                "simulated_signature": _sign_simulated_assertion("pub-elig-01", opt["challenge"]),
                "sign_count": 2,
            },
        },
        format="json",
    )
    assert ver.status_code == 200
    voter_id = ver.json()["voter"]["id"]
    v_client = APIClient()
    v_client.credentials(HTTP_AUTHORIZATION=f"Bearer {ver.json()['access_token']}")
    assert v_client.get("/api/v1/voters/session/me/").status_code == 200

    # Mark deceased via admin PATCH -> active VoterSession is auto-revoked!
    assert admin_client.patch(f"/api/v1/voters/citizens/{eligible['id']}/", {"is_deceased": True}, format="json").status_code == 200
    assert v_client.get("/api/v1/voters/session/me/").status_code == 401

    # DELETE strictly forbidden on NadraCitizen, Voter, BiometricCredential at API & ORM layers
    assert admin_client.delete(f"/api/v1/voters/citizens/{deceased['id']}/").status_code == 405
    assert admin_client.delete(f"/api/v1/voters/election-voters/{voter_id}/").status_code == 405
    assert admin_client.delete(f"/api/v1/voters/credentials/{cred['id']}/").status_code == 405
    assert non_disabled["is_eligible_for_mvp_voting"] is False

    with pytest.raises(PermissionDenied):
        NadraCitizen.objects.get(id=deceased["id"]).delete()
    with pytest.raises(PermissionDenied):
        Voter.objects.get(id=voter_id).delete()
    with pytest.raises(PermissionDenied):
        BiometricCredential.objects.get(id=cred["id"]).delete()

    # Summary KPI endpoint returns accurate aggregates
    summary = admin_client.get("/api/v1/voters/summary/")
    assert summary.status_code == 200
    assert summary.json()["total_citizens"] == 3
    assert summary.json()["deceased_citizens"] == 2
    assert summary.json()["total_materialized_voters"] == 1


@pytest.mark.django_db
def test_voter_tts_endpoint_disk_caches_and_validates_requests(monkeypatch, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    call_count = {"n": 0}

    async def fake_edge_tts(*, text, voice, rate):
        call_count["n"] += 1
        return f"FAKE_NEURAL_MP3:{voice}:{text}".encode()

    monkeypatch.setattr("voters.views._synthesize_edge_tts_bytes", fake_edge_tts)

    booth = APIClient()
    # First request synthesizes via neural TTS and caches MP3 on disk
    r1 = booth.post("/api/v1/voters/auth/tts/", {"text": "پانچ", "lang": "ur"}, format="json")
    assert r1.status_code == 200
    assert r1["Content-Type"] == "audio/mpeg"
    assert r1.content.startswith(b"FAKE_NEURAL_MP3:ur-PK-UzmaNeural:")
    assert call_count["n"] == 1

    # Second identical request hits disk cache without re-invoking TTS
    r2 = booth.post("/api/v1/voters/auth/tts/", {"text": "پانچ", "lang": "ur"}, format="json")
    assert r2.status_code == 200
    assert r2.content == r1.content
    assert call_count["n"] == 1

    # Invalid language returns structured JSON 400
    bad = booth.post("/api/v1/voters/auth/tts/", {"text": "hi", "lang": "fr"}, format="json")
    assert bad.status_code == 400
    assert "error" in bad.json()
