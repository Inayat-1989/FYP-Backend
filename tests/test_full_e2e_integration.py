"""Full-system end-to-end integration test suite (EVOT-65, EVOT-66, EVOT-67, EVOT-73)."""

import base64
import hashlib
import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.conf import settings
from django.core import mail
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AdministrativeUser, AdminSession
from audit.models import AuditEvent
from blind_crypto.services import (
    blind_token,
    generate_random_ballot_token,
    unblind_signature,
)
from constituencies.models import BlockCode
from core.enums import AdminRole, AssemblyType, AuthMethod, BiometricProvider, ElectionStatus
from voters.models import NadraCitizen, ParticipationStage
from voting.models import AnonymousBallot, VoterSession


def _complete_3_layer_admin_login(client: APIClient, *, identifier: str, password: str, pin: str) -> dict:
    mail.outbox.clear()
    step1 = client.post(
        "/api/v1/accounts/auth/login/password/",
        {"identifier": identifier, "password": password},
        format="json",
    )
    assert step1.status_code == 200, step1.json()
    challenge_token = step1.json()["challenge_token"]
    assert len(mail.outbox) == 1
    otp_match = re.search(r"\b(\d{6})\b", mail.outbox[0].body)
    assert otp_match is not None
    otp_code = otp_match.group(1)

    step2 = client.post(
        "/api/v1/accounts/auth/login/otp/",
        {"challenge_token": challenge_token, "otp_code": otp_code},
        format="json",
    )
    assert step2.status_code == 200, step2.json()

    step3 = client.post(
        "/api/v1/accounts/auth/login/pin/",
        {"challenge_token": challenge_token, "pin": pin},
        format="json",
    )
    assert step3.status_code == 200, step3.json()
    return step3.json()


def _upload_and_promote_csv(
    client: APIClient,
    *,
    import_type: str,
    filename: str,
    csv_content: str,
    election_id: str | None = None,
) -> dict:
    payload: dict[str, object] = {
        "import_type": import_type,
        "filename": filename,
        "csv_content": csv_content,
        "notes": f"E2E dry-run {import_type}",
    }
    if election_id:
        payload["election"] = election_id
    up = client.post("/api/v1/imports/upload/", payload, format="json")
    assert up.status_code == 201, up.json()
    rec = up.json()
    assert rec["status"] == "VALIDATED", rec
    assert rec["error_rows"] == 0, rec

    # Verify permanent private retention on disk (outside public MEDIA_ROOT) + SHA-256 match (ADR-018)
    stored_abs = Path(settings.PRIVATE_IMPORTS_ROOT) / rec["stored_file_path"]
    assert stored_abs.exists()
    assert not (Path(settings.MEDIA_ROOT) / rec["stored_file_path"]).exists()
    assert hashlib.sha256(stored_abs.read_bytes()).hexdigest() == rec["file_sha256"]

    prom = client.post(f"/api/v1/imports/{rec['id']}/promote/")
    assert prom.status_code == 200, prom.json()
    assert prom.json()["status"] == "PROMOTED"
    return prom.json()


@pytest.mark.django_db
def test_e2e_admin_access_and_refresh_token_rotation_lifecycle():
    """EVOT-65: 15m Access + 8h Refresh token issuance, expiry, atomic rotation, replay block & revocation."""
    admin = AdministrativeUser.objects.create_user(
        username="e2e_super",
        email="e2e_super@evoting.local",
        password="StrongE2EPassword!2026",
        role=AdminRole.SUPER_ADMIN,
    )
    admin.set_pin("246810")
    admin.save(update_fields=["pin_hash", "pin_updated_at"])

    client = APIClient()
    login_data = _complete_3_layer_admin_login(
        client,
        identifier="e2e_super",
        password="StrongE2EPassword!2026",
        pin="246810",
    )
    access_1 = login_data["access_token"]
    refresh_1 = login_data["refresh_token"]
    assert access_1
    assert refresh_1
    assert login_data["access_expires_at"]
    assert login_data["expires_at"]

    # 1. Valid access token succeeds
    authed = APIClient()
    authed.credentials(HTTP_AUTHORIZATION=f"Bearer {access_1}")
    me_ok = authed.get("/api/v1/accounts/auth/me/")
    assert me_ok.status_code == 200
    assert me_ok.json()["user"]["username"] == "e2e_super"

    # 2. Simulate 15m access token expiry (session itself still within 8h window)
    session = AdminSession.objects.get(id=login_data["session_id"])
    session.access_expires_at = timezone.now() - timedelta(seconds=5)
    session.save(update_fields=["access_expires_at", "updated_at"])

    me_expired = authed.get("/api/v1/accounts/auth/me/")
    assert me_expired.status_code == 401
    assert me_expired.json()["error"]["code"] == "ADMIN_ACCESS_TOKEN_EXPIRED"

    # 3. Rotate tokens via POST /api/v1/accounts/auth/refresh/
    ref_client = APIClient()
    refreshed = ref_client.post(
        "/api/v1/accounts/auth/refresh/",
        {"refresh_token": refresh_1},
        format="json",
    )
    assert refreshed.status_code == 200, refreshed.json()
    access_2 = refreshed.json()["access_token"]
    refresh_2 = refreshed.json()["refresh_token"]
    assert access_2 != access_1
    assert refresh_2 != refresh_1

    # 4. Old refresh token cannot be replayed
    replay = ref_client.post(
        "/api/v1/accounts/auth/refresh/",
        {"refresh_token": refresh_1},
        format="json",
    )
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "INVALID_REFRESH_TOKEN"

    # 5. Rotated access token works seamlessly
    authed.credentials(HTTP_AUTHORIZATION=f"Bearer {access_2}")
    assert authed.get("/api/v1/accounts/auth/me/").status_code == 200

    # 6. Logout revokes session -> rotated refresh token is now rejected
    assert authed.post("/api/v1/accounts/auth/logout/").status_code == 200
    after_logout = ref_client.post(
        "/api/v1/accounts/auth/refresh/",
        {"refresh_token": refresh_2},
        format="json",
    )
    assert after_logout.status_code == 401
    assert after_logout.json()["error"]["code"] == "ADMIN_SESSION_REVOKED"


@pytest.mark.django_db
def test_e2e_complete_fyp_defense_dry_run_from_csv_to_certified_tallies(settings, tmp_path):
    """EVOT-66, EVOT-67, EVOT-73: Full lifecycle from CSV setup through RSA voting to certified tallies."""
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.PRIVATE_IMPORTS_ROOT = tmp_path / "private_imports"
    manager = AdministrativeUser.objects.create_user(
        username="e2e_manager",
        email="e2e_manager@evoting.local",
        password="StrongManagerPassword!2026",
        role=AdminRole.SUPER_ADMIN,
    )
    manager.set_pin("135790")
    manager.save(update_fields=["pin_hash", "pin_updated_at"])

    login_client = APIClient()
    auth_payload = _complete_3_layer_admin_login(
        login_client,
        identifier="e2e_manager",
        password="StrongManagerPassword!2026",
        pin="135790",
    )
    mgr = APIClient()
    mgr.credentials(HTTP_AUTHORIZATION=f"Bearer {auth_payload['access_token']}")

    # 1. Create DRAFT Election
    now = timezone.now()
    el_resp = mgr.post(
        "/api/v1/elections/",
        {
            "code": "E2E-DEFENSE-2026",
            "title": "FYP Defense End-to-End General Election",
            "title_ur": "عام انتخابات اینڈ ٹو اینڈ ٹیسٹ",
            "scheduled_start_at": (now + timedelta(minutes=1)).isoformat(),
            "scheduled_end_at": (now + timedelta(hours=6)).isoformat(),
            "timezone_name": "Asia/Karachi",
        },
        format="json",
    )
    assert el_resp.status_code == 201, el_resp.json()
    election_id = el_resp.json()["id"]

    # 2. Seed Block Code + Upload & Promote ALL ECP & NADRA CSVs
    BlockCode.objects.create(code="BLK-E2E-01", province="Punjab", city="Lahore", district="Lahore")

    _upload_and_promote_csv(
        mgr,
        import_type="CONSTITUENCIES",
        filename="e2e_constituencies.csv",
        election_id=election_id,
        csv_content=(
            "code,name,name_ur,assembly_type,parent_na_code,province,district,expected_eligible_voters\n"
            "NA-E2E-1,Lahore NA One,لاہور قومی ایک,NATIONAL,,Punjab,Lahore,20\n"
            "PP-E2E-1,Lahore PA One,لاہور صوبائی ایک,PROVINCIAL,NA-E2E-1,Punjab,Lahore,20\n"
        ),
    )

    # First upload MISMATCHED block mapping -> must BLOCK DRAFT -> SCHEDULED!
    _upload_and_promote_csv(
        mgr,
        import_type="BLOCK_MAPPINGS",
        filename="e2e_mappings_mismatch.csv",
        election_id=election_id,
        csv_content=(
            "block_code,na_constituency_code,pa_constituency_code,na_voter_count,pa_voter_count\n"
            "BLK-E2E-01,NA-E2E-1,PP-E2E-1,20,15\n"
        ),
    )
    blocked_schedule = mgr.post(
        f"/api/v1/elections/{election_id}/transition/",
        {"target_status": ElectionStatus.SCHEDULED, "reason": "Test strict reconciliation block"},
        format="json",
    )
    assert blocked_schedule.status_code == 400
    assert blocked_schedule.json()["error"]["code"] == "RECONCILIATION_MISMATCH"

    # Re-upload BALANCED block mapping (20 == 20)
    _upload_and_promote_csv(
        mgr,
        import_type="BLOCK_MAPPINGS",
        filename="e2e_mappings_fixed.csv",
        election_id=election_id,
        csv_content=(
            "block_code,na_constituency_code,pa_constituency_code,na_voter_count,pa_voter_count\n"
            "BLK-E2E-01,NA-E2E-1,PP-E2E-1,20,20\n"
        ),
    )

    _upload_and_promote_csv(
        mgr,
        import_type="PARTIES",
        filename="e2e_parties.csv",
        csv_content=(
            "code,name,name_ur,short_name,symbol_code,symbol_name,symbol_name_ur\n"
            "E2E-P1,Civic Progress Party,شہری ترقی پارٹی,CPP,SYM-E2E-1,Lantern,لالٹین\n"
            "E2E-P2,Unity Reform Party,اتحاد اصلاح پارٹی,URP,SYM-E2E-2,Book,کتاب\n"
            "E2E-P3,Future Vision Party,مستقبل ویژن پارٹی,FVP,SYM-E2E-3,Scale,ترازو\n"
        ),
    )

    _upload_and_promote_csv(
        mgr,
        import_type="CANDIDATES",
        filename="e2e_candidates.csv",
        election_id=election_id,
        csv_content=(
            "constituency_code,full_name,full_name_ur,party_code,symbol_code,ballot_position\n"
            "NA-E2E-1,Dr. Ayesha Tariq,ڈاکٹر عائشہ طارق,E2E-P1,SYM-E2E-1,1\n"
            "NA-E2E-1,Bilal Mahmood,بلال محمود,E2E-P2,SYM-E2E-2,2\n"
            "NA-E2E-1,Zainab Raza,زینب رضا,E2E-P3,SYM-E2E-3,3\n"
            "PP-E2E-1,Tariq Hussain,طارق حسین,E2E-P1,SYM-E2E-1,1\n"
            "PP-E2E-1,Sana Malik,ثنا ملک,E2E-P2,SYM-E2E-2,2\n"
        ),
    )

    _upload_and_promote_csv(
        mgr,
        import_type="POLLING_STATIONS",
        filename="e2e_stations.csv",
        election_id=election_id,
        csv_content=(
            "code,name,name_ur,province,city,address,is_accessible_venue,booth_count,constituency_code\n"
            "PS-E2E-NA,Accessible Model Center NA,ماڈل سینٹر,Punjab,Lahore,Model Town,true,2,NA-E2E-1\n"
            "PS-E2E-PA,Accessible Model Center PA,ماڈل سینٹر,Punjab,Lahore,Model Town,true,2,PP-E2E-1\n"
        ),
    )

    _upload_and_promote_csv(
        mgr,
        import_type="SERIAL_RANGES",
        filename="e2e_ranges.csv",
        election_id=election_id,
        csv_content=(
            "polling_station_code,constituency_code,block_code,serial_start,serial_end\n"
            "PS-E2E-NA,NA-E2E-1,BLK-E2E-01,1,100\n"
            "PS-E2E-PA,PP-E2E-1,BLK-E2E-01,1,100\n"
        ),
    )

    _upload_and_promote_csv(
        mgr,
        import_type="NADRA_CITIZENS",
        filename="e2e_nadra.csv",
        csv_content=(
            "cnic,full_name,full_name_ur,province,city,block_code,serial_number,is_disabled,is_deceased,preferred_language\n"
            "35202-1010101-1,Blind Voter Alpha,ووٹر الفا,Punjab,Lahore,BLK-E2E-01,1,true,false,ur\n"
            "35202-2020202-2,Blind Voter Beta,ووٹر بیٹا,Punjab,Lahore,BLK-E2E-01,2,true,false,en\n"
            "35202-3030303-3,Deceased Citizen,وفات شدہ,Punjab,Lahore,BLK-E2E-01,3,true,true,ur\n"
            "35202-4040404-4,Non Disabled Citizen,عام شہری,Punjab,Lahore,BLK-E2E-01,4,false,false,ur\n"
        ),
    )

    # 3. Transition DRAFT -> SCHEDULED -> OPEN
    for target in (ElectionStatus.SCHEDULED, ElectionStatus.OPEN):
        tr = mgr.post(
            f"/api/v1/elections/{election_id}/transition/",
            {"target_status": target, "reason": f"E2E transition to {target}"},
            format="json",
        )
        assert tr.status_code == 200, tr.json()

    # 4. Enroll Biometrics for Voter Alpha & Voter Beta
    alpha = NadraCitizen.objects.get(full_name="Blind Voter Alpha")
    beta = NadraCitizen.objects.get(full_name="Blind Voter Beta")

    for citizen, cred_id in ((alpha, "cred-e2e-alpha"), (beta, "cred-e2e-beta")):
        reg_opts = mgr.post(
            "/api/v1/voters/biometrics/register/options/",
            {"citizen": str(citizen.id)},
            format="json",
        )
        assert reg_opts.status_code == 200, reg_opts.json()
        reg_ver = mgr.post(
            "/api/v1/voters/biometrics/register/verify/",
            {
                "challenge_token": reg_opts.json()["challenge_token"],
                "biometric_provider": BiometricProvider.SIMULATED,
                "device_label": "E2E Laptop Sensor",
                "credential": {
                    "credential_id": cred_id,
                    "challenge": reg_opts.json()["challenge"],
                    "public_key": f"pub-{cred_id}",
                    "sign_count": 1,
                },
            },
            format="json",
        )
        assert reg_ver.status_code == 201, reg_ver.json()

    # 5. Deceased & Non-Disabled citizens are strictly blocked with bilingual Urdu+English messages
    pub = APIClient()
    dec_resp = pub.post(
        "/api/v1/voters/auth/options/",
        {"auth_method": AuthMethod.CNIC_FIRST, "cnic": "35202-3030303-3"},
        format="json",
    )
    assert dec_resp.status_code == 403
    assert dec_resp.json()["error"]["code"] == "CITIZEN_DECEASED"
    assert dec_resp.json()["error"]["details"]["accessible_message_ur"]

    nondis_resp = pub.post(
        "/api/v1/voters/auth/options/",
        {"auth_method": AuthMethod.CNIC_FIRST, "cnic": "35202-4040404-4"},
        format="json",
    )
    assert nondis_resp.status_code == 403
    assert nondis_resp.json()["error"]["code"] == "CITIZEN_NOT_DISABLED_MVP"

    # 6. Dual Voter Auth: Alpha via CNIC_FIRST, Beta via FINGERPRINT_FIRST
    alpha_opts = pub.post(
        "/api/v1/voters/auth/options/",
        {"auth_method": AuthMethod.CNIC_FIRST, "cnic": "35202-1010101-1"},
        format="json",
    )
    assert alpha_opts.status_code == 200, alpha_opts.json()
    alpha_login = pub.post(
        "/api/v1/voters/auth/verify/",
        {
            "challenge_token": alpha_opts.json()["challenge_token"],
            "biometric_provider": BiometricProvider.SIMULATED,
            "credential": {
                "credential_id": "cred-e2e-alpha",
                "challenge": alpha_opts.json()["challenge"],
                "simulated_signature": base64.urlsafe_b64encode(
                    f"pub-cred-e2e-alpha:{alpha_opts.json()['challenge']}".encode(),
                ).decode("utf-8"),
                "sign_count": 2,
            },
        },
        format="json",
    )
    assert alpha_login.status_code == 200, alpha_login.json()
    alpha_token = alpha_login.json()["access_token"]
    # EVOT-66 / EVOT-91: Comfortable 10-minute default voter session timer (<= 605s)
    assert 0 < alpha_login.json()["session"]["remaining_seconds"] <= 605

    beta_opts = pub.post(
        "/api/v1/voters/auth/options/",
        {"auth_method": AuthMethod.FINGERPRINT_FIRST},
        format="json",
    )
    assert beta_opts.status_code == 200
    beta_login = pub.post(
        "/api/v1/voters/auth/verify/",
        {
            "challenge_token": beta_opts.json()["challenge_token"],
            "biometric_provider": BiometricProvider.SIMULATED,
            "credential": {
                "credential_id": "cred-e2e-beta",
                "challenge": beta_opts.json()["challenge"],
                "simulated_signature": base64.urlsafe_b64encode(
                    f"pub-cred-e2e-beta:{beta_opts.json()['challenge']}".encode(),
                ).decode("utf-8"),
                "sign_count": 2,
            },
        },
        format="json",
    )
    assert beta_login.status_code == 200, beta_login.json()
    beta_token = beta_login.json()["access_token"]

    # 7. EVOT-67: Per-Session Randomized Candidate Ordering + Sequential Numbering 1..N
    alpha_client = APIClient()
    alpha_client.credentials(HTTP_AUTHORIZATION=f"Bearer {alpha_token}")
    beta_client = APIClient()
    beta_client.credentials(HTTP_AUTHORIZATION=f"Bearer {beta_token}")

    alpha_ballots = alpha_client.get("/api/v1/voting/ballots/me/").json()
    beta_ballots = beta_client.get("/api/v1/voting/ballots/me/").json()
    assert alpha_ballots["national_ballot"]["randomized_for_session"] is True
    assert [c["display_number"] for c in alpha_ballots["national_ballot"]["candidates"]] == [1, 2, 3]
    assert [c["display_number"] for c in alpha_ballots["provincial_ballot"]["candidates"]] == [1, 2]
    assert alpha_ballots["national_ballot"]["candidates"][0]["tts_label"].startswith("Number 1:")
    assert alpha_ballots["national_ballot"]["candidates"][0]["tts_label_ur"].startswith("نمبر 1:")

    # Confirm both VoterSessions received distinct cryptographic shuffle seeds
    seeds = set(VoterSession.objects.values_list("ballot_shuffle_seed", flat=True))
    assert len(seeds) >= 2 and "" not in seeds

    # 8. EVOT-66: Anonymous Participation Stage Funnel (DRAFT -> CONFIRMED, zero candidate linkage)
    prog_na_draft = alpha_client.patch(
        "/api/v1/voting/progress/",
        {"assembly_type": AssemblyType.NATIONAL, "stage": ParticipationStage.DRAFT},
        format="json",
    )
    assert prog_na_draft.status_code == 200
    assert prog_na_draft.json()["na_participation_stage"] == ParticipationStage.DRAFT

    prog_na_conf = alpha_client.patch(
        "/api/v1/voting/progress/",
        {"assembly_type": AssemblyType.NATIONAL, "stage": ParticipationStage.CONFIRMED},
        format="json",
    )
    assert prog_na_conf.status_code == 200
    assert prog_na_conf.json()["na_participation_stage"] == ParticipationStage.CONFIRMED

    turnout_mid = mgr.get(f"/api/v1/results/turnout/?election={election_id}").json()
    assert turnout_mid["participation_funnel"]["na"]["confirmed"] == 1
    assert turnout_mid["participation_funnel"]["na"]["cast"] == 0

    # 9. Both Voters Cast Independent NA + PA Ballots via RSA Blind Signatures (Unauthenticated Cast)
    anon = APIClient()

    def _cast_for_voter(v_client: APIClient, overview: dict, na_cand_name: str, pa_cand_name: str):
        for assembly, b_key, target_name in (
            (AssemblyType.NATIONAL, "national_ballot", na_cand_name),
            (AssemblyType.PROVINCIAL, "provincial_ballot", pa_cand_name),
        ):
            ballot = overview[b_key]
            pub_key = ballot["signing_public_key"]
            target_cand = next(c for c in ballot["candidates"] if c["full_name"] == target_name)

            raw_tok = generate_random_ballot_token()
            blinded_hex, r_hex = blind_token(
                token_hex=raw_tok,
                n_hex=pub_key["public_modulus_hex"],
                e=pub_key["public_exponent"],
            )
            auth_r = v_client.post(
                "/api/v1/voting/authorizations/",
                {"assembly_type": assembly, "blinded_token_hex": blinded_hex},
                format="json",
            )
            assert auth_r.status_code == 200, auth_r.json()
            unblinded_sig = unblind_signature(
                blinded_sig_hex=auth_r.json()["blinded_signature_hex"],
                r_hex=r_hex,
                n_hex=pub_key["public_modulus_hex"],
            )
            cast_r = anon.post(
                "/api/v1/voting/ballots/",
                {
                    "election_constituency": ballot["election_constituency_id"],
                    "election_candidate": target_cand["id"],
                    "token_hex": raw_tok,
                    "unblinded_signature_hex": unblinded_sig,
                },
                format="json",
            )
            assert cast_r.status_code == 201, cast_r.json()

    _cast_for_voter(alpha_client, alpha_ballots, "Dr. Ayesha Tariq", "Tariq Hussain")
    _cast_for_voter(beta_client, beta_ballots, "Dr. Ayesha Tariq", "Sana Malik")

    # 10. EVOT-66: 409 BOTH_VOTES_ALREADY_CAST guard on BOTH active voting routes AND fresh re-login!
    post_cast_ballots = alpha_client.get("/api/v1/voting/ballots/me/")
    assert post_cast_ballots.status_code == 409
    assert post_cast_ballots.json()["error"]["code"] == "BOTH_VOTES_ALREADY_CAST"
    assert post_cast_ballots.json()["error"]["details"]["accessible_message_ur"]

    relogin_blocked = pub.post(
        "/api/v1/voters/auth/options/",
        {"auth_method": AuthMethod.CNIC_FIRST, "cnic": "35202-1010101-1"},
        format="json",
    )
    assert relogin_blocked.status_code == 409
    assert relogin_blocked.json()["error"]["code"] == "BOTH_VOTES_ALREADY_CAST"
    assert relogin_blocked.json()["error"]["details"]["accessible_message_ur"]

    # 11. AI Brain & Scoped Chatbot: Bilingual Routing, Partisan Refusal & Zero Ballot Persistence
    audit_before_ai = AuditEvent.objects.count()
    ai_interp = pub.post(
        "/api/v1/ai/interpret/",
        {"utterance": "نمبر 2", "screen": "NA_BALLOT", "language": "ur", "option_count": 3},
        format="json",
    )
    assert ai_interp.status_code == 200
    assert ai_interp.json()["action"] == "SELECT_OPTION"
    assert ai_interp.json()["payload"]["option_number"] == 2

    ai_partisan = pub.post(
        "/api/v1/ai/assistant/",
        {"question": "Who should I vote for?", "language": "en", "screen": "NA_BALLOT"},
        format="json",
    )
    assert ai_partisan.status_code == 200
    assert ai_partisan.json()["refused_partisan"] is True
    assert AuditEvent.objects.count() == audit_before_ai  # ZERO ballot/AI audit persistence!

    # 12. Results Embargo While OPEN -> Close -> Tally -> Certify -> 100% Reconciliation
    turnout_live = mgr.get(f"/api/v1/results/turnout/?election={election_id}").json()
    assert turnout_live["results_embargoed"] is True
    assert turnout_live["participation_funnel"]["na"]["cast"] == 2
    assert turnout_live["participation_funnel"]["pa"]["cast"] == 2

    assert mgr.get(f"/api/v1/results/elections/{election_id}/").status_code == 409

    for target in (ElectionStatus.CLOSED, ElectionStatus.TALLYING):
        tr = mgr.post(
            f"/api/v1/elections/{election_id}/transition/",
            {"target_status": target, "reason": f"E2E transition to {target}"},
            format="json",
        )
        assert tr.status_code == 200

    computed = mgr.post(f"/api/v1/results/elections/{election_id}/compute/")
    assert computed.status_code == 200, computed.json()
    res = computed.json()
    assert res["all_constituencies_reconciled"] is True
    na_res = next(c for c in res["constituencies"] if c["constituency_code"] == "NA-E2E-1")
    pa_res = next(c for c in res["constituencies"] if c["constituency_code"] == "PP-E2E-1")
    assert na_res["total_participation_count"] == 2
    assert na_res["total_anonymous_ballots"] == 2
    assert na_res["winner_candidate_name"] == "Dr. Ayesha Tariq"
    assert pa_res["total_participation_count"] == 2
    assert pa_res["total_anonymous_ballots"] == 2
    assert pa_res["is_tie"] is True

    # Certify election
    cert = mgr.post(
        f"/api/v1/elections/{election_id}/transition/",
        {"target_status": ElectionStatus.CERTIFIED, "reason": "All NA & PA tallies 100% reconciled"},
        format="json",
    )
    assert cert.status_code == 200
    assert cert.json()["status"] == ElectionStatus.CERTIFIED

    # Final DB anonymity check
    assert AnonymousBallot.objects.filter(election_id=election_id).count() == 4
