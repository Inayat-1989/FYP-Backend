import io
import re
from datetime import timedelta

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AdministrativeUser, AdminOTPChallenge
from audit.models import AuditEvent
from constituencies.models import BlockCode, Constituency, ElectionBlockMapping, ElectionConstituency
from core.enums import AdminRole, AssemblyType, ElectionStatus
from elections.models import Election


def _make_admin(username: str, role: str, pin: str = "654321") -> AdministrativeUser:
    user = AdministrativeUser.objects.create_user(
        username=username,
        email=f"{username}@evoting.local",
        password="RegressionStrongPassword123!",
        role=role,
    )
    user.set_pin(pin)
    user.save(update_fields=["pin_hash", "pin_updated_at"])
    return user


@pytest.mark.regression
@pytest.mark.django_db
@override_settings(ADMIN_OTP_MAX_ATTEMPTS=2, ADMIN_PIN_MAX_ATTEMPTS=2)
def test_regression_atomic_errors_persist_security_counters_and_audit_logs():
    """Regression guard: raising DomainError MUST NOT roll back failed OTP/PIN attempts or bypass AuditEvents."""
    admin = _make_admin("reg_atomic", AdminRole.SUPER_ADMIN, pin="112233")
    client = APIClient()

    step1 = client.post(
        "/api/v1/accounts/auth/login/password/",
        {"identifier": "reg_atomic", "password": "RegressionStrongPassword123!"},
        format="json",
    )
    assert step1.status_code == 200
    token = step1.json()["challenge_token"]
    real_otp = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)

    # Attempt Step 3 before Step 2 -> 403 AND audit log MUST persist
    bypass = client.post(
        "/api/v1/accounts/auth/login/pin/",
        {"challenge_token": token, "pin": "112233"},
        format="json",
    )
    assert bypass.status_code == 403
    assert AuditEvent.objects.filter(action="ADMIN_LOGIN_STAGE_BYPASS_ATTEMPT", actor=admin).exists()

    # Submit wrong OTP twice -> otp_attempts MUST increment & persist across both calls, locking on attempt 2
    wrong_otp = "000000" if real_otp != "000000" else "999999"
    assert (
        client.post(
            "/api/v1/accounts/auth/login/otp/",
            {"challenge_token": token, "otp_code": wrong_otp},
            format="json",
        ).status_code
        == 401
    )
    challenge = AdminOTPChallenge.objects.get(user=admin)
    assert challenge.otp_attempts == 1

    r2 = client.post(
        "/api/v1/accounts/auth/login/otp/",
        {"challenge_token": token, "otp_code": wrong_otp},
        format="json",
    )
    assert r2.status_code == 429
    admin.refresh_from_db()
    assert admin.is_locked_out is True


@pytest.mark.regression
@pytest.mark.django_db
def test_regression_openapi_schema_generates_with_zero_warnings():
    """Regression guard: drf-spectacular OpenAPI schema MUST remain warning-free."""
    out = io.StringIO()
    call_command("spectacular", "--fail-on-warn", stdout=out)
    schema_text = out.getvalue()
    assert "/api/v1/accounts/auth/login/password/" in schema_text
    assert "/api/v1/elections/{id}/reconciliation/" in schema_text
    assert "/api/v1/polling/serial-ranges/" in schema_text


@pytest.mark.regression
@pytest.mark.django_db
def test_regression_pagination_strictly_caps_page_size_at_100():
    """Regression guard: requesting ?page_size=9999 MUST be clamped to max_page_size=100."""
    creator = _make_admin("reg_pager", AdminRole.CREATOR_SUPERUSER)
    client = APIClient()
    client.force_authenticate(user=creator)

    resp = client.get("/api/v1/accounts/admins/?page_size=9999")
    assert resp.status_code == 200
    assert resp.json()["page_size"] == 100


@pytest.mark.regression
@pytest.mark.django_db
def test_regression_simple_router_blocks_unguarded_audit_root_for_viewer():
    """Regression guard: VIEWER hitting /api/v1/audit/ directly MUST NOT get a 200 DefaultRouter APIRootView."""
    viewer = _make_admin("reg_viewer", AdminRole.VIEWER)
    client = APIClient()
    client.force_authenticate(user=viewer)

    assert client.get("/api/v1/audit/").status_code == 404
    assert client.get("/api/v1/audit/events/").status_code == 403


@pytest.mark.regression
@pytest.mark.django_db
def test_regression_frozen_election_and_bulk_orm_deletes_stay_blocked():
    """Regression guard: frozen election blocks child mutations and ORM bulk delete raises PermissionDenied."""
    manager = _make_admin("reg_mgr", AdminRole.ELECTION_MANAGER)
    now = timezone.now()
    election = Election.objects.create(
        code="REG-FROZEN",
        title="Frozen Election",
        status=ElectionStatus.SCHEDULED,
        scheduled_start_at=now + timedelta(hours=1),
        scheduled_end_at=now + timedelta(hours=5),
        created_by=manager,
        updated_by=manager,
    )
    na = Constituency.objects.create(code="NA-REG", name="NA Reg", assembly_type=AssemblyType.NATIONAL, province="Punjab")
    pa = Constituency.objects.create(
        code="PP-REG",
        name="PA Reg",
        assembly_type=AssemblyType.PROVINCIAL,
        parent_na_constituency=na,
        province="Punjab",
    )
    blk = BlockCode.objects.create(code="BLK-REG", province="Punjab", city="Lahore")
    ec_na = ElectionConstituency.objects.create(election=election, constituency=na, assembly_type=AssemblyType.NATIONAL)
    ec_pa = ElectionConstituency.objects.create(election=election, constituency=pa, assembly_type=AssemblyType.PROVINCIAL)
    bmap = ElectionBlockMapping.objects.create(
        election=election,
        block_code=blk,
        na_election_constituency=ec_na,
        pa_election_constituency=ec_pa,
    )

    client = APIClient()
    client.force_authenticate(user=manager)
    assert (
        client.patch(
            f"/api/v1/constituencies/block-mappings/{bmap.id}/",
            {"na_voter_count": 50},
            format="json",
        ).status_code
        == 400
    )

    # Bulk ORM deletes across protected tables MUST raise PermissionDenied
    for model_cls in (Election, Constituency, BlockCode, ElectionConstituency, ElectionBlockMapping, AuditEvent):
        with pytest.raises(PermissionDenied):
            model_cls.objects.all().delete()


@pytest.mark.regression
@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_regression_debug_true_never_returns_django_html_error_pages():
    """Regression guard: /health, /api/health & unknown paths MUST return JSON 404 even when DEBUG=True."""
    client = APIClient()

    for unknown_path in ("/health", "/health/", "/api/health", "/api/health/", "/unknown-direct-link"):
        resp = client.get(unknown_path, HTTP_ACCEPT="text/html,application/xhtml+xml,*/*")
        assert resp.status_code == 404, f"{unknown_path} returned {resp.status_code}"
        assert resp["Content-Type"].startswith("application/json"), f"{unknown_path} leaked HTML!"
        assert b"<!DOCTYPE html>" not in resp.content
        payload = resp.json()
        assert payload["error"]["code"] == "NOT_FOUND"
        assert payload["error"]["request_id"]

    # Missing trailing slash on valid routes MUST redirect cleanly to the canonical trailing-slash route
    redir_health = client.get("/api/v1/health", follow=False)
    assert redir_health.status_code == 301
    assert redir_health["Location"] == "/api/v1/health/"

    followed = client.get("/api/v1/health", follow=True)
    assert followed.status_code == 200
    assert followed.json()["status"] == "ok"

    redir_docs = client.get("/api/docs", follow=False)
    assert redir_docs.status_code == 301
    assert redir_docs["Location"] == "/api/docs/"
