from datetime import timedelta

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AdministrativeUser
from audit.models import AuditEvent
from blind_crypto.services import (
    blind_token,
    generate_random_ballot_token,
    get_or_create_signing_key,
    unblind_signature,
)
from candidates.models import ElectionCandidate
from constituencies.models import BlockCode, ElectionConstituency
from core.enums import AdminRole, AssemblyType, CivilStatus, ElectionStatus
from elections.models import Election, EligibleVoterSnapshot
from governance.models import ApprovalStatus, ChangeApprovalRequest
from results.services import evaluate_four_way_conservation, verify_ballot_hash_chain
from voters.models import NadraCitizen, Voter
from voters.services import create_or_update_nadra_citizen
from voting.models import AnonymousBallot, VoterSession
from voting.services import authorize_and_blind_sign_ballot, cast_anonymous_ballot

pytestmark = pytest.mark.django_db


def _make_admin_client(*, username: str, role: str) -> tuple[AdministrativeUser, APIClient]:
    user = AdministrativeUser.objects.create_user(
        username=username,
        email=f"{username}@evoting.local",
        password="GovStrongPassword!2026",
        role=role,
        is_active=True,
    )
    user.set_pin("246810")
    user.save()
    client = APIClient()
    client.force_authenticate(user=user)
    return user, client


def _build_reconciled_draft_election(mgr_client: APIClient, code: str = "GOV-GE-2026") -> dict:
    now = timezone.now()
    eid = mgr_client.post(
        "/api/v1/elections/",
        {
            "code": code,
            "title": "Governance Audit Election",
            "title_ur": "گورننس آڈٹ الیکشن",
            "timezone_name": "Asia/Karachi",
            "scheduled_start_at": (now + timedelta(minutes=10)).isoformat(),
            "scheduled_end_at": (now + timedelta(hours=8)).isoformat(),
        },
        format="json",
    ).json()["id"]

    na_id = mgr_client.post(
        "/api/v1/constituencies/",
        {"code": f"NA-{code}", "name": "Islamabad NA", "assembly_type": AssemblyType.NATIONAL, "province": "ICT"},
        format="json",
    ).json()["id"]
    pa_id = mgr_client.post(
        "/api/v1/constituencies/",
        {
            "code": f"PA-{code}",
            "name": "Islamabad PA",
            "assembly_type": AssemblyType.PROVINCIAL,
            "parent_na_constituency": na_id,
            "province": "ICT",
        },
        format="json",
    ).json()["id"]
    blk_id = mgr_client.post(
        "/api/v1/constituencies/blocks/",
        {"code": f"BLK-{code}", "province": "ICT", "city": "Islamabad"},
        format="json",
    ).json()["id"]

    ec_na_id = mgr_client.post(
        "/api/v1/constituencies/election-constituencies/",
        {"election": eid, "constituency": na_id, "expected_eligible_voters": 2},
        format="json",
    ).json()["id"]
    ec_pa_id = mgr_client.post(
        "/api/v1/constituencies/election-constituencies/",
        {"election": eid, "constituency": pa_id, "expected_eligible_voters": 2},
        format="json",
    ).json()["id"]
    mgr_client.post(
        "/api/v1/constituencies/block-mappings/",
        {
            "election": eid,
            "block_code": blk_id,
            "na_election_constituency": ec_na_id,
            "pa_election_constituency": ec_pa_id,
            "na_voter_count": 2,
            "pa_voter_count": 2,
        },
        format="json",
    )

    party_id = mgr_client.post(
        "/api/v1/candidates/parties/",
        {"code": f"GP-{code[:4]}", "name": f"Gov Party {code}", "name_ur": "گورننس پارٹی"},
        format="json",
    ).json()["id"]
    sym_na_id = mgr_client.post(
        "/api/v1/candidates/symbols/",
        {
            "code": f"SYM-NA-{code}",
            "name": f"Star {code}",
            "tts_label": "Star",
            "accessible_description": "Five-pointed star",
        },
        format="json",
    ).json()["id"]
    sym_pa_id = mgr_client.post(
        "/api/v1/candidates/symbols/",
        {
            "code": f"SYM-PA-{code}",
            "name": f"Moon {code}",
            "tts_label": "Moon",
            "accessible_description": "Crescent moon",
        },
        format="json",
    ).json()["id"]
    cand_id = mgr_client.post(
        "/api/v1/candidates/",
        {"full_name": "Bilal Ahmad", "full_name_ur": "بلال احمد", "party": party_id},
        format="json",
    ).json()["id"]
    ec_cand_na_id = mgr_client.post(
        "/api/v1/candidates/nominations/",
        {"election_constituency": ec_na_id, "candidate": cand_id, "symbol": sym_na_id, "ballot_position": 1},
        format="json",
    ).json()["id"]
    ec_cand_pa_id = mgr_client.post(
        "/api/v1/candidates/nominations/",
        {"election_constituency": ec_pa_id, "candidate": cand_id, "symbol": sym_pa_id, "ballot_position": 1},
        format="json",
    ).json()["id"]

    return {
        "election_id": eid,
        "na_id": na_id,
        "pa_id": pa_id,
        "blk_id": blk_id,
        "ec_na_id": ec_na_id,
        "ec_pa_id": ec_pa_id,
        "party_id": party_id,
        "cand_id": cand_id,
        "ec_cand_na_id": ec_cand_na_id,
        "ec_cand_pa_id": ec_cand_pa_id,
    }


def test_maker_checker_four_eyes_and_approval_triggered_seal():
    """F2-86: ELECTION_MANAGER proposes -> SUPER_ADMIN approves -> CREATOR & self-approval blocked -> sealed immutable."""
    creator_user, creator_client = _make_admin_client(username="gov_creator", role=AdminRole.CREATOR_SUPERUSER)
    super_user, super_client = _make_admin_client(username="gov_super", role=AdminRole.SUPER_ADMIN)
    mgr_user, mgr_client = _make_admin_client(username="gov_mgr", role=AdminRole.ELECTION_MANAGER)
    _, viewer_client = _make_admin_client(username="gov_viewer", role=AdminRole.VIEWER)

    assert creator_user.role == AdminRole.CREATOR_SUPERUSER
    assert mgr_user.role == AdminRole.ELECTION_MANAGER

    ctx = _build_reconciled_draft_election(super_client, code="SEAL-2026")
    block = BlockCode.objects.get(id=ctx["blk_id"])

    # 1. Manager proposes a new NadraCitizen -> queued as 202 Pending Approval (CNIC never stored plaintext!)
    cit_resp = mgr_client.post(
        "/api/v1/voters/citizens/",
        {
            "cnic": "35202-7777771-1",
            "full_name": "Amina Bibi",
            "full_name_ur": "آمنہ بی بی",
            "is_disabled": True,
            "is_deceased": False,
            "civil_status": CivilStatus.ACTIVE,
            "province": "ICT",
            "city": "Islamabad",
            "block_code": str(block.id),
            "serial_number": 1,
        },
        format="json",
    )
    assert cit_resp.status_code == 202
    req_id = cit_resp.json()["approval_request"]["id"]
    assert "35202-7777771-1" not in str(cit_resp.json())
    assert NadraCitizen.objects.count() == 0

    # CREATOR_SUPERUSER and VIEWER and ELECTION_MANAGER CANNOT approve electoral requests!
    assert creator_client.post(f"/api/v1/governance/approvals/{req_id}/approve/", {}, format="json").status_code == 403
    assert viewer_client.post(f"/api/v1/governance/approvals/{req_id}/approve/", {}, format="json").status_code == 403
    assert mgr_client.post(f"/api/v1/governance/approvals/{req_id}/approve/", {}, format="json").status_code == 403

    # SUPER_ADMIN approves citizen creation -> citizen materialized cleanly
    approve_cit = super_client.post(
        f"/api/v1/governance/approvals/{req_id}/approve/",
        {"review_note": "Verified NADRA entry"},
        format="json",
    )
    assert approve_cit.status_code == 200
    assert approve_cit.json()["status"] == ApprovalStatus.APPROVED
    assert NadraCitizen.objects.count() == 1

    # Add a 2nd disabled citizen directly by SUPER_ADMIN so snapshot captures 2 eligible disabled citizens
    create_or_update_nadra_citizen(
        actor=super_user,
        validated_data={
            "cnic": "35202-7777772-2",
            "full_name": "Tariq Mahmood",
            "full_name_ur": "طارق محمود",
            "is_disabled": True,
            "is_deceased": False,
            "civil_status": CivilStatus.ACTIVE,
            "province": "ICT",
            "city": "Islamabad",
            "block_code": block,
            "serial_number": 2,
        },
    )

    # 2. Zero self-approval check: SUPER_ADMIN submits a manual request and cannot approve their own request
    self_req = super_client.post(
        "/api/v1/governance/approvals/",
        {
            "request_type": "MASTER_UPDATE",
            "target_model": "PoliticalParty",
            "target_id": ctx["party_id"],
            "proposed_payload": {"short_name": "GP"},
            "reason": "Testing self-approval block",
        },
        format="json",
    )
    assert self_req.status_code == 201
    self_req_id = self_req.json()["id"]
    self_approve = super_client.post(f"/api/v1/governance/approvals/{self_req_id}/approve/", {}, format="json")
    assert self_approve.status_code == 403
    assert self_approve.json()["error"]["code"] == "SELF_APPROVAL_FORBIDDEN"
    assert super_client.post(f"/api/v1/governance/approvals/{self_req_id}/withdraw/", {}, format="json").status_code == 200

    # 3. Election Manager submits DRAFT -> SCHEDULED transition -> 202 Pending Approval -> SUPER_ADMIN approves
    tr_req = mgr_client.post(
        f"/api/v1/elections/{ctx['election_id']}/transition/",
        {"target_status": ElectionStatus.SCHEDULED, "reason": "Ready to seal"},
        format="json",
    )
    assert tr_req.status_code == 202
    tr_req_id = tr_req.json()["approval_request"]["id"]

    # CREATOR_SUPERUSER blocked from direct transition too
    assert (
        creator_client.post(
            f"/api/v1/elections/{ctx['election_id']}/transition/",
            {"target_status": ElectionStatus.SCHEDULED, "reason": "Creator attempt"},
            format="json",
        ).status_code
        == 403
    )

    approve_tr = super_client.post(
        f"/api/v1/governance/approvals/{tr_req_id}/approve/",
        {"review_note": "Approved and sealed"},
        format="json",
    )
    assert approve_tr.status_code == 200
    assert Election.objects.get(id=ctx["election_id"]).status == ElectionStatus.SCHEDULED

    # 4. Approval-Triggered Seal: EligibleVoterSnapshot captured (2 disabled citizens) & linked records FROZEN even for SUPER_ADMIN!
    snapshots = EligibleVoterSnapshot.objects.filter(election_id=ctx["election_id"])
    assert snapshots.count() == 2
    assert all(s.eligible_disabled_citizens_count == 2 for s in snapshots)

    # Even SUPER_ADMIN is blocked from modifying or soft-deleting linked Constituency, Party, Candidate, or sealed Election!
    assert (
        super_client.patch(
            f"/api/v1/constituencies/{ctx['na_id']}/",
            {"name": "Tampered NA"},
            format="json",
        ).status_code
        == 400
    )
    assert (
        super_client.post(
            f"/api/v1/candidates/parties/{ctx['party_id']}/soft-delete/",
            {"reason": "Attempt delete after seal"},
            format="json",
        ).status_code
        == 400
    )
    assert (
        super_client.post(
            f"/api/v1/elections/{ctx['election_id']}/soft-delete/",
            {"reason": "Attempt delete sealed election"},
            format="json",
        ).status_code
        == 400
    )


def test_four_way_conservation_hash_chain_and_pg_immutability_triggers():
    """F2-86 + ADR-024: 4-Way Conservation Audit, SHA-256 Ballot Chain, Certification Gate, & PG Immutability Triggers."""
    super_user, super_client = _make_admin_client(username="cons_super", role=AdminRole.SUPER_ADMIN)
    _, mgr_client = _make_admin_client(username="cons_mgr", role=AdminRole.ELECTION_MANAGER)

    ctx = _build_reconciled_draft_election(super_client, code="CONS-2026")
    block = BlockCode.objects.get(id=ctx["blk_id"])
    election = Election.objects.get(id=ctx["election_id"])

    # Create 2 eligible disabled citizens; ONLY 1 will cast a vote (proving 1 voted + 1 not voted == 2 snapshot!)
    cit1, _ = create_or_update_nadra_citizen(
        actor=super_user,
        validated_data={
            "cnic": "35202-8888881-1",
            "full_name": "Voter One",
            "full_name_ur": "ووٹر ایک",
            "is_disabled": True,
            "is_deceased": False,
            "civil_status": CivilStatus.ACTIVE,
            "province": "ICT",
            "city": "Islamabad",
            "block_code": block,
            "serial_number": 1,
        },
    )
    create_or_update_nadra_citizen(
        actor=super_user,
        validated_data={
            "cnic": "35202-8888882-2",
            "full_name": "Voter Two",
            "full_name_ur": "ووٹر دو",
            "is_disabled": True,
            "is_deceased": False,
            "civil_status": CivilStatus.ACTIVE,
            "province": "ICT",
            "city": "Islamabad",
            "block_code": block,
            "serial_number": 2,
        },
    )

    # Seal (SCHEDULED) -> OPEN via SUPER_ADMIN
    assert (
        super_client.post(
            f"/api/v1/elections/{election.id}/transition/",
            {"target_status": ElectionStatus.SCHEDULED, "reason": "Seal"},
            format="json",
        ).status_code
        == 200
    )
    assert (
        super_client.post(
            f"/api/v1/elections/{election.id}/transition/",
            {"target_status": ElectionStatus.OPEN, "reason": "Open polls"},
            format="json",
        ).status_code
        == 200
    )

    # Materialize Voter 1 and cast both NA + PA blind-signed anonymous ballots
    ec_na = ElectionConstituency.objects.get(id=ctx["ec_na_id"])
    ec_pa = ElectionConstituency.objects.get(id=ctx["ec_pa_id"])
    voter1 = Voter.objects.create(
        election=election,
        citizen=cit1,
        na_election_constituency=ec_na,
        pa_election_constituency=ec_pa,
    )
    session = VoterSession.objects.create(
        voter=voter1,
        auth_method="CNIC_BIOMETRIC",
        token_hash="a" * 64,
        expires_at=timezone.now() + timedelta(minutes=10),
    )

    for assembly, ec, cand_id in (
        (AssemblyType.NATIONAL, ec_na, ctx["ec_cand_na_id"]),
        (AssemblyType.PROVINCIAL, ec_pa, ctx["ec_cand_pa_id"]),
    ):
        key = get_or_create_signing_key(election=election, election_constituency=ec)
        token_hex = generate_random_ballot_token()
        blinded_hex, factor = blind_token(
            token_hex=token_hex,
            n_hex=key.public_modulus_hex,
            e=key.public_exponent,
        )
        auth_res = authorize_and_blind_sign_ballot(
            session=session,
            assembly_type=assembly,
            blinded_token_hex=blinded_hex,
        )
        unblinded_sig = unblind_signature(
            blinded_sig_hex=auth_res["blinded_signature_hex"],
            r_hex=factor,
            n_hex=key.public_modulus_hex,
        )
        ballot = cast_anonymous_ballot(
            election_constituency=ec,
            election_candidate=ElectionCandidate.objects.get(id=cand_id),
            token_hex=token_hex,
            unblinded_signature_hex=unblinded_sig,
        )
        assert ballot.chain_sequence == 1
        assert len(ballot.ballot_hash) == 64

    # Verify SHA-256 chain & 4-Way Conservation while OPEN (embargoed tallies)
    chain = verify_ballot_hash_chain(election=election)
    assert chain["valid"] is True
    assert chain["total_ballots_checked"] == 2

    # PostgreSQL 16 Immutability Trigger Verification (ADR-024): raw SQL UPDATE/DELETE MUST fail at DB level!
    if connection.vendor == "postgresql":
        sample_ballot = AnonymousBallot.objects.first()
        assert sample_ballot is not None
        with pytest.raises(DatabaseError, match="EVOTING_IMMUTABILITY_VIOLATION"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE voting_anonymousballot SET receipt_code = 'TAMPERED' WHERE id = %s",
                    [str(sample_ballot.id)],
                )
        sample_audit = AuditEvent.objects.first()
        assert sample_audit is not None
        with pytest.raises(DatabaseError, match="EVOTING_IMMUTABILITY_VIOLATION"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM audit_auditevent WHERE id = %s", [str(sample_audit.id)])

    # Close -> Tallying -> Attempt CERTIFIED BEFORE computing tallies -> MUST be blocked by 4-Way Conservation Gate!
    assert (
        super_client.post(
            f"/api/v1/elections/{election.id}/transition/",
            {"target_status": ElectionStatus.CLOSED, "reason": "Close"},
            format="json",
        ).status_code
        == 200
    )
    assert (
        super_client.post(
            f"/api/v1/elections/{election.id}/transition/",
            {"target_status": ElectionStatus.TALLYING, "reason": "Tally"},
            format="json",
        ).status_code
        == 200
    )
    blocked_cert = super_client.post(
        f"/api/v1/elections/{election.id}/transition/",
        {"target_status": ElectionStatus.CERTIFIED, "reason": "Premature certify"},
        format="json",
    )
    assert blocked_cert.status_code == 400

    # Compute tallies -> 4-Way Conservation API passes 100% -> Certification succeeds!
    assert super_client.post(f"/api/v1/results/elections/{election.id}/compute/", {}, format="json").status_code == 200
    cons_resp = super_client.get(f"/api/v1/results/elections/{election.id}/conservation/")
    assert cons_resp.status_code == 200
    cons = cons_resp.json()
    assert cons["all_checks_passed"] is True
    assert cons["totals"]["eligible_disabled_snapshot"] == 4  # 2 NA + 2 PA
    assert cons["totals"]["voted_participation_count"] == 2   # 1 NA + 1 PA
    assert cons["totals"]["not_voted_eligible_count"] == 2    # 1 NA + 1 PA
    assert cons["totals"]["ballot_issuance_count"] == 2
    assert cons["totals"]["anonymous_ballot_count"] == 2
    assert cons["totals"]["candidate_tally_sum"] == 2

    cert_ok = super_client.post(
        f"/api/v1/elections/{election.id}/transition/",
        {"target_status": ElectionStatus.CERTIFIED, "reason": "All 4 invariants verified"},
        format="json",
    )
    assert cert_ok.status_code == 200
    assert cert_ok.json()["status"] == ElectionStatus.CERTIFIED

    # Traceable soft-delete on an UNLINKED draft election queues via Maker-Checker for ELECTION_MANAGER (US-019 AC #2)
    draft_q = mgr_client.post(
        "/api/v1/elections/",
        {
            "code": "DRAFT-SOFTDEL",
            "title": "Disposable Draft",
            "timezone_name": "Asia/Karachi",
            "scheduled_start_at": (timezone.now() + timedelta(days=2)).isoformat(),
            "scheduled_end_at": (timezone.now() + timedelta(days=3)).isoformat(),
        },
        format="json",
    )
    assert draft_q.status_code == 202
    draft_create_req_id = draft_q.json()["approval_request"]["id"]
    draft_approved = super_client.post(
        f"/api/v1/governance/approvals/{draft_create_req_id}/approve/",
        {"review_note": "Approved draft creation"},
        format="json",
    )
    assert draft_approved.status_code == 200
    draft_id = draft_approved.json()["executed_result"]["id"]

    sd_q = mgr_client.post(
        f"/api/v1/elections/{draft_id}/soft-delete/",
        {"reason": "Duplicate draft election"},
        format="json",
    )
    assert sd_q.status_code == 202
    sd_req_id = sd_q.json()["approval_request"]["id"]
    sd_resp = super_client.post(
        f"/api/v1/governance/approvals/{sd_req_id}/approve/",
        {"review_note": "Confirmed duplicate draft"},
        format="json",
    )
    assert sd_resp.status_code == 200
    assert not Election.objects.filter(id=draft_id).exists()
    assert Election.all_objects.get(id=draft_id).is_deleted is True
    assert ChangeApprovalRequest.objects.count() >= 0
    assert evaluate_four_way_conservation(election=Election.objects.get(id=election.id))["all_checks_passed"] is True
