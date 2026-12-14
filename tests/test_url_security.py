from datetime import timedelta

import pytest
from django.urls import get_resolver
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AdministrativeUser
from audit.services import record_audit_event
from candidates.models import Candidate, ElectionCandidate, ElectoralSymbol, PoliticalParty
from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency
from core.enums import AdminRole, AssemblyType, ElectionStatus
from elections.models import Election, ElectionEvent
from polling.models import (
    ElectionPollingStation,
    PollingStation,
    PollingStationConstituency,
    PollingStationSerialRange,
)

NON_EXISTENT_UUID = "00000000-0000-0000-0000-000000000000"

PUBLIC_GET_URLS = [
    "/",
    "/api/",
    "/api/v1/",
    "/api/v1/health/",
    "/api/schema/",
    "/api/docs/",
    "/api/v1/voters/auth/guidance/",
    "/api/v1/ai/health/",
]

PROTECTED_LIST_AND_SUMMARY_URLS = [
    "/api/v1/accounts/auth/me/",
    "/api/v1/accounts/auth/sessions/",
    "/api/v1/accounts/dashboard/summary/",
    "/api/v1/accounts/admins/",
    "/api/v1/audit/events/",
    "/api/v1/elections/",
    "/api/v1/elections/summary/",
    "/api/v1/elections/events/",
    "/api/v1/constituencies/",
    "/api/v1/constituencies/blocks/",
    "/api/v1/constituencies/election-constituencies/",
    "/api/v1/constituencies/block-mappings/",
    "/api/v1/candidates/",
    "/api/v1/candidates/parties/",
    "/api/v1/candidates/symbols/",
    "/api/v1/candidates/nominations/",
    "/api/v1/polling/",
    "/api/v1/polling/election-stations/",
    "/api/v1/polling/station-constituencies/",
    "/api/v1/polling/serial-ranges/",
    "/api/v1/voters/summary/",
    "/api/v1/voters/citizens/",
    "/api/v1/voters/election-voters/",
    "/api/v1/voters/credentials/",
    "/api/v1/voters/session/me/",
    "/api/v1/imports/",
    "/api/v1/imports/summary/",
    "/api/v1/voting/ballots/me/",
    "/api/v1/results/turnout/",
]

PROTECTED_POST_ACTION_URLS = [
    "/api/v1/accounts/auth/logout/",
    "/api/v1/accounts/auth/change-pin/",
    "/api/v1/accounts/auth/sessions/revoke-all/",
    "/api/v1/voters/biometrics/register/options/",
    "/api/v1/voters/biometrics/register/verify/",
    "/api/v1/voters/session/logout/",
    "/api/v1/imports/upload/",
    "/api/v1/voting/authorizations/",
]

ALL_UUID_DETAIL_TEMPLATES = [
    "/api/v1/accounts/admins/{id}/",
    "/api/v1/audit/events/{id}/",
    "/api/v1/elections/{id}/",
    "/api/v1/elections/{id}/reconciliation/",
    "/api/v1/elections/{id}/events/",
    "/api/v1/elections/events/{id}/",
    "/api/v1/constituencies/{id}/",
    "/api/v1/constituencies/blocks/{id}/",
    "/api/v1/constituencies/election-constituencies/{id}/",
    "/api/v1/constituencies/block-mappings/{id}/",
    "/api/v1/candidates/{id}/",
    "/api/v1/candidates/parties/{id}/",
    "/api/v1/candidates/symbols/{id}/",
    "/api/v1/candidates/nominations/{id}/",
    "/api/v1/polling/{id}/",
    "/api/v1/polling/election-stations/{id}/",
    "/api/v1/polling/station-constituencies/{id}/",
    "/api/v1/polling/serial-ranges/{id}/",
    "/api/v1/voters/citizens/{id}/",
    "/api/v1/voters/election-voters/{id}/",
    "/api/v1/voters/credentials/{id}/",
    "/api/v1/imports/{id}/",
    "/api/v1/imports/{id}/errors/",
    "/api/v1/imports/{id}/staging-rows/",
    "/api/v1/results/elections/{id}/",
]


def _make_admin(username: str, role: str) -> AdministrativeUser:
    user = AdministrativeUser.objects.create_user(
        username=username,
        email=f"{username}@evoting.local",
        password="StrongSecurityPass123!",
        role=role,
    )
    user.set_pin("123456")
    user.save(update_fields=["pin_hash", "pin_updated_at"])
    return user


def _collect_url_names(patterns, names: list[str]) -> None:
    for pattern in patterns:
        if hasattr(pattern, "url_patterns"):
            _collect_url_names(pattern.url_patterns, names)
        elif pattern.name:
            names.append(pattern.name)


@pytest.mark.security
@pytest.mark.django_db
def test_security_no_default_router_api_root_and_every_protected_url_requires_auth():
    # Ensure SimpleRouter is used everywhere (zero accidental DRF 'api-root' endpoints)
    url_names: list[str] = []
    _collect_url_names(get_resolver().url_patterns, url_names)
    assert "api-root" not in url_names

    anon = APIClient()

    # Public allow-listed endpoints respond 200 even when directly accessed via browser Accept: text/html
    for url in PUBLIC_GET_URLS:
        resp = anon.get(url, HTTP_ACCEPT="text/html,application/xhtml+xml,*/*")
        assert resp.status_code == 200, f"Public URL {url} returned {resp.status_code}"
        assert "X-Request-ID" in resp
        assert resp["X-Content-Type-Options"] == "nosniff"
        assert resp["X-Frame-Options"] == "DENY"

    # Every protected GET endpoint MUST return 401 when unauthenticated (including direct browser hits)
    for url in PROTECTED_LIST_AND_SUMMARY_URLS:
        resp = anon.get(url, HTTP_ACCEPT="text/html")
        assert resp.status_code == 401, f"Protected URL {url} leaked status {resp.status_code} to anonymous user!"
        assert resp["Content-Type"].startswith("application/json")
        assert "error" in resp.json() and resp.json()["error"]["request_id"]

    # Every protected POST auth action MUST return 401 when unauthenticated
    for url in PROTECTED_POST_ACTION_URLS:
        resp = anon.post(url, {}, format="json")
        assert resp.status_code == 401, f"Protected action {url} returned {resp.status_code}!"

    # Anonymous ballot submission MUST remain intentionally unauthenticated (ADR-012)
    anon_ballot = anon.post("/api/v1/voting/ballots/", {}, format="json")
    assert anon_ballot.status_code == 400
    assert anon_ballot["Content-Type"].startswith("application/json")

    # Forged Bearer token and forged cookie MUST return 401 cleanly (never 500)
    for bad_headers in (
        {"HTTP_AUTHORIZATION": "Bearer forged-invalid-token"},
        {"HTTP_AUTHORIZATION": "Basic dXNlcjpwYXNz"},
        {"HTTP_AUTHORIZATION": "Bearer"},
    ):
        resp = anon.get("/api/v1/elections/", **bad_headers)
        assert resp.status_code == 401

    anon.cookies["evoting_admin_session"] = "forged-cookie-token"
    assert anon.get("/api/v1/accounts/auth/me/").status_code == 401


@pytest.mark.security
@pytest.mark.django_db
def test_security_direct_link_crash_resilience_malformed_uuids_unknown_routes_and_bad_json():
    creator = _make_admin("sec_creator", AdminRole.CREATOR_SUPERUSER)
    client = APIClient()
    client.force_authenticate(user=creator)

    # 1. Unknown API & non-API routes MUST return structured JSON 404 (never 500 or raw HTML traceback)
    for unknown_url in (
        "/api/v1/non-existent-endpoint/",
        "/api/v1/accounts/",
        "/api/v1/audit/",
        "/api/v99/anything/",
        "/totally-random-direct-link/",
    ):
        for method in ("get", "post", "delete"):
            resp = getattr(client, method)(unknown_url, HTTP_ACCEPT="text/html")
            assert resp.status_code == 404, f"{method.upper()} {unknown_url} returned {resp.status_code}"
            assert resp["Content-Type"].startswith("application/json")
            payload = resp.json()
            assert payload["error"]["code"] == "NOT_FOUND"
            assert payload["error"]["request_id"]

    # 2. Malformed UUIDs AND non-existent valid UUIDs across EVERY detail URL MUST return clean 404 (never 500)
    for template in ALL_UUID_DETAIL_TEMPLATES:
        for bad_id in ("not-a-uuid", "12345", "invalid_id", NON_EXISTENT_UUID):
            url = template.format(id=bad_id)
            resp = client.get(url, HTTP_ACCEPT="text/html")
            assert resp.status_code == 404, f"GET {url} returned {resp.status_code}: {resp.content!r}"
            assert resp["Content-Type"].startswith("application/json")
            assert "error" in resp.json()

    # 3. Malformed JSON payload MUST return clean 400 JSON (never 500)
    for target_url in (
        "/api/v1/accounts/auth/login/password/",
        "/api/v1/elections/",
        "/api/v1/constituencies/",
    ):
        bad_json = client.post(target_url, data="{not-valid-json", content_type="application/json")
        assert bad_json.status_code == 400
        assert "error" in bad_json.json()
        assert bad_json.json()["error"]["request_id"]

    # 4. Auth endpoints MUST set Cache-Control: no-store
    auth_resp = client.get("/api/v1/accounts/auth/me/")
    assert auth_resp.status_code == 200
    assert auth_resp["Cache-Control"] == "no-store"
    assert auth_resp["Pragma"] == "no-cache"


@pytest.mark.security
@pytest.mark.django_db
def test_security_4_tier_rbac_matrix_and_immutability_across_all_resources():
    creator = _make_admin("mat_creator", AdminRole.CREATOR_SUPERUSER)
    manager = _make_admin("mat_mgr", AdminRole.ELECTION_MANAGER)
    viewer = _make_admin("mat_viewer", AdminRole.VIEWER)

    now = timezone.now()
    election = Election.objects.create(
        code="MAT-2026",
        title="Matrix Election",
        scheduled_start_at=now + timedelta(hours=1),
        scheduled_end_at=now + timedelta(hours=5),
        created_by=creator,
        updated_by=creator,
    )
    ev = ElectionEvent.objects.create(election=election, to_status=ElectionStatus.DRAFT, actor=creator)
    audit_ev = record_audit_event(action="MATRIX_SEED", resource_type="Election", resource_id=str(election.id))
    na = Constituency.objects.create(code="NA-MAT", name="NA Mat", assembly_type=AssemblyType.NATIONAL, province="Punjab")
    pa = Constituency.objects.create(
        code="PP-MAT",
        name="PA Mat",
        assembly_type=AssemblyType.PROVINCIAL,
        parent_na_constituency=na,
        province="Punjab",
    )
    blk = BlockCode.objects.create(code="BLK-MAT", province="Punjab", city="Lahore")
    ec_na = ElectionConstituency.objects.create(election=election, constituency=na, assembly_type=AssemblyType.NATIONAL)
    ec_pa = ElectionConstituency.objects.create(election=election, constituency=pa, assembly_type=AssemblyType.PROVINCIAL)
    bmap = ElectionBlockMapping.objects.create(
        election=election,
        block_code=blk,
        na_election_constituency=ec_na,
        pa_election_constituency=ec_pa,
    )
    party = PoliticalParty.objects.create(code="MATP", name="Matrix Party")
    sym = ElectoralSymbol.objects.create(
        code="SYM-MAT",
        name="Matrix Sym",
        tts_label="Matrix Sym",
        accessible_description="Symbol desc",
    )
    cand = Candidate.objects.create(full_name="Matrix Cand", party=party)
    nom = ElectionCandidate.objects.create(
        election=election,
        election_constituency=ec_na,
        candidate=cand,
        party=party,
        symbol=sym,
        ballot_position=1,
    )
    ps = PollingStation.objects.create(code="PS-MAT", name="PS Mat", province="Punjab", city="Lahore")
    eps = ElectionPollingStation.objects.create(election=election, polling_station=ps)
    psc = PollingStationConstituency.objects.create(election_polling_station=eps, election_constituency=ec_na)
    sr = PollingStationSerialRange.objects.create(
        election=election,
        polling_station_constituency=psc,
        block_code=blk,
        serial_start=1,
        serial_end=100,
    )

    creator_client = APIClient()
    creator_client.force_authenticate(user=creator)
    mgr_client = APIClient()
    mgr_client.force_authenticate(user=manager)
    viewer_client = APIClient()
    viewer_client.force_authenticate(user=viewer)

    # VIEWER is denied on governance endpoints AND on writes to all electoral endpoints
    for gov_url in ("/api/v1/accounts/admins/", "/api/v1/accounts/dashboard/summary/", "/api/v1/audit/events/"):
        assert viewer_client.get(gov_url).status_code == 403
        assert mgr_client.get(gov_url).status_code == 403

    electoral_write_urls = [
        "/api/v1/elections/",
        "/api/v1/constituencies/",
        "/api/v1/constituencies/blocks/",
        "/api/v1/constituencies/election-constituencies/",
        "/api/v1/constituencies/block-mappings/",
        "/api/v1/candidates/",
        "/api/v1/candidates/parties/",
        "/api/v1/candidates/symbols/",
        "/api/v1/candidates/nominations/",
        "/api/v1/polling/",
        "/api/v1/polling/election-stations/",
        "/api/v1/polling/station-constituencies/",
        "/api/v1/polling/serial-ranges/",
    ]
    for url in electoral_write_urls:
        assert viewer_client.get(url).status_code == 200
        assert viewer_client.post(url, {}, format="json").status_code == 403

    # VIEWER can inspect imports & turnout, but cannot upload CSVs or compute results
    assert viewer_client.get("/api/v1/imports/").status_code == 200
    assert viewer_client.get("/api/v1/imports/summary/").status_code == 200
    assert viewer_client.get("/api/v1/results/turnout/").status_code == 200
    assert viewer_client.post("/api/v1/imports/upload/", {}, format="json").status_code == 403
    assert viewer_client.post(f"/api/v1/results/elections/{election.id}/compute/", {}, format="json").status_code == 403

    # DELETE MUST return 405 DELETE_FORBIDDEN across EVERY protected resource even for CREATOR_SUPERUSER
    non_deletable_urls = [
        f"/api/v1/accounts/admins/{viewer.id}/",
        f"/api/v1/elections/{election.id}/",
        f"/api/v1/constituencies/{na.id}/",
        f"/api/v1/constituencies/blocks/{blk.id}/",
        f"/api/v1/constituencies/election-constituencies/{ec_na.id}/",
        f"/api/v1/constituencies/block-mappings/{bmap.id}/",
        f"/api/v1/candidates/{cand.id}/",
        f"/api/v1/candidates/parties/{party.id}/",
        f"/api/v1/candidates/symbols/{sym.id}/",
        f"/api/v1/candidates/nominations/{nom.id}/",
        f"/api/v1/polling/{ps.id}/",
        f"/api/v1/polling/election-stations/{eps.id}/",
        f"/api/v1/polling/station-constituencies/{psc.id}/",
        f"/api/v1/polling/serial-ranges/{sr.id}/",
    ]
    for url in non_deletable_urls:
        del_resp = creator_client.delete(url)
        assert del_resp.status_code == 405, f"DELETE {url} returned {del_resp.status_code}!"
        assert del_resp.json()["error"]["code"] == "DELETE_FORBIDDEN"

    # Immutable resources MUST return 405 IMMUTABLE_RECORD on PUT/PATCH/DELETE
    for immutable_url in (f"/api/v1/audit/events/{audit_ev.id}/", f"/api/v1/elections/events/{ev.id}/"):
        for method in ("put", "patch", "delete"):
            resp = getattr(creator_client, method)(immutable_url, {"reason": "tamper"}, format="json")
            assert resp.status_code == 405
            assert resp.json()["error"]["code"] == "IMMUTABLE_RECORD"

    # Sensitive secret/hash fields MUST NEVER leak in API responses
    admin_body = str(creator_client.get(f"/api/v1/accounts/admins/{viewer.id}/").json())
    for forbidden_key in ("pin_hash", "password", "otp_hash", "token_hash"):
        assert forbidden_key not in admin_body
