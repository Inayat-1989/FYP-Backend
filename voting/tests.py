from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.authentication import hash_session_token
from accounts.models import AdministrativeUser
from blind_crypto.services import (
    blind_token,
    generate_random_ballot_token,
    unblind_signature,
)
from candidates.models import Candidate, ElectionCandidate, ElectoralSymbol, PoliticalParty
from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency
from core.enums import AdminRole, AssemblyType, AuthMethod, CivilStatus, ElectionStatus
from core.validators import compute_cnic_lookup_hash, normalize_cnic
from elections.models import Election
from elections.services import transition_election_status
from voters.models import NadraCitizen, Voter
from voters.utils import encrypt_cnic
from voting.models import AnonymousBallot, VoterSession


def _setup_voting_scenario():
    admin = AdministrativeUser.objects.create_user(
        username="vote_admin",
        email="vote_admin@evoting.local",
        password="StrongVoteAdminPassword123!",
        role=AdminRole.ELECTION_MANAGER,
    )
    admin.set_pin("123456")
    admin.save(update_fields=["pin_hash", "pin_updated_at"])

    now = timezone.now()
    election = Election.objects.create(
        code="VOTE-S6-2026",
        title="Blind Signature Test Election",
        title_ur="خفیہ بیلٹ ٹیسٹ الیکشن",
        status=ElectionStatus.OPEN,
        scheduled_start_at=now - timedelta(minutes=10),
        scheduled_end_at=now + timedelta(hours=4),
        opened_at=now,
        frozen_at=now,
        created_by=admin,
        updated_by=admin,
    )
    na = Constituency.objects.create(code="NA-S6", name="NA S6", assembly_type=AssemblyType.NATIONAL, province="Punjab")
    pa = Constituency.objects.create(
        code="PP-S6",
        name="PP S6",
        assembly_type=AssemblyType.PROVINCIAL,
        parent_na_constituency=na,
        province="Punjab",
    )
    block = BlockCode.objects.create(code="BLK-S6", province="Punjab", city="Lahore")
    ec_na = ElectionConstituency.objects.create(
        election=election,
        constituency=na,
        assembly_type=AssemblyType.NATIONAL,
        expected_eligible_voters=10,
    )
    ec_pa = ElectionConstituency.objects.create(
        election=election,
        constituency=pa,
        assembly_type=AssemblyType.PROVINCIAL,
        expected_eligible_voters=10,
    )
    ElectionBlockMapping.objects.create(
        election=election,
        block_code=block,
        na_election_constituency=ec_na,
        pa_election_constituency=ec_pa,
        na_voter_count=10,
        pa_voter_count=10,
    )

    party = PoliticalParty.objects.create(code="PS6", name="Accessibility Party", name_ur="رسائی پارٹی")
    sym1 = ElectoralSymbol.objects.create(
        code="SYM-S6-1",
        name="Lantern",
        name_ur="لالٹین",
        party=party,
        tts_label="Lantern",
        accessible_description="Lantern symbol",
    )
    sym2 = ElectoralSymbol.objects.create(
        code="SYM-S6-2",
        name="Book",
        name_ur="کتاب",
        tts_label="Book",
        accessible_description="Book symbol",
    )
    c_na1 = Candidate.objects.create(full_name="Dr. Ayesha", full_name_ur="ڈاکٹر عائشہ", party=party)
    c_na2 = Candidate.objects.create(full_name="Kamran Ali", full_name_ur="کامران علی")
    c_pa1 = Candidate.objects.create(full_name="Nadia Shah", full_name_ur="نادیہ شاہ", party=party)

    ecand_na1 = ElectionCandidate.objects.create(
        election=election,
        election_constituency=ec_na,
        candidate=c_na1,
        party=party,
        symbol=sym1,
        ballot_position=1,
        tts_label="Option 1: Dr. Ayesha",
        tts_label_ur="آپشن 1: ڈاکٹر عائشہ",
    )
    ElectionCandidate.objects.create(
        election=election,
        election_constituency=ec_na,
        candidate=c_na2,
        symbol=sym2,
        ballot_position=2,
        tts_label="Option 2: Kamran Ali",
        tts_label_ur="آپشن 2: کامران علی",
    )
    ecand_pa1 = ElectionCandidate.objects.create(
        election=election,
        election_constituency=ec_pa,
        candidate=c_pa1,
        party=party,
        symbol=sym1,
        ballot_position=1,
        tts_label="Option 1: Nadia Shah",
        tts_label_ur="آپشن 1: نادیہ شاہ",
    )

    cnic = normalize_cnic("35202-7777777-7")
    citizen = NadraCitizen.objects.create(
        cnic_encrypted=encrypt_cnic(cnic),
        cnic_lookup_hash=compute_cnic_lookup_hash(cnic),
        cnic_last4=cnic[-4:],
        full_name="Blind Voter One",
        full_name_ur="ووٹر ون",
        civil_status=CivilStatus.ACTIVE,
        is_disabled=True,
        is_deceased=False,
        province="Punjab",
        city="Lahore",
        block_code=block,
        serial_number=7,
    )
    voter = Voter.objects.create(
        election=election,
        citizen=citizen,
        na_election_constituency=ec_na,
        pa_election_constituency=ec_pa,
    )
    raw_token = "voter-session-secret-token-s6"
    VoterSession.objects.create(
        voter=voter,
        auth_method=AuthMethod.CNIC_FIRST,
        token_hash=hash_session_token(raw_token),
        expires_at=now + timedelta(minutes=15),
    )
    return {
        "admin": admin,
        "election": election,
        "ec_na": ec_na,
        "ec_pa": ec_pa,
        "ecand_na1": ecand_na1,
        "ecand_pa1": ecand_pa1,
        "voter_token": raw_token,
    }


@pytest.mark.django_db
def test_anonymous_ballot_schema_unlinkability_and_immutability_invariants():
    """Strict ADR-012 check: AnonymousBallot has ZERO voter/citizen/session/admin FKs."""
    forbidden_field_names = {
        "voter",
        "citizen",
        "nadra_citizen",
        "voter_session",
        "voting_participation",
        "created_by",
        "updated_by",
        "user",
    }
    actual_field_names = {f.name for f in AnonymousBallot._meta.get_fields()}
    assert forbidden_field_names.isdisjoint(actual_field_names)


@pytest.mark.django_db
def test_end_to_end_rsa_blind_signature_na_pa_voting_replay_guards_and_results_embargo():
    env = _setup_voting_scenario()
    voter_client = APIClient()
    voter_client.credentials(HTTP_AUTHORIZATION=f"Bearer {env['voter_token']}")
    anon_client = APIClient()  # ZERO authentication headers or cookies!
    admin_client = APIClient()
    admin_client.force_authenticate(user=env["admin"])

    # 1. Fetch eligible NA & PA ballots + RSA public keys
    me_ballots = voter_client.get("/api/v1/voting/ballots/me/")
    assert me_ballots.status_code == 200, me_ballots.json()
    b_data = me_ballots.json()
    assert b_data["already_voted_na"] is False
    assert b_data["already_voted_pa"] is False
    na_pub = b_data["national_ballot"]["signing_public_key"]
    pa_pub = b_data["provincial_ballot"]["signing_public_key"]

    # 2. Client blinds random NA token -> server locks VotingParticipation(NA) & blind-signs
    na_token = generate_random_ballot_token()
    na_blinded, na_r = blind_token(
        token_hex=na_token,
        n_hex=na_pub["public_modulus_hex"],
        e=na_pub["public_exponent"],
    )
    na_auth = voter_client.post(
        "/api/v1/voting/authorizations/",
        {"assembly_type": AssemblyType.NATIONAL, "blinded_token_hex": na_blinded},
        format="json",
    )
    assert na_auth.status_code == 200, na_auth.json()
    na_unblinded_sig = unblind_signature(
        blinded_sig_hex=na_auth.json()["blinded_signature_hex"],
        r_hex=na_r,
        n_hex=na_pub["public_modulus_hex"],
    )

    # 3. Double-vote on NA strictly blocked (409 ALREADY_VOTED + bilingual Urdu error)
    na_dup = voter_client.post(
        "/api/v1/voting/authorizations/",
        {"assembly_type": AssemblyType.NATIONAL, "blinded_token_hex": na_blinded},
        format="json",
    )
    assert na_dup.status_code == 409
    assert na_dup.json()["error"]["code"] == "ALREADY_VOTED"
    assert na_dup.json()["error"]["details"]["accessible_message_ur"]

    # 4. Unauthenticated anonymous NA ballot cast succeeds!
    forged = anon_client.post(
        "/api/v1/voting/ballots/",
        {
            "election_constituency": str(env["ec_na"].id),
            "election_candidate": str(env["ecand_na1"].id),
            "token_hex": na_token,
            "unblinded_signature_hex": "deadbeef1234567890",
        },
        format="json",
    )
    assert forged.status_code == 401
    assert forged.json()["error"]["code"] == "INVALID_BLIND_SIGNATURE"

    wrong_cand = anon_client.post(
        "/api/v1/voting/ballots/",
        {
            "election_constituency": str(env["ec_na"].id),
            "election_candidate": str(env["ecand_pa1"].id),
            "token_hex": na_token,
            "unblinded_signature_hex": na_unblinded_sig,
        },
        format="json",
    )
    assert wrong_cand.status_code == 400
    assert wrong_cand.json()["error"]["code"] == "CANDIDATE_CONSTITUENCY_MISMATCH"

    cast_na = anon_client.post(
        "/api/v1/voting/ballots/",
        {
            "election_constituency": str(env["ec_na"].id),
            "election_candidate": str(env["ecand_na1"].id),
            "token_hex": na_token,
            "unblinded_signature_hex": na_unblinded_sig,
        },
        format="json",
    )
    assert cast_na.status_code == 201, cast_na.json()
    assert cast_na.json()["receipt_code"].startswith("RCPT-")

    # Replay same unblinded token -> strictly blocked (409 BALLOT_TOKEN_REPLAY)
    replay_na = anon_client.post(
        "/api/v1/voting/ballots/",
        {
            "election_constituency": str(env["ec_na"].id),
            "election_candidate": str(env["ecand_na1"].id),
            "token_hex": na_token,
            "unblinded_signature_hex": na_unblinded_sig,
        },
        format="json",
    )
    assert replay_na.status_code == 409
    assert replay_na.json()["error"]["code"] == "BALLOT_TOKEN_REPLAY"

    # 5. PA ballot remains completely independent after NA vote!
    pa_token = generate_random_ballot_token()
    pa_blinded, pa_r = blind_token(
        token_hex=pa_token,
        n_hex=pa_pub["public_modulus_hex"],
        e=pa_pub["public_exponent"],
    )
    pa_auth = voter_client.post(
        "/api/v1/voting/authorizations/",
        {"assembly_type": AssemblyType.PROVINCIAL, "blinded_token_hex": pa_blinded},
        format="json",
    )
    assert pa_auth.status_code == 200
    pa_unblinded_sig = unblind_signature(
        blinded_sig_hex=pa_auth.json()["blinded_signature_hex"],
        r_hex=pa_r,
        n_hex=pa_pub["public_modulus_hex"],
    )
    cast_pa = anon_client.post(
        "/api/v1/voting/ballots/",
        {
            "election_constituency": str(env["ec_pa"].id),
            "election_candidate": str(env["ecand_pa1"].id),
            "token_hex": pa_token,
            "unblinded_signature_hex": pa_unblinded_sig,
        },
        format="json",
    )
    assert cast_pa.status_code == 201

    # AnonymousBallot is strictly immutable at ORM level
    ballot_obj = AnonymousBallot.objects.first()
    assert ballot_obj is not None
    with pytest.raises(PermissionDenied):
        ballot_obj.delete()
    with pytest.raises(PermissionDenied):
        ballot_obj.save()

    # 6. Results Embargo While OPEN: turnout allowed, candidate tallies strictly blocked (409)
    turnout = admin_client.get(f"/api/v1/results/turnout/?election={env['election'].id}")
    assert turnout.status_code == 200
    t_data = turnout.json()
    assert t_data["results_embargoed"] is True
    assert t_data["national_participation_count"] == 1
    assert t_data["provincial_participation_count"] == 1

    embargoed_get = admin_client.get(f"/api/v1/results/elections/{env['election'].id}/")
    assert embargoed_get.status_code == 409
    assert embargoed_get.json()["error"]["code"] == "RESULTS_EMBARGOED_WHILE_OPEN"

    embargoed_compute = admin_client.post(f"/api/v1/results/elections/{env['election'].id}/compute/")
    assert embargoed_compute.status_code == 409

    # 7. Close election -> compute tallies -> Participation vs AnonymousBallots reconciled 100%!
    transition_election_status(
        election=env["election"],
        target_status=ElectionStatus.CLOSED,
        actor=env["admin"],
        reason="Voting window completed.",
    )
    computed = admin_client.post(f"/api/v1/results/elections/{env['election'].id}/compute/")
    assert computed.status_code == 200, computed.json()
    r_data = computed.json()
    assert r_data["all_constituencies_reconciled"] is True
    na_res = next(c for c in r_data["constituencies"] if c["constituency_code"] == "NA-S6")
    assert na_res["total_participation_count"] == 1
    assert na_res["total_anonymous_ballots"] == 1
    assert na_res["is_reconciled"] is True
    assert na_res["winner_candidate_name"] == "Dr. Ayesha"
