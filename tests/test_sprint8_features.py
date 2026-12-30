"""Comprehensive Sprint 8 verification suite covering:
- EVOT-90: Per-block unique serial number registry (BlockSerialAssignment)
- F2-87 / EVOT-85: Party Flag & Electoral Symbol PNG/SVG uploads + XSS rejection + Voter Booth exposure
- EVOT-91: 10-minute default voter session timer
- F2-89 / EVOT-87: Exhaustive all-7-datasets CSV upload, validation, ImportRowError, formula-injection,
  duplicate block-serial blocking, deceased re-upload, and atomic promotion E2E QA.
"""

import base64
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AdministrativeUser
from candidates.models import ElectionCandidate, ElectoralSymbol, PoliticalParty
from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency
from core.enums import AdminRole, AssemblyType, AuthMethod, BiometricProvider
from elections.models import Election
from polling.models import PollingStation, PollingStationSerialRange
from voters.models import BiometricCredential, BlockSerialAssignment, NadraCitizen

# Valid 1x1 transparent PNG bytes
VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)

VALID_SVG_BYTES = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 36 24">'
    b'<rect width="36" height="24" fill="#046A38"/></svg>'
)

XSS_SVG_BYTES = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(1)</script></svg>'


def _make_admin_client(
    username: str = "s8_super",
    role: str = AdminRole.SUPER_ADMIN,
) -> tuple[APIClient, AdministrativeUser]:
    user = AdministrativeUser.objects.create_user(
        username=username,
        email=f"{username}@evoting.local",
        password="StrongPassword!2026",
        role=role,
        otp_email=f"{username}@evoting.local",
        is_staff=True,
    )
    user.set_pin("123456")
    user.save()
    client = APIClient()
    client.force_authenticate(user=user)
    return client, user


def _csv_upload(filename: str, content: str) -> SimpleUploadedFile:
    return SimpleUploadedFile(filename, content.encode("utf-8"), content_type="text/csv")


@pytest.mark.django_db
def test_evot90_block_serial_assignment_uniqueness_and_lookup():
    """EVOT-90: Composite unique (block_code, serial_number) enforced atomically with fast API lookup."""
    client, actor = _make_admin_client("s8_serial_admin")
    block_a = BlockCode.objects.create(code="BLK-S8-A", province="Punjab", city="Lahore", created_by=actor)
    block_b = BlockCode.objects.create(code="BLK-S8-B", province="Punjab", city="Lahore", created_by=actor)

    # 1. Create first citizen at (BLK-S8-A, 10) -> auto-creates BlockSerialAssignment
    r1 = client.post(
        "/api/v1/voters/citizens/",
        {
            "cnic": "35202-9000001-1",
            "full_name": "Zainab Noor",
            "full_name_ur": "زینب نور",
            "province": "Punjab",
            "city": "Lahore",
            "block_code": str(block_a.id),
            "serial_number": 10,
            "is_disabled": True,
            "preferred_language": "ur",
        },
        format="json",
    )
    assert r1.status_code == 201, r1.json()
    c1_id = r1.json()["id"]
    assert BlockSerialAssignment.objects.filter(block_code=block_a, serial_number=10, citizen_id=c1_id).exists()

    # 2. Second citizen with different CNIC but SAME (BLK-S8-A, 10) -> 409 DUPLICATE_BLOCK_SERIAL_NUMBER
    r_dup = client.post(
        "/api/v1/voters/citizens/",
        {
            "cnic": "35202-9000002-3",
            "full_name": "Bilal Tariq",
            "province": "Punjab",
            "city": "Lahore",
            "block_code": str(block_a.id),
            "serial_number": 10,
            "is_disabled": True,
            "preferred_language": "ur",
        },
        format="json",
    )
    assert r_dup.status_code == 409, r_dup.json()
    err = r_dup.json()["error"]
    assert err["code"] == "DUPLICATE_BLOCK_SERIAL_NUMBER"
    assert err["details"]["accessible_message_en"]
    assert err["details"]["accessible_message_ur"]
    # Atomic rollback: duplicate citizen must not have been persisted
    assert NadraCitizen.objects.count() == 1

    # 3. Same serial_number (10) in a DIFFERENT block (BLK-S8-B) -> ALLOWED (201)
    r_other_block = client.post(
        "/api/v1/voters/citizens/",
        {
            "cnic": "35202-9000002-3",
            "full_name": "Bilal Tariq",
            "province": "Punjab",
            "city": "Lahore",
            "block_code": str(block_b.id),
            "serial_number": 10,
            "is_disabled": True,
            "preferred_language": "en",
        },
        format="json",
    )
    assert r_other_block.status_code == 201, r_other_block.json()
    c2_id = r_other_block.json()["id"]

    # 4. Updating c2 to move into (BLK-S8-A, 10) -> BLOCKED (409); moving to (BLK-S8-A, 11) -> ALLOWED
    r_patch_conflict = client.patch(
        f"/api/v1/voters/citizens/{c2_id}/",
        {"block_code": str(block_a.id), "serial_number": 10},
        format="json",
    )
    assert r_patch_conflict.status_code == 409
    assert r_patch_conflict.json()["error"]["code"] == "DUPLICATE_BLOCK_SERIAL_NUMBER"

    r_patch_ok = client.patch(
        f"/api/v1/voters/citizens/{c2_id}/",
        {"block_code": str(block_a.id), "serial_number": 11},
        format="json",
    )
    assert r_patch_ok.status_code == 200, r_patch_ok.json()
    assert BlockSerialAssignment.objects.filter(block_code=block_a, serial_number=11, citizen_id=c2_id).exists()
    assert not BlockSerialAssignment.objects.filter(block_code=block_b, serial_number=10).exists()

    # 5. Fast lookup API & non-deletable guardrail (405)
    list_res = client.get(f"/api/v1/voters/block-serials/?block_code={block_a.id}")
    assert list_res.status_code == 200
    assert list_res.json()["count"] == 2
    assignment_id = list_res.json()["results"][0]["id"]
    del_res = client.delete(f"/api/v1/voters/block-serials/{assignment_id}/")
    assert del_res.status_code == 405


@pytest.mark.django_db
def test_f2_87_party_flag_and_symbol_image_upload_validation_and_booth_rendering(tmp_path, settings):
    """F2-87: Party flag & symbol PNG/SVG uploads, XSS SVG blocking, media serving, and Voter Booth exposure."""
    settings.MEDIA_ROOT = tmp_path
    client, actor = _make_admin_client("s8_media_admin")

    # 1. Reject XSS SVG and malformed PNG
    bad_svg = SimpleUploadedFile("evil.svg", XSS_SVG_BYTES, content_type="image/svg+xml")
    r_xss = client.post(
        "/api/v1/candidates/parties/",
        {"code": "BADP", "name": "Bad Party", "flag_image": bad_svg},
        format="multipart",
    )
    assert r_xss.status_code == 400

    fake_png = SimpleUploadedFile("fake.png", b"NOT_A_REAL_PNG", content_type="image/png")
    r_fake = client.post(
        "/api/v1/candidates/parties/",
        {"code": "FAKEP", "name": "Fake PNG Party", "flag_image": fake_png},
        format="multipart",
    )
    assert r_fake.status_code == 400

    # 2. Upload valid PNG party flag + valid SVG electoral symbol
    flag_file = SimpleUploadedFile("civic_flag.png", VALID_PNG_BYTES, content_type="image/png")
    r_party = client.post(
        "/api/v1/candidates/parties/",
        {
            "code": "S8CAP",
            "name": "Civic Access Party",
            "name_ur": "شہری رسائی پارٹی",
            "short_name": "CAP",
            "flag_image": flag_file,
        },
        format="multipart",
    )
    assert r_party.status_code == 201, r_party.json()
    party_data = r_party.json()
    assert party_data["flag_image_url"].startswith("/media/party_flags/")

    # Serve uploaded flag via /media/ endpoint
    pub = APIClient()
    media_resp = pub.get(party_data["flag_image_url"])
    assert media_resp.status_code == 200

    # Replace flag via PATCH with valid SVG
    svg_flag = SimpleUploadedFile("civic_flag.svg", VALID_SVG_BYTES, content_type="image/svg+xml")
    r_patch = client.patch(
        f"/api/v1/candidates/parties/{party_data['id']}/",
        {"flag_image": svg_flag},
        format="multipart",
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["flag_image_url"].endswith(".svg")

    sym_svg = SimpleUploadedFile("lantern.svg", VALID_SVG_BYTES, content_type="image/svg+xml")
    r_sym = client.post(
        "/api/v1/candidates/symbols/",
        {
            "code": "SYM-S8-LANTERN",
            "name": "Lantern",
            "name_ur": "لالٹین",
            "party": party_data["id"],
            "tts_label": "Lantern",
            "accessible_description": "Bright lantern symbol",
            "symbol_image": sym_svg,
        },
        format="multipart",
    )
    assert r_sym.status_code == 201, r_sym.json()
    sym_data = r_sym.json()
    assert sym_data["symbol_image_url"].startswith("/media/electoral_symbols/")

    # 3. Verify Voter Booth GET /api/v1/voting/ballots/me/ exposes party_flag_url & symbol_image_url + 10m timer
    now = timezone.now()
    election = Election.objects.create(
        code="S8-MEDIA-DEMO",
        title="Sprint 8 Media Election",
        scheduled_start_at=now - timedelta(hours=1),
        scheduled_end_at=now + timedelta(hours=6),
        status="OPEN",
        created_by=actor,
    )
    na_c = Constituency.objects.create(
        code="NA-S8",
        name="Lahore S8",
        assembly_type=AssemblyType.NATIONAL,
        province="Punjab",
        created_by=actor,
    )
    pa_c = Constituency.objects.create(
        code="PP-S8",
        name="Lahore PA S8",
        assembly_type=AssemblyType.PROVINCIAL,
        parent_na_constituency=na_c,
        province="Punjab",
        created_by=actor,
    )
    ec_na = ElectionConstituency.objects.create(
        election=election,
        constituency=na_c,
        assembly_type=AssemblyType.NATIONAL,
        expected_eligible_voters=10,
        created_by=actor,
    )
    ec_pa = ElectionConstituency.objects.create(
        election=election,
        constituency=pa_c,
        assembly_type=AssemblyType.PROVINCIAL,
        expected_eligible_voters=10,
        created_by=actor,
    )
    blk = BlockCode.objects.create(code="BLK-S8-M1", province="Punjab", city="Lahore", created_by=actor)
    ElectionBlockMapping.objects.create(
        election=election,
        block_code=blk,
        na_election_constituency=ec_na,
        pa_election_constituency=ec_pa,
        na_voter_count=10,
        pa_voter_count=10,
        created_by=actor,
    )
    cand_resp = client.post(
        "/api/v1/candidates/",
        {"full_name": "Dr Ayesha Noor", "party": party_data["id"]},
        format="json",
    )
    assert cand_resp.status_code == 201
    party_obj = PoliticalParty.objects.get(id=party_data["id"])
    sym_obj = ElectoralSymbol.objects.get(id=sym_data["id"])
    ElectionCandidate.objects.create(
        election=election,
        election_constituency=ec_na,
        candidate_id=cand_resp.json()["id"],
        party=party_obj,
        symbol=sym_obj,
        ballot_position=1,
        created_by=actor,
    )
    ElectionCandidate.objects.create(
        election=election,
        election_constituency=ec_pa,
        candidate_id=cand_resp.json()["id"],
        party=party_obj,
        symbol=sym_obj,
        ballot_position=1,
        created_by=actor,
    )

    cit_resp = client.post(
        "/api/v1/voters/citizens/",
        {
            "cnic": "35202-8888881-1",
            "full_name": "Hina Raza",
            "province": "Punjab",
            "city": "Lahore",
            "block_code": str(blk.id),
            "serial_number": 1,
            "is_disabled": True,
            "preferred_language": "ur",
        },
        format="json",
    )
    assert cit_resp.status_code == 201
    citizen = NadraCitizen.objects.get(id=cit_resp.json()["id"])
    BiometricCredential.objects.create(
        citizen=citizen,
        credential_id="sim-cred-s8-media",
        public_key="sim-pub-key",
        biometric_provider=BiometricProvider.SIMULATED,
        created_by=actor,
    )

    opts = pub.post(
        "/api/v1/voters/auth/options/",
        {"auth_method": AuthMethod.CNIC_FIRST, "cnic": "35202-8888881-1"},
        format="json",
    )
    assert opts.status_code == 200
    verify = pub.post(
        "/api/v1/voters/auth/verify/",
        {
            "challenge_token": opts.json()["challenge_token"],
            "biometric_provider": BiometricProvider.SIMULATED,
            "credential": {
                "credential_id": "sim-cred-s8-media",
                "challenge": opts.json()["challenge"],
                "simulated_signature": base64.urlsafe_b64encode(
                    f"sim-pub-key:{opts.json()['challenge']}".encode(),
                ).decode("utf-8"),
                "sign_count": 2,
            },
        },
        format="json",
    )
    assert verify.status_code == 200, verify.json()

    # EVOT-91: Default 10-minute voter session timer (~600s)
    rem = verify.json()["session"]["remaining_seconds"]
    assert 540 <= rem <= 605

    voter_client = APIClient()
    voter_client.credentials(HTTP_AUTHORIZATION=f"Bearer {verify.json()['access_token']}")
    ballots = voter_client.get("/api/v1/voting/ballots/me/")
    assert ballots.status_code == 200
    na_cand = ballots.json()["national_ballot"]["candidates"][0]
    assert na_cand["party_flag_url"] == r_patch.json()["flag_image_url"]
    assert na_cand["symbol_image_url"] == sym_data["symbol_image_url"]


@pytest.mark.django_db
def test_f2_89_all_7_csv_datasets_validation_errors_and_promotion_e2e(tmp_path, settings):
    """F2-89: Full end-to-end CSV QA across all 7 dataset types (valid, error, injection, duplicate serial, re-upload)."""
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.PRIVATE_IMPORTS_ROOT = tmp_path / "private_imports"
    client, actor = _make_admin_client("s8_csv_qa_admin")

    now = timezone.now()
    election = Election.objects.create(
        code="GE-CSV-QA-7",
        title="Full 7-Dataset CSV QA Election",
        scheduled_start_at=now + timedelta(hours=1),
        scheduled_end_at=now + timedelta(hours=8),
        created_by=actor,
    )

    def _upload_and_promote(import_type: str, filename: str, content: str, *, use_election: bool = True):
        data: dict[str, object] = {
            "import_type": import_type,
            "file": _csv_upload(filename, content),
            "notes": f"QA {import_type}",
        }
        if use_election:
            data["election"] = str(election.id)
        up = client.post("/api/v1/imports/upload/", data, format="multipart")
        assert up.status_code == 201, up.json()
        rec = up.json()
        assert rec["status"] == "VALIDATED", f"{import_type} failed validation: {rec}"
        assert rec["error_rows"] == 0
        # Permanent private local file retention check (outside public MEDIA_ROOT)
        stored = Path(settings.PRIVATE_IMPORTS_ROOT) / rec["stored_file_path"]
        assert stored.exists()
        assert not (Path(settings.MEDIA_ROOT) / rec["stored_file_path"]).exists()
        assert len(rec["file_sha256"]) == 64

        promo = client.post(f"/api/v1/imports/{rec['id']}/promote/", format="json")
        assert promo.status_code == 200, promo.json()
        assert promo.json()["status"] == "PROMOTED"
        return promo.json()

    # 1. CONSTITUENCIES
    _upload_and_promote(
        "CONSTITUENCIES",
        "constituencies.csv",
        (
            "code,name,name_ur,assembly_type,parent_na_code,province,district,expected_eligible_voters\n"
            "NA-701,Lahore QA NA,لاہور,NATIONAL,,Punjab,Lahore,100\n"
            "PP-701,Lahore QA PA,لاہور صوبائی,PROVINCIAL,NA-701,Punjab,Lahore,100\n"
        ),
    )
    assert ElectionConstituency.objects.filter(election=election).count() == 2

    # 2. BLOCK_MAPPINGS
    _upload_and_promote(
        "BLOCK_MAPPINGS",
        "block_mappings.csv",
        (
            "block_code,na_constituency_code,pa_constituency_code,na_voter_count,pa_voter_count\n"
            "BLK-QA-701,NA-701,PP-701,100,100\n"
        ),
    )
    assert ElectionBlockMapping.objects.filter(election=election).count() == 1

    # 3. PARTIES
    _upload_and_promote(
        "PARTIES",
        "parties.csv",
        (
            "code,name,name_ur,short_name,symbol_code,symbol_name,symbol_name_ur\n"
            "QAP,QA Unity Party,یونٹی پارٹی,QAP,SYM-QA-STAR,Star,ستارہ\n"
        ),
        use_election=False,
    )
    assert PoliticalParty.objects.filter(code="QAP").exists()
    assert ElectoralSymbol.objects.filter(code="SYM-QA-STAR").exists()

    # 4. CANDIDATES
    _upload_and_promote(
        "CANDIDATES",
        "candidates.csv",
        (
            "constituency_code,full_name,full_name_ur,party_code,symbol_code,ballot_position\n"
            "NA-701,Hamza Ali,حمزہ علی,QAP,SYM-QA-STAR,1\n"
            "PP-701,Sana Tariq,ثنا طارق,QAP,SYM-QA-STAR,1\n"
        ),
    )
    assert ElectionCandidate.objects.filter(election=election).count() == 2

    # 5. POLLING_STATIONS (including is_accessible_venue boolean parsing)
    _upload_and_promote(
        "POLLING_STATIONS",
        "polling_stations.csv",
        (
            "code,name,name_ur,province,city,address,is_accessible_venue,booth_count,constituency_code\n"
            "PS-QA-NA,Model School NA,ماڈل سکول,Punjab,Lahore,Block A,true,2,NA-701\n"
            "PS-QA-PA,Model School PA,ماڈل سکول,Punjab,Lahore,Block B,false,2,PP-701\n"
        ),
    )
    assert PollingStation.objects.get(code="PS-QA-NA").is_accessible_venue is True
    assert PollingStation.objects.get(code="PS-QA-PA").is_accessible_venue is False

    # 6. SERIAL_RANGES
    _upload_and_promote(
        "SERIAL_RANGES",
        "serial_ranges.csv",
        (
            "polling_station_code,constituency_code,block_code,serial_start,serial_end\n"
            "PS-QA-NA,NA-701,BLK-QA-701,1,100\n"
            "PS-QA-PA,PP-701,BLK-QA-701,1,100\n"
        ),
    )
    assert PollingStationSerialRange.objects.filter(election=election).count() == 2

    # 7. NADRA_CITIZENS (initial valid upload -> BlockSerialAssignment created)
    _upload_and_promote(
        "NADRA_CITIZENS",
        "nadra_initial.csv",
        (
            "cnic,full_name,full_name_ur,province,city,district,block_code,"
            "serial_number,is_disabled,is_deceased,preferred_language\n"
            "35202-7770001-1,Umar Farooq,عمر فاروق,Punjab,Lahore,Lahore,BLK-QA-701,1,true,false,ur\n"
            "35202-7770002-3,Amina Bibi,آمنہ بی بی,Punjab,Lahore,Lahore,BLK-QA-701,2,true,false,ur\n"
        ),
        use_election=False,
    )
    assert NadraCitizen.objects.count() == 2
    assert BlockSerialAssignment.objects.filter(block_code__code="BLK-QA-701").count() == 2

    # 7b. NADRA_CITIZENS safe re-upload marking citizen #1 deceased (keeps same block+serial -> ALLOWED)
    _upload_and_promote(
        "NADRA_CITIZENS",
        "nadra_deceased_update.csv",
        (
            "cnic,full_name,province,city,block_code,serial_number,is_disabled,is_deceased\n"
            "35202-7770001-1,Umar Farooq,Punjab,Lahore,BLK-QA-701,1,true,true\n"
        ),
        use_election=False,
    )
    assert NadraCitizen.objects.filter(is_deceased=True).count() == 1

    # 7c. Negative QA: Duplicate block serial against existing DB citizen + intra-CSV duplicate + formula injection
    bad_nadra = client.post(
        "/api/v1/imports/upload/",
        {
            "import_type": "NADRA_CITIZENS",
            "file": _csv_upload(
                "nadra_bad.csv",
                (
                    "cnic,full_name,province,city,block_code,serial_number,is_disabled,is_deceased\n"
                    "35202-7770099-9,Colliding Serial,Punjab,Lahore,BLK-QA-701,1,true,false\n"
                    "35202-7770098-7,First Five,Punjab,Lahore,BLK-QA-701,5,true,false\n"
                    "35202-7770097-5,Duplicate Five,Punjab,Lahore,BLK-QA-701,5,true,false\n"
                    "35202-7770096-3,=CMD('calc'),Punjab,Lahore,BLK-QA-701,6,true,false\n"
                ),
            ),
        },
        format="multipart",
    )
    assert bad_nadra.status_code == 201
    bad_rec = bad_nadra.json()
    assert bad_rec["status"] == "FAILED"
    assert bad_rec["error_rows"] == 3

    err_list = client.get(f"/api/v1/imports/{bad_rec['id']}/errors/").json()["results"]
    err_codes = {e["error_code"] for e in err_list}
    assert "DUPLICATE_BLOCK_SERIAL_NUMBER" in err_codes
    assert "DUPLICATE_BLOCK_SERIAL_IN_CSV" in err_codes
    assert "CSV_FORMULA_INJECTION" in err_codes

    # Promoting a FAILED import must be blocked (400 IMPORT_HAS_VALIDATION_ERRORS)
    blocked_promo = client.post(f"/api/v1/imports/{bad_rec['id']}/promote/", format="json")
    assert blocked_promo.status_code == 400
    assert blocked_promo.json()["error"]["code"] == "IMPORT_HAS_VALIDATION_ERRORS"

    # Non-CSV extension rejected (400)
    non_csv = client.post(
        "/api/v1/imports/upload/",
        {
            "import_type": "PARTIES",
            "file": SimpleUploadedFile("parties.xlsx", b"fake", content_type="application/octet-stream"),
        },
        format="multipart",
    )
    assert non_csv.status_code == 400
    assert non_csv.json()["error"]["code"] == "INVALID_CSV_FILE_EXTENSION"
