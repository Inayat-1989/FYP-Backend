from datetime import timedelta
from pathlib import Path

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AdministrativeUser
from constituencies.models import BlockCode
from core.enums import AdminRole, AuthMethod, ElectionStatus
from elections.models import Election
from imports.models import DataImport, DataImportStatus, DataImportType
from voters.models import NadraCitizen, Voter
from voting.models import VoterSession


def _make_admin(username: str, role: str) -> AdministrativeUser:
    user = AdministrativeUser.objects.create_user(
        username=username,
        email=f"{username}@evoting.local",
        password="StrongImportAdminPassword123!",
        role=role,
    )
    user.set_pin("123456")
    user.save(update_fields=["pin_hash", "pin_updated_at"])
    return user


@pytest.mark.django_db
def test_nadra_csv_validation_formula_injection_retention_and_safe_deceased_reupload(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.PRIVATE_IMPORTS_ROOT = tmp_path / "private_imports"
    manager = _make_admin("imp_mgr", AdminRole.SUPER_ADMIN)
    viewer = _make_admin("imp_view", AdminRole.VIEWER)

    mgr_client = APIClient()
    mgr_client.force_authenticate(user=manager)
    view_client = APIClient()
    view_client.force_authenticate(user=viewer)

    block = BlockCode.objects.create(code="BLK-IMP-01", province="Punjab", city="Lahore")

    # 1. VIEWER blocked from uploading CSV
    denied = view_client.post(
        "/api/v1/imports/upload/",
        {"import_type": DataImportType.NADRA_CITIZENS, "filename": "x.csv", "csv_content": "a,b\n1,2"},
        format="json",
    )
    assert denied.status_code == 403

    # 2. Non-.csv extension strictly rejected
    bad_ext = mgr_client.post(
        "/api/v1/imports/upload/",
        {
            "import_type": DataImportType.NADRA_CITIZENS,
            "file": SimpleUploadedFile("citizens.xlsx", b"binary-content", content_type="application/octet-stream"),
        },
        format="multipart",
    )
    assert bad_ext.status_code == 400
    assert bad_ext.json()["error"]["code"] == "INVALID_CSV_FILE_EXTENSION"

    # 3. Missing headers, CSV formula injection & duplicate CNICs produce ImportRowError and block promotion
    bad_headers = mgr_client.post(
        "/api/v1/imports/upload/",
        {
            "import_type": DataImportType.NADRA_CITIZENS,
            "filename": "bad_headers.csv",
            "csv_content": "cnic,full_name\n35202-1111111-1,Ali\n",
        },
        format="json",
    )
    assert bad_headers.status_code == 201
    assert bad_headers.json()["status"] == DataImportStatus.FAILED
    assert mgr_client.post(f"/api/v1/imports/{bad_headers.json()['id']}/promote/").status_code == 400

    injection_csv = (
        "cnic,full_name,province,city,block_code,serial_number,is_disabled,is_deceased\n"
        "35202-1111111-1,=CMD|' /C calc'!A0,Punjab,Lahore,BLK-IMP-01,1,true,false\n"
        "35202-1111111-1,Duplicate Citizen,Punjab,Lahore,BLK-IMP-01,2,true,false\n"
    )
    inj_resp = mgr_client.post(
        "/api/v1/imports/upload/",
        {
            "import_type": DataImportType.NADRA_CITIZENS,
            "file": SimpleUploadedFile("inj.csv", injection_csv.encode("utf-8"), content_type="text/csv"),
        },
        format="multipart",
    )
    assert inj_resp.status_code == 201
    inj_data = inj_resp.json()
    assert inj_data["status"] == DataImportStatus.FAILED
    assert inj_data["error_rows"] >= 1
    errs = mgr_client.get(f"/api/v1/imports/{inj_data['id']}/errors/").json()["results"]
    assert any(e["error_code"] == "CSV_FORMULA_INJECTION" for e in errs)

    # 4. Valid NADRA CSV -> permanently retained on disk with SHA-256 -> atomic promote creates citizens
    valid_csv = (
        "cnic,full_name,full_name_ur,province,city,block_code,serial_number,is_disabled,is_deceased\n"
        "35202-3333333-3,Zainab Fatima,زینب فاطمہ,Punjab,Lahore,BLK-IMP-01,10,true,false\n"
        "35202-4444444-4,Usman Raza,عثمان رضا,Punjab,Lahore,BLK-IMP-01,11,false,false\n"
    )
    ok_resp = mgr_client.post(
        "/api/v1/imports/upload/",
        {
            "import_type": DataImportType.NADRA_CITIZENS,
            "file": SimpleUploadedFile("nadra_v1.csv", valid_csv.encode("utf-8"), content_type="text/csv"),
        },
        format="multipart",
    )
    assert ok_resp.status_code == 201, ok_resp.json()
    ok_data = ok_resp.json()
    assert ok_data["status"] == DataImportStatus.VALIDATED
    assert ok_data["valid_rows"] == 2
    assert len(ok_data["file_sha256"]) == 64
    retained_path = Path(settings.PRIVATE_IMPORTS_ROOT) / ok_data["stored_file_path"]
    assert retained_path.exists()
    assert not (Path(settings.MEDIA_ROOT) / ok_data["stored_file_path"]).exists()
    assert APIClient().get(f"/media/{ok_data['stored_file_path']}").status_code == 404

    # Staging rows never leak raw plaintext CNIC
    staged = mgr_client.get(f"/api/v1/imports/{ok_data['id']}/staging-rows/").json()["results"]
    assert staged[0]["raw_payload"]["cnic"] == "***MASKED***"

    promo = mgr_client.post(f"/api/v1/imports/{ok_data['id']}/promote/")
    assert promo.status_code == 200, promo.json()
    assert promo.json()["status"] == DataImportStatus.PROMOTED
    assert promo.json()["promoted_rows"] == 2
    assert NadraCitizen.objects.count() == 2

    # 5. Safe re-upload marking Zainab deceased revokes active VoterSession without deleting history (US-005)
    zainab = NadraCitizen.objects.get(full_name="Zainab Fatima")
    now = timezone.now()
    election = Election.objects.create(
        code="IMP-E1",
        title="Import Election",
        status=ElectionStatus.DRAFT,
        scheduled_start_at=now + timedelta(days=2),
        scheduled_end_at=now + timedelta(days=3),
        created_by=manager,
        updated_by=manager,
    )
    from constituencies.models import Constituency, ElectionConstituency
    from core.enums import AssemblyType

    na = Constituency.objects.create(code="NA-IMP", name="NA Imp", assembly_type=AssemblyType.NATIONAL, province="Punjab")
    pa = Constituency.objects.create(
        code="PP-IMP",
        name="PP Imp",
        assembly_type=AssemblyType.PROVINCIAL,
        parent_na_constituency=na,
        province="Punjab",
    )
    ec_na = ElectionConstituency.objects.create(election=election, constituency=na, assembly_type=AssemblyType.NATIONAL)
    ec_pa = ElectionConstituency.objects.create(election=election, constituency=pa, assembly_type=AssemblyType.PROVINCIAL)
    voter = Voter.objects.create(
        election=election,
        citizen=zainab,
        na_election_constituency=ec_na,
        pa_election_constituency=ec_pa,
    )
    session = VoterSession.objects.create(
        voter=voter,
        auth_method=AuthMethod.CNIC_FIRST,
        token_hash="hash_zainab_active_001",
        expires_at=now + timedelta(minutes=15),
    )

    reupload_csv = (
        "cnic,full_name,province,city,block_code,serial_number,is_disabled,is_deceased\n"
        "35202-3333333-3,Zainab Fatima,Punjab,Lahore,BLK-IMP-01,10,true,true\n"
    )
    re_resp = mgr_client.post(
        "/api/v1/imports/upload/",
        {"import_type": DataImportType.NADRA_CITIZENS, "filename": "nadra_v2.csv", "csv_content": reupload_csv},
        format="json",
    )
    assert re_resp.status_code == 201
    assert mgr_client.post(f"/api/v1/imports/{re_resp.json()['id']}/promote/").status_code == 200
    zainab.refresh_from_db()
    session.refresh_from_db()
    assert zainab.is_deceased is True
    assert session.is_revoked is True
    assert Voter.objects.filter(id=voter.id).exists()

    # 6. Immutability: DataImport cannot be deleted via API (405) or ORM (PermissionDenied)
    assert mgr_client.delete(f"/api/v1/imports/{ok_data['id']}/").status_code == 405
    with pytest.raises(PermissionDenied):
        DataImport.objects.get(id=ok_data["id"]).delete()


@pytest.mark.django_db
def test_ecp_electoral_setup_csv_importers_end_to_end(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.PRIVATE_IMPORTS_ROOT = tmp_path / "private_imports"
    manager = _make_admin("ecp_mgr", AdminRole.SUPER_ADMIN)
    client = APIClient()
    client.force_authenticate(user=manager)

    now = timezone.now()
    election = Election.objects.create(
        code="ECP-CSV-2026",
        title="ECP CSV Election",
        status=ElectionStatus.DRAFT,
        scheduled_start_at=now + timedelta(days=2),
        scheduled_end_at=now + timedelta(days=3),
        created_by=manager,
        updated_by=manager,
    )

    steps = [
        (
            DataImportType.CONSTITUENCIES,
            "constituencies.csv",
            "code,name,assembly_type,province,parent_na_code,expected_eligible_voters\n"
            "NA-901,Lahore CSV NA,NATIONAL,Punjab,,100\n"
            "PP-901,Lahore CSV PA,PROVINCIAL,Punjab,NA-901,100\n",
        ),
        (
            DataImportType.BLOCK_MAPPINGS,
            "blocks.csv",
            "block_code,province,city,na_constituency_code,pa_constituency_code,na_voter_count,pa_voter_count\n"
            "BLK-CSV-01,Punjab,Lahore,NA-901,PP-901,100,100\n",
        ),
        (
            DataImportType.PARTIES,
            "parties.csv",
            "code,name,short_name,symbol_code,symbol_name\n"
            "CSV-P1,CSV Civic Party,CCP,LAMP,Lamp\n",
        ),
        (
            DataImportType.CANDIDATES,
            "candidates.csv",
            "constituency_code,full_name,party_code,symbol_code,ballot_position\n"
            "NA-901,Imran Siddiqui,CSV-P1,LAMP,1\n"
            "PP-901,Sadia Noor,CSV-P1,LAMP,1\n",
        ),
        (
            DataImportType.POLLING_STATIONS,
            "stations.csv",
            "code,name,province,city,booth_count,constituency_code\n"
            "PS-CSV-NA,Model School NA,Punjab,Lahore,2,NA-901\n"
            "PS-CSV-PA,Model School PA,Punjab,Lahore,2,PP-901\n",
        ),
        (
            DataImportType.SERIAL_RANGES,
            "ranges.csv",
            "polling_station_code,constituency_code,block_code,serial_start,serial_end\n"
            "PS-CSV-NA,NA-901,BLK-CSV-01,1,100\n"
            "PS-CSV-PA,PP-901,BLK-CSV-01,1,100\n",
        ),
    ]

    for imp_type, fname, content in steps:
        up = client.post(
            "/api/v1/imports/upload/",
            {"import_type": imp_type, "election": str(election.id), "filename": fname, "csv_content": content},
            format="json",
        )
        assert up.status_code == 201, f"{imp_type} upload failed: {up.json()}"
        assert up.json()["status"] == DataImportStatus.VALIDATED, (
            f"{imp_type} errors: {client.get(f'/api/v1/imports/{up.json()['id']}/errors/').json()}"
        )
        pr = client.post(f"/api/v1/imports/{up.json()['id']}/promote/")
        assert pr.status_code == 200, f"{imp_type} promote failed: {pr.json()}"
        assert pr.json()["status"] == DataImportStatus.PROMOTED

    # Confirm summary endpoint works and reconciliation now passes!
    summary = client.get("/api/v1/imports/summary/")
    assert summary.status_code == 200
    assert summary.json()["promoted_imports"] == 6

    rec = client.get(f"/api/v1/elections/{election.id}/reconciliation/")
    assert rec.status_code == 200
    assert rec.json()["is_reconciled"] is True
