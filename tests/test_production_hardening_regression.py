"""Permanent regression tests for all production-hardening, security, ballot-secrecy,
Maker-Checker, CSV conservation, voters, throttling, and TTS/bilingual fixes.
"""
from __future__ import annotations

import base64
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AdministrativeUser
from audit.models import AuditEvent
from blind_crypto.services import blind_token, generate_random_ballot_token, unblind_signature
from candidates.models import ElectoralSymbol, PoliticalParty
from constituencies.models import BlockCode
from core.enums import AdminRole, AssemblyType, AuthMethod, BiometricProvider, ElectionStatus
from core.throttling import NamedScopeRateThrottle
from elections.models import Election, EligibleVoterSnapshot
from voters.models import BiometricCredential, NadraCitizen
from voters.views import VoterTtsAudioView
from voting.models import AnonymousBallot
from voting.views import AnonymousBallotCastView, BallotAuthorizationView

pytestmark = pytest.mark.django_db


def _make_authed_client(username: str, role: str) -> tuple[AdministrativeUser, APIClient]:
    user = AdministrativeUser.objects.create_user(
        username=username,
        email=f"{username}@evoting.local",
        password="StrongRegPassword!2026",
        role=role,
    )
    user.set_pin("246810")
    user.save(update_fields=["pin_hash", "pin_updated_at"])
    client = APIClient()
    client.force_authenticate(user=user)
    return user, client


def _seed_reconciled_csv_election(super_client: APIClient, suffix: str) -> dict[str, str]:
    now = timezone.now()
    el = super_client.post(
        "/api/v1/elections/",
        {
            "code": f"REG-{suffix}",
            "title": f"Regression Election {suffix}",
            "title_ur": "ریگریشن الیکشن",
            "scheduled_start_at": (now + timedelta(minutes=1)).isoformat(),
            "scheduled_end_at": (now + timedelta(hours=6)).isoformat(),
            "timezone_name": "Asia/Karachi",
        },
        format="json",
    )
    assert el.status_code == 201, el.json()
    eid = el.json()["id"]
    blk_code = f"BLK-REG-{suffix}"
    BlockCode.objects.get_or_create(code=blk_code, defaults={"province": "Punjab", "city": "Lahore"})

    steps = [
        (
            "CONSTITUENCIES",
            f"01_{suffix}.csv",
            eid,
            "code,name,name_ur,assembly_type,parent_na_code,province,district,expected_eligible_voters\n"
            f"NA-R{suffix},NA R{suffix},قومی,NATIONAL,,Punjab,Lahore,10\n"
            f"PP-R{suffix},PA R{suffix},صوبائی,PROVINCIAL,NA-R{suffix},Punjab,Lahore,10\n",
        ),
        (
            "BLOCK_MAPPINGS",
            f"02_{suffix}.csv",
            eid,
            "block_code,na_constituency_code,pa_constituency_code,na_voter_count,pa_voter_count\n"
            f"{blk_code},NA-R{suffix},PP-R{suffix},10,10\n",
        ),
        (
            "PARTIES",
            f"03_{suffix}.csv",
            None,
            "code,name,name_ur,short_name,symbol_code,symbol_name,symbol_name_ur\n"
            f"PR1-{suffix},Reg Party 1 {suffix},پارٹی ایک,RP1,SR1-{suffix},Star {suffix},ستارہ\n",
        ),
        (
            "CANDIDATES",
            f"04_{suffix}.csv",
            eid,
            "constituency_code,full_name,full_name_ur,party_code,symbol_code,ballot_position\n"
            f"NA-R{suffix},Cand NA {suffix},امیدوار قومی,PR1-{suffix},SR1-{suffix},1\n"
            f"PP-R{suffix},Cand PA {suffix},امیدوار صوبائی,PR1-{suffix},SR1-{suffix},1\n",
        ),
        (
            "POLLING_STATIONS",
            f"05_{suffix}.csv",
            eid,
            "code,name,name_ur,province,city,address,is_accessible_venue,booth_count,constituency_code\n"
            f"PSN-R{suffix},Center NA,سینٹر,Punjab,Lahore,MT,true,1,NA-R{suffix}\n"
            f"PSP-R{suffix},Center PA,سینٹر,Punjab,Lahore,MT,true,1,PP-R{suffix}\n",
        ),
        (
            "SERIAL_RANGES",
            f"06_{suffix}.csv",
            eid,
            "polling_station_code,constituency_code,block_code,serial_start,serial_end\n"
            f"PSN-R{suffix},NA-R{suffix},{blk_code},1,100\n"
            f"PSP-R{suffix},PP-R{suffix},{blk_code},1,100\n",
        ),
        (
            "NADRA_CITIZENS",
            f"07_{suffix}.csv",
            None,
            "cnic,full_name,full_name_ur,province,city,block_code,serial_number,is_disabled,is_deceased,preferred_language\n"
            f"35202-1212121-1,Reg Voter {suffix},ووٹر,Punjab,Lahore,{blk_code},1,true,false,ur\n",
        ),
    ]
    nadra_id = ""
    nadra_path = ""
    for imp_type, fname, imp_eid, content in steps:
        payload: dict[str, object] = {"import_type": imp_type, "filename": fname, "csv_content": content}
        if imp_eid:
            payload["election"] = imp_eid
        up = super_client.post("/api/v1/imports/upload/", payload, format="json")
        assert up.status_code == 201, up.json()
        rec = up.json()
        prom = super_client.post(f"/api/v1/imports/{rec['id']}/promote/")
        assert prom.status_code == 200, prom.json()
        if imp_type == "NADRA_CITIZENS":
            nadra_id = rec["id"]
            nadra_path = rec["stored_file_path"]
    return {"election_id": eid, "block_code": blk_code, "nadra_import_id": nadra_id, "nadra_path": nadra_path}


def test_private_csv_storage_blocks_public_media_and_audits_super_admin_download(settings, tmp_path):
    """Issue #1: Raw NADRA CSVs live outside public MEDIA_ROOT, 404 on /media/, and require SUPER_ADMIN+ download."""
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.PRIVATE_IMPORTS_ROOT = tmp_path / "private_imports"
    _, sc = _make_authed_client("reg1_sa", AdminRole.SUPER_ADMIN)
    _, vc = _make_authed_client("reg1_viewer", AdminRole.VIEWER)

    ctx = _seed_reconciled_csv_election(sc, "PII1")
    stored_path = ctx["nadra_path"]

    assert (Path(settings.PRIVATE_IMPORTS_ROOT) / stored_path).exists()
    assert not (Path(settings.MEDIA_ROOT) / stored_path).exists()

    # Public /media/ strictly blocks imports/ and traversal attempts
    anon = APIClient()
    assert anon.get(f"/media/{stored_path}").status_code == 404
    assert anon.get("/media/../private_imports/test.csv").status_code == 404

    # VIEWER sees masked path & gets 403 on download
    v_detail = vc.get(f"/api/v1/imports/{ctx['nadra_import_id']}/")
    assert v_detail.status_code == 200
    assert v_detail.json()["stored_file_path"] == "***RESTRICTED***"
    assert vc.get(f"/api/v1/imports/{ctx['nadra_import_id']}/download/").status_code == 403

    # SUPER_ADMIN download returns CSV and emits DATA_IMPORT_DOWNLOADED audit event
    dl = sc.get(f"/api/v1/imports/{ctx['nadra_import_id']}/download/")
    assert dl.status_code == 200
    assert "text/csv" in dl.headers.get("Content-Type", "")
    assert AuditEvent.objects.filter(action="DATA_IMPORT_DOWNLOADED", resource_id=ctx["nadra_import_id"]).exists()


def test_maker_checker_blocks_mass_assignment_and_frozen_citizen_mutation(settings, tmp_path):
    """Issues #2 & #3: Block Election.status mass-assignment and re-enforce election freeze on citizen execution."""
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.PRIVATE_IMPORTS_ROOT = tmp_path / "private_imports"
    _, sc = _make_authed_client("reg2_sa", AdminRole.SUPER_ADMIN)
    _, mc = _make_authed_client("reg2_mgr", AdminRole.ELECTION_MANAGER)

    ctx = _seed_reconciled_csv_election(sc, "MC2")
    eid = ctx["election_id"]

    # 1. Mass-assignment attempt jumping Election.status -> CERTIFIED MUST fail with 400 INVALID_APPROVAL_FIELDS
    r_mass = mc.post(
        "/api/v1/governance/approvals/",
        {
            "request_type": "MASTER_UPDATE",
            "target_model": "Election",
            "target_id": eid,
            "target_label": "Status Jump",
            "proposed_payload": {"status": "CERTIFIED"},
            "reason": "Security regression probe",
        },
        format="json",
    )
    assert r_mass.status_code == 400
    assert r_mass.json()["error"]["code"] == "INVALID_APPROVAL_FIELDS"
    assert Election.objects.get(id=eid).status == ElectionStatus.DRAFT

    # 2. Stale queued citizen mutation approved AFTER election seals/opens MUST be blocked by freeze
    citizen = NadraCitizen.objects.get(full_name="Reg Voter MC2")
    r_q = mc.patch(f"/api/v1/voters/citizens/{citizen.id}/", {"full_name": "Tampered", "is_disabled": False}, format="json")
    assert r_q.status_code == 202
    req_id = r_q.json()["approval_request"]["id"]

    assert sc.post(f"/api/v1/elections/{eid}/transition/", {"target_status": "SCHEDULED", "reason": "Seal"}, format="json").status_code == 200
    assert sc.post(f"/api/v1/elections/{eid}/transition/", {"target_status": "OPEN", "reason": "Open"}, format="json").status_code == 200

    r_app = sc.post(f"/api/v1/governance/approvals/{req_id}/approve/", {"review_note": "Stale"}, format="json")
    assert r_app.status_code in {400, 409}
    citizen.refresh_from_db()
    assert citizen.full_name == "Reg Voter MC2" and citizen.is_disabled is True


def test_maker_checker_manager_multipart_party_and_symbol_staging_and_cleanup(settings, tmp_path):
    """Issues #6 & #9: Manager multipart PATCH stages media cleanly (no 500) and applies on approval or cleans up on reject."""
    settings.MEDIA_ROOT = tmp_path / "media"
    sa, sc = _make_authed_client("reg6_sa", AdminRole.SUPER_ADMIN)
    _, mc = _make_authed_client("reg6_mgr", AdminRole.ELECTION_MANAGER)

    party = PoliticalParty.objects.create(code="P6R", name="Party 6", created_by=sa)
    sym = ElectoralSymbol.objects.create(code="S6R", name="Symbol 6", created_by=sa)

    flag_svg = SimpleUploadedFile("flag6.svg", b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10" fill="green"/></svg>', content_type="image/svg+xml")
    r_p = mc.patch(f"/api/v1/candidates/parties/{party.id}/", {"name": "Party 6 Approved", "flag_image": flag_svg}, format="multipart")
    assert r_p.status_code == 202
    assert "_staged_upload_path" not in str(r_p.json())
    p_req_id = r_p.json()["approval_request"]["id"]

    r_p_ok = sc.post(f"/api/v1/governance/approvals/{p_req_id}/approve/", {"review_note": "Looks good"}, format="json")
    assert r_p_ok.status_code == 200
    party.refresh_from_db()
    assert party.name == "Party 6 Approved"
    assert party.flag_image and party.flag_image.name.startswith("party_flags/")

    sym_svg = SimpleUploadedFile("sym6.svg", b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><circle cx="5" cy="5" r="4"/></svg>', content_type="image/svg+xml")
    r_s = mc.patch(f"/api/v1/candidates/symbols/{sym.id}/", {"name": "Symbol 6 Rejected", "symbol_image": sym_svg}, format="multipart")
    assert r_s.status_code == 202
    s_req_id = r_s.json()["approval_request"]["id"]
    assert sc.post(f"/api/v1/governance/approvals/{s_req_id}/reject/", {"review_note": "Rejected artwork"}, format="json").status_code == 200
    staged_dir = Path(settings.MEDIA_ROOT) / "_staged_uploads"
    assert not staged_dir.exists() or list(staged_dir.iterdir()) == []


def test_ballot_minute_bucketing_and_mid_election_csv_conservation_guard(settings, tmp_path):
    """Issues #4 & #5: AnonymousBallot timestamps are minute-bucketed; mid-election NADRA CSV cannot inflate sealed block."""
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.PRIVATE_IMPORTS_ROOT = tmp_path / "private_imports"
    _, sc = _make_authed_client("reg4_sa", AdminRole.SUPER_ADMIN)

    ctx = _seed_reconciled_csv_election(sc, "BK4")
    eid = ctx["election_id"]
    assert sc.post(f"/api/v1/elections/{eid}/transition/", {"target_status": "SCHEDULED", "reason": "Seal"}, format="json").status_code == 200
    assert sc.post(f"/api/v1/elections/{eid}/transition/", {"target_status": "OPEN", "reason": "Open"}, format="json").status_code == 200

    assert EligibleVoterSnapshot.objects.get(election_id=eid, assembly_type=AssemblyType.NATIONAL).eligible_disabled_citizens_count == 1

    # Mid-election CSV adding a new disabled citizen to sealed block MUST be blocked with 409 ELECTION_SEALED_BLOCK_FROZEN
    up = sc.post(
        "/api/v1/imports/upload/",
        {
            "import_type": "NADRA_CITIZENS",
            "filename": "mid_block.csv",
            "csv_content": (
                "cnic,full_name,full_name_ur,province,city,block_code,serial_number,is_disabled,is_deceased,preferred_language\n"
                f"35202-9898989-7,Mid Voter,مڈ ووٹر,Punjab,Lahore,{ctx['block_code']},5,true,false,ur\n"
            ),
        },
        format="json",
    )
    assert up.status_code == 201
    prom = sc.post(f"/api/v1/imports/{up.json()['id']}/promote/")
    assert prom.status_code == 409
    assert prom.json()["error"]["code"] == "ELECTION_SEALED_BLOCK_FROZEN"

    # Cast genuine blind-signed ballot and verify minute-bucketed timestamps across cast_at, created_at, updated_at
    citizen = NadraCitizen.objects.get(full_name="Reg Voter BK4")
    reg_o = sc.post("/api/v1/voters/biometrics/register/options/", {"citizen": str(citizen.id)}, format="json").json()
    sc.post(
        "/api/v1/voters/biometrics/register/verify/",
        {
            "challenge_token": reg_o["challenge_token"],
            "biometric_provider": BiometricProvider.SIMULATED,
            "device_label": "Sensor",
            "credential": {"credential_id": "cred-reg4", "challenge": reg_o["challenge"], "public_key": "pub-reg4", "sign_count": 1},
        },
        format="json",
    )
    pub = APIClient()
    ao = pub.post("/api/v1/voters/auth/options/", {"auth_method": AuthMethod.CNIC_FIRST, "cnic": "35202-1212121-1"}, format="json").json()
    av = pub.post(
        "/api/v1/voters/auth/verify/",
        {
            "challenge_token": ao["challenge_token"],
            "biometric_provider": BiometricProvider.SIMULATED,
            "credential": {
                "credential_id": "cred-reg4",
                "challenge": ao["challenge"],
                "simulated_signature": base64.urlsafe_b64encode(f"pub-reg4:{ao['challenge']}".encode()).decode(),
                "sign_count": 2,
            },
        },
        format="json",
    )
    vc = APIClient()
    vc.credentials(HTTP_AUTHORIZATION=f"Bearer {av.json()['access_token']}")
    na_meta = vc.get("/api/v1/voting/ballots/me/").json()["national_ballot"]
    tok = generate_random_ballot_token()
    blinded, r_hex = blind_token(token_hex=tok, n_hex=na_meta["signing_public_key"]["public_modulus_hex"], e=na_meta["signing_public_key"]["public_exponent"])
    auth_r = vc.post("/api/v1/voting/authorizations/", {"assembly_type": "NATIONAL", "blinded_token_hex": blinded}, format="json")
    assert auth_r.status_code == 200
    sig = unblind_signature(blinded_sig_hex=auth_r.json()["blinded_signature_hex"], r_hex=r_hex, n_hex=na_meta["signing_public_key"]["public_modulus_hex"])
    cast_r = pub.post(
        "/api/v1/voting/ballots/",
        {
            "election_constituency": na_meta["election_constituency_id"],
            "election_candidate": na_meta["candidates"][0]["id"],
            "token_hex": tok,
            "unblinded_signature_hex": sig,
        },
        format="json",
    )
    assert cast_r.status_code == 201
    ballot = AnonymousBallot.objects.get(election_id=eid, assembly_type=AssemblyType.NATIONAL)
    for ts in (ballot.cast_at, ballot.created_at, ballot.updated_at):
        assert ts.second == 0 and ts.microsecond == 0


def test_soft_delete_reregistration_revocation_audit_created_by_throttling_tts_cache_and_urdu_errors(settings, tmp_path):
    """Issues #7, #8, #16, #18, #22, #26: Consolidated invariants verification."""
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.PRIVATE_IMPORTS_ROOT = tmp_path / "private_imports"
    sa_a, sc_a = _make_authed_client("reg8_a", AdminRole.SUPER_ADMIN)
    _, sc_b = _make_authed_client("reg8_b", AdminRole.SUPER_ADMIN)

    # 1. Soft-deleted citizen releases CNIC & (block_code, serial_number) cleanly
    blk = BlockCode.objects.create(code="BLK-REG8", province="Punjab", city="Lahore")
    c1 = sc_a.post(
        "/api/v1/voters/citizens/",
        {
            "cnic": "35202-6565656-1",
            "full_name": "Soft Del One",
            "full_name_ur": "حذف ون",
            "province": "Punjab",
            "city": "Lahore",
            "block_code": str(blk.id),
            "serial_number": 9,
            "is_disabled": True,
        },
        format="json",
    )
    assert c1.status_code == 201
    assert sc_a.post(f"/api/v1/voters/citizens/{c1.json()['id']}/soft-delete/", {"reason": "Cleanup"}, format="json").status_code == 200

    c2 = sc_a.post(
        "/api/v1/voters/citizens/",
        {
            "cnic": "35202-6565656-1",
            "full_name": "Soft Del Restored",
            "full_name_ur": "دوبارہ",
            "province": "Punjab",
            "city": "Lahore",
            "block_code": str(blk.id),
            "serial_number": 9,
            "is_disabled": True,
        },
        format="json",
    )
    assert c2.status_code == 201

    # 2. BiometricCredential.revoke() records revoked_by & revocation_reason (ADR-024)
    cred = BiometricCredential.objects.create(
        citizen_id=c2.json()["id"],
        credential_id="cred-reg8-rev",
        public_key="pub-reg8",
        biometric_provider=BiometricProvider.SIMULATED,
    )
    rev = sc_a.post(f"/api/v1/voters/credentials/{cred.id}/revoke/", {"reason": "Lost hardware token"}, format="json")
    assert rev.status_code == 200
    cred.refresh_from_db()
    assert cred.revoked_by_id == sa_a.id
    assert cred.revocation_reason == "Lost hardware token"

    # 3. CSV re-upload preserves original created_by
    party = PoliticalParty.objects.create(code="PR8", name="Orig P8", created_by=sa_a)
    up = sc_b.post(
        "/api/v1/imports/upload/",
        {
            "import_type": "PARTIES",
            "filename": "p8.csv",
            "csv_content": "code,name,name_ur,short_name,symbol_code,symbol_name,symbol_name_ur\nPR8,Renamed P8,نیا,RP8,S8,Cup,کپ\n",
        },
        format="json",
    )
    assert up.status_code == 201
    assert sc_b.post(f"/api/v1/imports/{up.json()['id']}/promote/").status_code == 200
    party.refresh_from_db()
    assert party.created_by_id == sa_a.id

    # 4. Active named throttling on TTS & ballot endpoints
    for view_cls in (VoterTtsAudioView, BallotAuthorizationView, AnonymousBallotCastView):
        assert any(issubclass(cls, NamedScopeRateThrottle) for cls in view_cls.throttle_classes)

    # 5. TTS preserves public, max-age=86400 & X-TTS-Voice
    pub = APIClient()
    with patch("voters.views.synthesize_or_load_tts_mp3", return_value=b"ID3fakemp3"):
        tts_r = pub.post("/api/v1/voters/auth/tts/", {"text": "سلام", "lang": "ur"}, format="json")
    assert tts_r.status_code == 200
    assert "max-age=86400" in tts_r.headers.get("Cache-Control", "")
    assert "no-store" not in tts_r.headers.get("Cache-Control", "")
    assert tts_r.headers.get("X-TTS-Voice") == "ur-PK-UzmaNeural"

    # 6. Voter session middleware emits Urdu accessible_message_ur
    for hdrs in ({}, {"HTTP_AUTHORIZATION": "Bearer invalid-token-reg8"}):
        r_sess = pub.get("/api/v1/voting/ballots/me/", **hdrs)
        assert r_sess.status_code == 401
        err = r_sess.json()["error"]
        assert any("\u0600" <= ch <= "\u06ff" for ch in (err.get("accessible_message_ur") or ""))
