from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AdministrativeUser
from candidates.models import Candidate
from constituencies.models import Constituency, ElectionConstituency
from core.enums import AdminRole, AssemblyType, ElectionStatus
from elections.models import Election


def _make_manager() -> AdministrativeUser:
    user = AdministrativeUser.objects.create_user(
        username="cand_mgr",
        email="cand@example.com",
        password="StrongTestPassword123!",
        role=AdminRole.ELECTION_MANAGER,
    )
    user.set_pin("123456")
    user.save(update_fields=["pin_hash", "pin_updated_at"])
    return user


@pytest.mark.django_db
def test_candidates_bilingual_tts_autogeneration_conflicts_and_freeze():
    manager = _make_manager()
    client = APIClient()
    client.force_authenticate(user=manager)

    party = client.post(
        "/api/v1/candidates/parties/",
        {"code": "DEM-A", "name": "Demo Party Alpha", "name_ur": "ڈیمو پارٹی الفا", "short_name": "DPA"},
        format="json",
    )
    assert party.status_code == 201
    party_id = party.json()["id"]

    sym1 = client.post(
        "/api/v1/candidates/symbols/",
        {
            "code": "SYM-BOOK",
            "name": "Book",
            "name_ur": "کتاب",
            "party": party_id,
            "tts_label": "Open Book",
            "tts_label_ur": "کھلی کتاب",
            "accessible_description": "An open book symbol representing education.",
            "accessible_description_ur": "تعلیم کی علامت کھلی کتاب۔",
        },
        format="json",
    )
    assert sym1.status_code == 201
    sym1_id = sym1.json()["id"]

    sym2 = client.post(
        "/api/v1/candidates/symbols/",
        {
            "code": "SYM-STAR",
            "name": "Star",
            "name_ur": "ستارہ",
            "tts_label": "Five-Pointed Star",
            "tts_label_ur": "پانچ کونوں والا ستارہ",
            "accessible_description": "A bright five-pointed star symbol.",
        },
        format="json",
    )
    assert sym2.status_code == 201
    sym2_id = sym2.json()["id"]

    c1 = client.post(
        "/api/v1/candidates/",
        {
            "full_name": "Ali Hassan",
            "full_name_ur": "علی حسن",
            "cnic": "35202-1234567-1",
            "party": party_id,
        },
        format="json",
    )
    assert c1.status_code == 201
    assert "cnic_lookup_hash" not in c1.json()
    assert Candidate.objects.get(id=c1.json()["id"]).cnic_lookup_hash != ""

    c2 = client.post(
        "/api/v1/candidates/",
        {"full_name": "Sara Ahmed", "full_name_ur": "سارہ احمد"},
        format="json",
    )
    assert c2.status_code == 201

    now = timezone.now()
    election = Election.objects.create(
        code="CAND-2026",
        title="Candidate Test",
        scheduled_start_at=now + timedelta(hours=1),
        scheduled_end_at=now + timedelta(hours=6),
        created_by=manager,
        updated_by=manager,
    )
    na = Constituency.objects.create(
        code="NA-130",
        name="Lahore NA-130",
        assembly_type=AssemblyType.NATIONAL,
        province="Punjab",
    )
    ec = ElectionConstituency.objects.create(
        election=election,
        constituency=na,
        assembly_type=AssemblyType.NATIONAL,
        expected_eligible_voters=100,
    )

    # Nominate c1 at ballot position 1 without manual TTS -> auto-populates bilingual EN + UR prompts
    nom1 = client.post(
        "/api/v1/candidates/nominations/",
        {
            "election_constituency": str(ec.id),
            "candidate": c1.json()["id"],
            "symbol": sym1_id,
            "ballot_position": 1,
        },
        format="json",
    )
    assert nom1.status_code == 201, nom1.json()
    nom1_data = nom1.json()
    assert "Option 1: Ali Hassan" in nom1_data["tts_label"]
    assert "Open Book" in nom1_data["tts_label"]
    assert "آپشن 1" in nom1_data["tts_label_ur"]
    assert "Spacebar" in nom1_data["confirmation_prompt"]
    assert "درمیان والا بڑا بٹن" in nom1_data["confirmation_prompt_ur"]

    # Duplicate symbol in same constituency -> 409
    dup_sym = client.post(
        "/api/v1/candidates/nominations/",
        {
            "election_constituency": str(ec.id),
            "candidate": c2.json()["id"],
            "symbol": sym1_id,
            "ballot_position": 2,
        },
        format="json",
    )
    assert dup_sym.status_code == 409
    assert dup_sym.json()["error"]["code"] == "DUPLICATE_CONSTITUENCY_SYMBOL"

    # Duplicate ballot position in same constituency -> 409
    dup_pos = client.post(
        "/api/v1/candidates/nominations/",
        {
            "election_constituency": str(ec.id),
            "candidate": c2.json()["id"],
            "symbol": sym2_id,
            "ballot_position": 1,
        },
        format="json",
    )
    assert dup_pos.status_code == 409
    assert dup_pos.json()["error"]["code"] == "DUPLICATE_BALLOT_POSITION"

    # Freeze election -> PATCH nomination blocked with 400 ELECTION_FROZEN
    election.status = ElectionStatus.SCHEDULED
    election.save(update_fields=["status"])
    frozen = client.patch(
        f"/api/v1/candidates/nominations/{nom1_data['id']}/",
        {"ballot_position": 5},
        format="json",
    )
    assert frozen.status_code == 400
    assert frozen.json()["error"]["code"] == "ELECTION_FROZEN"

    # DELETE blocked
    assert client.delete(f"/api/v1/candidates/nominations/{nom1_data['id']}/").status_code == 405
