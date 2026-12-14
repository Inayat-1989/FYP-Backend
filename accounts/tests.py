import re
from datetime import timedelta

import pytest
from django.contrib.admin.sites import AdminSite
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.test import RequestFactory, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.admin import AdministrativeUserAdmin, AdminOTPChallengeAdmin, AdminSessionAdmin
from accounts.models import AdministrativeUser, AdminOTPChallenge, AdminSession
from accounts.permissions import (
    BlockDeletePermission,
    IsElectionManagerOrAbove,
    ReadOnlyForViewerPermission,
    StrictlyImmutableResourcePermission,
)
from audit.models import AuditEvent
from core.enums import AdminAuthStage, AdminRole
from core.exceptions import ImmutabilityViolationError


def _create_admin(
    *,
    username: str,
    email: str,
    role: str,
    password: str = "StrongAdminPass123!",
    pin: str | None = "246810",
    otp_email: str = "",
    is_active: bool = True,
) -> AdministrativeUser:
    user = AdministrativeUser.objects.create_user(
        username=username,
        email=email,
        otp_email=otp_email,
        password=password,
        role=role,
        is_active=is_active,
        is_staff=role in {AdminRole.CREATOR_SUPERUSER, AdminRole.SUPER_ADMIN},
        is_superuser=role == AdminRole.CREATOR_SUPERUSER,
    )
    if pin is not None:
        user.set_pin(pin)
        user.save(update_fields=["pin_hash", "pin_updated_at"])
    return user


def _extract_latest_otp() -> str:
    assert mail.outbox, "Expected an OTP email to be dispatched."
    body = mail.outbox[-1].body
    match = re.search(r"\b(\d{6})\b", body)
    assert match is not None, f"Could not find 6-digit OTP in email body: {body}"
    return match.group(1)


def _perform_3_layer_login(
    client: APIClient,
    *,
    identifier: str,
    password: str = "StrongAdminPass123!",
    pin: str = "246810",
) -> dict:
    mail.outbox.clear()
    step1 = client.post(
        "/api/v1/accounts/auth/login/password/",
        {"identifier": identifier, "password": password},
        format="json",
    )
    assert step1.status_code == 200, step1.json()
    challenge_token = step1.json()["challenge_token"]
    otp_code = _extract_latest_otp()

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


@pytest.mark.django_db
def test_administrative_user_roles_and_effective_otp_email():
    user = _create_admin(
        username="creator",
        email="creator@example.com",
        role=AdminRole.CREATOR_SUPERUSER,
    )
    assert user.effective_otp_email == "creator@example.com"

    user.otp_email = "otp@example.com"
    user.save()
    assert user.effective_otp_email == "otp@example.com"
    assert user.role == AdminRole.CREATOR_SUPERUSER
    assert user.check_pin("246810") is True
    assert user.check_pin("000000") is False


@pytest.mark.django_db
def test_full_3_layer_admin_login_bearer_cookie_and_logout():
    admin = _create_admin(
        username="super_ops",
        email="super@example.com",
        otp_email="otp-inbox@example.com",
        role=AdminRole.SUPER_ADMIN,
        pin="739150",
    )
    client = APIClient()

    # Step 1: Password -> Email OTP dispatched to otp_email (Mailpit/locmem)
    step1 = client.post(
        "/api/v1/accounts/auth/login/password/",
        {"identifier": "super@example.com", "password": "StrongAdminPass123!"},
        format="json",
    )
    assert step1.status_code == 200
    step1_data = step1.json()
    assert step1_data["next_step"] == "OTP"
    assert step1_data["stage"] == AdminAuthStage.PASSWORD_VERIFIED
    assert step1_data["masked_otp_email"] == "o*******x@example.com"
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["otp-inbox@example.com"]
    assert "evoting_admin_session" not in step1.cookies

    otp_code = _extract_latest_otp()
    challenge_token = step1_data["challenge_token"]

    # Challenge token must NOT authenticate protected endpoints
    unauth_me = client.get(
        "/api/v1/accounts/auth/me/",
        HTTP_AUTHORIZATION=f"Bearer {challenge_token}",
    )
    assert unauth_me.status_code == 401

    # Step 2: Email OTP -> advances to OTP_VERIFIED, still no session
    step2 = client.post(
        "/api/v1/accounts/auth/login/otp/",
        {"challenge_token": challenge_token, "otp_code": otp_code},
        format="json",
    )
    assert step2.status_code == 200
    assert step2.json()["next_step"] == "PIN"
    assert step2.json()["stage"] == AdminAuthStage.OTP_VERIFIED
    assert "evoting_admin_session" not in step2.cookies
    assert AdminSession.objects.count() == 0

    # Step 3: PIN -> issues AdminSession + Bearer token + HttpOnly cookie
    step3 = client.post(
        "/api/v1/accounts/auth/login/pin/",
        {"challenge_token": challenge_token, "pin": "739150"},
        format="json",
    )
    assert step3.status_code == 200
    login_data = step3.json()
    access_token = login_data["access_token"]
    assert login_data["token_type"] == "Bearer"
    assert login_data["user"]["id"] == str(admin.id)
    assert "pin_hash" not in login_data["user"]
    assert "password" not in login_data["user"]
    assert step3.cookies["evoting_admin_session"].value == access_token
    assert step3.cookies["evoting_admin_session"]["httponly"] is True

    # Verify AuditEvents never leak raw OTP or PIN
    all_audit_meta = str(list(AuditEvent.objects.values_list("metadata", "reason")))
    assert otp_code not in all_audit_meta
    assert "739150" not in all_audit_meta
    assert "StrongAdminPass123!" not in all_audit_meta

    # Cookie auth works automatically on same client
    me_cookie = client.get("/api/v1/accounts/auth/me/")
    assert me_cookie.status_code == 200
    assert me_cookie.json()["user"]["username"] == "super_ops"

    # Bearer auth works on fresh client
    bearer_client = APIClient()
    bearer_client.credentials(HTTP_AUTHORIZATION=f"Bearer {access_token}")
    me_bearer = bearer_client.get("/api/v1/accounts/auth/me/")
    assert me_bearer.status_code == 200
    assert me_bearer.json()["session"]["id"] == login_data["session_id"]

    # Logout revokes session for both Bearer and Cookie clients
    logout_resp = bearer_client.post("/api/v1/accounts/auth/logout/")
    assert logout_resp.status_code == 200
    assert bearer_client.get("/api/v1/accounts/auth/me/").status_code == 401
    assert client.get("/api/v1/accounts/auth/me/").status_code == 401


@pytest.mark.django_db
def test_layer_bypass_and_replay_attempts_are_blocked():
    _create_admin(username="sec_admin", email="sec@example.com", role=AdminRole.ELECTION_MANAGER, pin="445566")
    client = APIClient()

    # Step 1
    step1 = client.post(
        "/api/v1/accounts/auth/login/password/",
        {"username": "sec_admin", "password": "StrongAdminPass123!"},
        format="json",
    )
    assert step1.status_code == 200
    challenge_token = step1.json()["challenge_token"]
    otp_code = _extract_latest_otp()

    # Attempt to skip Step 2 (OTP) and jump directly to Step 3 (PIN)
    bypass = client.post(
        "/api/v1/accounts/auth/login/pin/",
        {"challenge_token": challenge_token, "pin": "445566"},
        format="json",
    )
    assert bypass.status_code == 403
    assert bypass.json()["error"]["code"] == "OTP_VERIFICATION_REQUIRED"
    assert AdminSession.objects.count() == 0
    assert AuditEvent.objects.filter(action="ADMIN_LOGIN_STAGE_BYPASS_ATTEMPT").exists()

    # Complete Step 2 properly
    step2 = client.post(
        "/api/v1/accounts/auth/login/otp/",
        {"challenge_token": challenge_token, "otp_code": otp_code},
        format="json",
    )
    assert step2.status_code == 200

    # Replaying Step 2 must fail
    step2_replay = client.post(
        "/api/v1/accounts/auth/login/otp/",
        {"challenge_token": challenge_token, "otp_code": otp_code},
        format="json",
    )
    assert step2_replay.status_code == 401
    assert step2_replay.json()["error"]["code"] == "INVALID_AUTH_STAGE"

    # Complete Step 3 properly
    step3 = client.post(
        "/api/v1/accounts/auth/login/pin/",
        {"challenge_token": challenge_token, "pin": "445566"},
        format="json",
    )
    assert step3.status_code == 200

    # Replaying Step 3 must fail and not create a second session
    step3_replay = client.post(
        "/api/v1/accounts/auth/login/pin/",
        {"challenge_token": challenge_token, "pin": "445566"},
        format="json",
    )
    assert step3_replay.status_code == 401
    assert step3_replay.json()["error"]["code"] == "INVALID_AUTH_STAGE"
    assert AdminSession.objects.count() == 1


@pytest.mark.django_db
def test_otp_expiry_pin_not_configured_and_resend_cooldown():
    # Admin without PIN configured cannot proceed past Step 1
    _create_admin(username="no_pin", email="nopin@example.com", role=AdminRole.VIEWER, pin=None)
    client = APIClient()
    no_pin_resp = client.post(
        "/api/v1/accounts/auth/login/password/",
        {"identifier": "no_pin", "password": "StrongAdminPass123!"},
        format="json",
    )
    assert no_pin_resp.status_code == 403
    assert no_pin_resp.json()["error"]["code"] == "PIN_NOT_CONFIGURED"

    # OTP resend cooldown & invalidation of old OTP
    admin = _create_admin(username="resend_admin", email="resend@example.com", role=AdminRole.VIEWER, pin="112233")
    step1 = client.post(
        "/api/v1/accounts/auth/login/password/",
        {"identifier": "resend_admin", "password": "StrongAdminPass123!"},
        format="json",
    )
    token = step1.json()["challenge_token"]
    old_otp = _extract_latest_otp()

    # Immediate resend hits cooldown
    too_soon = client.post("/api/v1/accounts/auth/login/otp/resend/", {"challenge_token": token}, format="json")
    assert too_soon.status_code == 429
    assert too_soon.json()["error"]["code"] == "OTP_RESEND_COOLDOWN"

    # Move last_otp_sent_at back past cooldown and resend
    challenge = AdminOTPChallenge.objects.get(user=admin)
    AdminOTPChallenge.objects.filter(id=challenge.id).update(
        last_otp_sent_at=timezone.now() - timedelta(seconds=60),
    )
    resent = client.post("/api/v1/accounts/auth/login/otp/resend/", {"challenge_token": token}, format="json")
    assert resent.status_code == 200
    new_otp = _extract_latest_otp()

    # Expire challenge and verify Step 2 rejects it
    AdminOTPChallenge.objects.filter(id=challenge.id).update(expires_at=timezone.now() - timedelta(seconds=5))
    expired_resp = client.post(
        "/api/v1/accounts/auth/login/otp/",
        {"challenge_token": token, "otp_code": new_otp},
        format="json",
    )
    assert expired_resp.status_code == 401
    assert expired_resp.json()["error"]["code"] == "OTP_EXPIRED"
    assert old_otp != ""  # ensured extracted


@pytest.mark.django_db
@override_settings(
    ADMIN_LOGIN_MAX_FAILED_ATTEMPTS=3,
    ADMIN_OTP_MAX_ATTEMPTS=2,
    ADMIN_PIN_MAX_ATTEMPTS=2,
)
def test_brute_force_lockouts_across_all_three_layers():
    # 1. Password brute-force lockout
    pw_admin = _create_admin(username="pw_target", email="pw@example.com", role=AdminRole.VIEWER)
    client = APIClient()
    for attempt in range(2):
        resp = client.post(
            "/api/v1/accounts/auth/login/password/",
            {"identifier": "pw_target", "password": f"WrongPass{attempt}!"},
            format="json",
        )
        assert resp.status_code == 401

    lock_resp = client.post(
        "/api/v1/accounts/auth/login/password/",
        {"identifier": "pw_target", "password": "WrongPassFinal!"},
        format="json",
    )
    assert lock_resp.status_code == 429
    assert lock_resp.json()["error"]["code"] == "ACCOUNT_LOCKED"
    pw_admin.refresh_from_db()
    assert pw_admin.is_locked_out is True

    # Even correct password is rejected while locked
    blocked_correct = client.post(
        "/api/v1/accounts/auth/login/password/",
        {"identifier": "pw_target", "password": "StrongAdminPass123!"},
        format="json",
    )
    assert blocked_correct.status_code == 429

    # 2. OTP brute-force lockout
    otp_admin = _create_admin(username="otp_target", email="otp@example.com", role=AdminRole.VIEWER)
    step1 = client.post(
        "/api/v1/accounts/auth/login/password/",
        {"identifier": "otp_target", "password": "StrongAdminPass123!"},
        format="json",
    )
    otp_token = step1.json()["challenge_token"]
    real_otp = _extract_latest_otp()
    wrong_otp = "000000" if real_otp != "000000" else "999999"

    r1 = client.post("/api/v1/accounts/auth/login/otp/", {"challenge_token": otp_token, "otp_code": wrong_otp}, format="json")
    assert r1.status_code == 401
    r2 = client.post("/api/v1/accounts/auth/login/otp/", {"challenge_token": otp_token, "otp_code": wrong_otp}, format="json")
    assert r2.status_code == 429
    assert r2.json()["error"]["code"] == "OTP_MAX_ATTEMPTS_EXCEEDED"
    otp_admin.refresh_from_db()
    assert otp_admin.is_locked_out is True

    # 3. PIN brute-force lockout
    pin_admin = _create_admin(username="pin_target", email="pin@example.com", role=AdminRole.VIEWER, pin="887766")
    step1_p = client.post(
        "/api/v1/accounts/auth/login/password/",
        {"identifier": "pin_target", "password": "StrongAdminPass123!"},
        format="json",
    )
    pin_token = step1_p.json()["challenge_token"]
    step2_p = client.post(
        "/api/v1/accounts/auth/login/otp/",
        {"challenge_token": pin_token, "otp_code": _extract_latest_otp()},
        format="json",
    )
    assert step2_p.status_code == 200

    p1 = client.post("/api/v1/accounts/auth/login/pin/", {"challenge_token": pin_token, "pin": "111111"}, format="json")
    assert p1.status_code == 401
    p2 = client.post("/api/v1/accounts/auth/login/pin/", {"challenge_token": pin_token, "pin": "222222"}, format="json")
    assert p2.status_code == 429
    assert p2.json()["error"]["code"] == "PIN_MAX_ATTEMPTS_EXCEEDED"
    pin_admin.refresh_from_db()
    assert pin_admin.is_locked_out is True


@pytest.mark.django_db
def test_session_idle_expiry_and_revocation_controls():
    admin = _create_admin(username="sess_admin", email="sess@example.com", role=AdminRole.ELECTION_MANAGER)
    c1 = APIClient()
    c2 = APIClient()

    login1 = _perform_3_layer_login(c1, identifier="sess_admin")
    login2 = _perform_3_layer_login(c2, identifier="sess_admin")

    c1.credentials(HTTP_AUTHORIZATION=f"Bearer {login1['access_token']}")
    c2.credentials(HTTP_AUTHORIZATION=f"Bearer {login2['access_token']}")

    # List own sessions shows both
    sessions_resp = c1.get("/api/v1/accounts/auth/sessions/")
    assert sessions_resp.status_code == 200
    assert sessions_resp.json()["count"] == 2

    # Revoke all other sessions from c1 -> c2 becomes invalid, c1 stays valid
    revoke_others = c1.post("/api/v1/accounts/auth/sessions/revoke-all/", {"include_current": False}, format="json")
    assert revoke_others.status_code == 200
    assert revoke_others.json()["revoked_sessions"] == 1
    assert c2.get("/api/v1/accounts/auth/me/").status_code == 401
    assert c1.get("/api/v1/accounts/auth/me/").status_code == 200

    # Simulate idle timeout on c1 session -> 401 and session auto-revoked
    s1 = AdminSession.objects.get(id=login1["session_id"])
    AdminSession.objects.filter(id=s1.id).update(last_activity_at=timezone.now() - timedelta(minutes=45))
    assert c1.get("/api/v1/accounts/auth/me/").status_code == 401
    s1.refresh_from_db()
    assert s1.is_revoked is True
    assert admin.admin_sessions.filter(revoked_at__isnull=True).count() == 0


@pytest.mark.django_db
def test_4_tier_rbac_matrix_and_admin_management_endpoints():
    creator = _create_admin(username="creator1", email="creator1@example.com", role=AdminRole.CREATOR_SUPERUSER)
    super_admin = _create_admin(username="super1", email="super1@example.com", role=AdminRole.SUPER_ADMIN)
    sibling_super = _create_admin(username="super2", email="super2@example.com", role=AdminRole.SUPER_ADMIN)
    manager = _create_admin(username="manager1", email="manager1@example.com", role=AdminRole.ELECTION_MANAGER)
    viewer = _create_admin(username="viewer1", email="viewer1@example.com", role=AdminRole.VIEWER)

    creator_client = APIClient()
    creator_login = _perform_3_layer_login(creator_client, identifier="creator1")
    creator_client.credentials(HTTP_AUTHORIZATION=f"Bearer {creator_login['access_token']}")

    super_client = APIClient()
    super_login = _perform_3_layer_login(super_client, identifier="super1")
    super_client.credentials(HTTP_AUTHORIZATION=f"Bearer {super_login['access_token']}")

    manager_client = APIClient()
    manager_login = _perform_3_layer_login(manager_client, identifier="manager1")
    manager_client.credentials(HTTP_AUTHORIZATION=f"Bearer {manager_login['access_token']}")

    viewer_client = APIClient()
    viewer_login = _perform_3_layer_login(viewer_client, identifier="viewer1")
    viewer_client.credentials(HTTP_AUTHORIZATION=f"Bearer {viewer_login['access_token']}")

    # ELECTION_MANAGER & VIEWER cannot list/create admins or read audit trail
    for low_client in (manager_client, viewer_client):
        assert low_client.get("/api/v1/accounts/admins/").status_code == 403
        assert low_client.get("/api/v1/audit/events/").status_code == 403

    # SUPER_ADMIN can create ELECTION_MANAGER and VIEWER
    create_mgr = super_client.post(
        "/api/v1/accounts/admins/",
        {
            "username": "manager2",
            "email": "manager2@example.com",
            "otp_email": "manager2-otp@example.com",
            "role": AdminRole.ELECTION_MANAGER,
            "password": "AnotherStrongPassword123!",
            "pin": "554433",
        },
        format="json",
    )
    assert create_mgr.status_code == 201, create_mgr.json()
    assert create_mgr.json()["created_by"] == str(super_admin.id)
    assert create_mgr.json()["effective_otp_email"] == "manager2-otp@example.com"

    # SUPER_ADMIN CANNOT create SUPER_ADMIN or CREATOR_SUPERUSER
    for forbidden_role in (AdminRole.SUPER_ADMIN, AdminRole.CREATOR_SUPERUSER):
        escalate = super_client.post(
            "/api/v1/accounts/admins/",
            {
                "username": f"bad_{forbidden_role.lower()}",
                "email": f"bad_{forbidden_role.lower()}@example.com",
                "role": forbidden_role,
                "password": "AnotherStrongPassword123!",
                "pin": "123456",
            },
            format="json",
        )
        assert escalate.status_code == 403
        assert escalate.json()["error"]["code"] == "ROLE_PRIVILEGE_ESCALATION_DENIED"

    # SUPER_ADMIN can update manager's OTP email and reset manager's PIN (auto-revoking manager's active session)
    patch_mgr = super_client.patch(
        f"/api/v1/accounts/admins/{manager.id}/",
        {"otp_email": "new-mgr-otp@example.com"},
        format="json",
    )
    assert patch_mgr.status_code == 200
    assert patch_mgr.json()["otp_email"] == "new-mgr-otp@example.com"
    assert patch_mgr.json()["updated_by"] == str(super_admin.id)

    reset_pin_resp = super_client.post(
        f"/api/v1/accounts/admins/{manager.id}/reset-pin/",
        {"new_pin": "909090", "revoke_sessions": True},
        format="json",
    )
    assert reset_pin_resp.status_code == 200
    assert reset_pin_resp.json()["revoked_sessions"] == 1
    assert manager_client.get("/api/v1/accounts/auth/me/").status_code == 401

    # SUPER_ADMIN CANNOT promote manager to SUPER_ADMIN or modify CREATOR/sibling SUPER_ADMIN
    promote_fail = super_client.patch(
        f"/api/v1/accounts/admins/{manager.id}/",
        {"role": AdminRole.SUPER_ADMIN},
        format="json",
    )
    assert promote_fail.status_code == 403
    assert promote_fail.json()["error"]["code"] == "ROLE_PRIVILEGE_ESCALATION_DENIED"

    assert super_client.patch(f"/api/v1/accounts/admins/{creator.id}/", {"otp_email": "hack@example.com"}, format="json").status_code == 403
    assert super_client.patch(f"/api/v1/accounts/admins/{sibling_super.id}/", {"is_active": False}, format="json").status_code == 403
    assert super_client.post(f"/api/v1/accounts/admins/{creator.id}/reset-pin/", {"new_pin": "111111"}, format="json").status_code == 403

    # CREATOR_SUPERUSER CAN create and modify SUPER_ADMIN
    create_super = creator_client.post(
        "/api/v1/accounts/admins/",
        {
            "username": "super3",
            "email": "super3@example.com",
            "role": AdminRole.SUPER_ADMIN,
            "password": "AnotherStrongPassword123!",
            "pin": "654321",
        },
        format="json",
    )
    assert create_super.status_code == 201
    assert creator_client.patch(
        f"/api/v1/accounts/admins/{sibling_super.id}/",
        {"otp_email": "sibling-otp@example.com"},
        format="json",
    ).status_code == 200

    # Last CREATOR_SUPERUSER cannot deactivate or demote themselves
    self_demote = creator_client.patch(
        f"/api/v1/accounts/admins/{creator.id}/",
        {"role": AdminRole.SUPER_ADMIN},
        format="json",
    )
    assert self_demote.status_code == 400
    assert self_demote.json()["error"]["code"] == "LAST_CREATOR_PROTECTED"

    # Self-service PIN change works for VIEWER & SUPER_ADMIN inside dashboard
    change_pin = viewer_client.post(
        "/api/v1/accounts/auth/change-pin/",
        {"current_pin": "246810", "new_pin": "314159"},
        format="json",
    )
    assert change_pin.status_code == 200
    viewer.refresh_from_db()
    assert viewer.check_pin("314159") is True
    assert viewer.check_pin("246810") is False


@pytest.mark.django_db
def test_immutability_guardrails_api_orm_and_django_admin():
    creator = _create_admin(username="guard_creator", email="guard@example.com", role=AdminRole.CREATOR_SUPERUSER)
    viewer = _create_admin(username="guard_viewer", email="guardv@example.com", role=AdminRole.VIEWER)

    creator_client = APIClient()
    login_data = _perform_3_layer_login(creator_client, identifier="guard_creator")
    creator_client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_data['access_token']}")

    # API DELETE on admin accounts is blocked with 405 DELETE_FORBIDDEN
    delete_admin = creator_client.delete(f"/api/v1/accounts/admins/{viewer.id}/")
    assert delete_admin.status_code == 405
    assert delete_admin.json()["error"]["code"] == "DELETE_FORBIDDEN"

    # API GET on audit events succeeds for CREATOR_SUPERUSER, but PUT/PATCH/DELETE return 405 IMMUTABLE_RECORD
    audit_list = creator_client.get("/api/v1/audit/events/")
    assert audit_list.status_code == 200
    event_id = audit_list.json()["results"][0]["id"]
    for method in ("put", "patch", "delete"):
        resp = getattr(creator_client, method)(f"/api/v1/audit/events/{event_id}/", {"reason": "tamper"}, format="json")
        assert resp.status_code == 405
        assert resp.json()["error"]["code"] == "IMMUTABLE_RECORD"

    # ORM-level single & bulk delete/update blocks
    with pytest.raises(PermissionDenied):
        viewer.delete()
    with pytest.raises(PermissionDenied):
        AdministrativeUser.objects.filter(id=viewer.id).delete()
    with pytest.raises(PermissionDenied):
        AdminOTPChallenge.objects.all().delete()
    with pytest.raises(PermissionDenied):
        AdminSession.objects.all().delete()
    with pytest.raises(PermissionDenied):
        AuditEvent.objects.all().delete()
    with pytest.raises(PermissionDenied):
        AuditEvent.objects.update(reason="tampered")

    # Reusable DRF permission classes verify 4-tier RBAC & immutability
    factory = RequestFactory()
    get_req = factory.get("/dummy/")
    get_req.user = viewer
    post_req = factory.post("/dummy/")
    post_req.user = viewer
    delete_req = factory.delete("/dummy/")
    delete_req.user = creator
    patch_req = factory.patch("/dummy/")
    patch_req.user = creator

    assert ReadOnlyForViewerPermission().has_permission(get_req, None) is True
    assert ReadOnlyForViewerPermission().has_permission(post_req, None) is False
    assert IsElectionManagerOrAbove().has_permission(post_req, None) is False

    with pytest.raises(ImmutabilityViolationError):
        BlockDeletePermission().has_permission(delete_req, None)
    with pytest.raises(ImmutabilityViolationError):
        StrictlyImmutableResourcePermission().has_permission(patch_req, None)

    # Django Admin mixins disable delete permission and delete_selected action
    site = AdminSite()
    admin_req = factory.get("/admin/")
    admin_req.user = creator
    for model_cls, admin_cls in (
        (AdministrativeUser, AdministrativeUserAdmin),
        (AdminOTPChallenge, AdminOTPChallengeAdmin),
        (AdminSession, AdminSessionAdmin),
    ):
        model_admin = admin_cls(model_cls, site)
        assert model_admin.has_delete_permission(admin_req) is False
        assert "delete_selected" not in model_admin.get_actions(admin_req)


@pytest.mark.django_db
def test_bootstrap_admin_command_and_openapi_schema():
    call_command(
        "bootstrap_admin",
        username="demo_creator",
        email="demo@evoting.local",
        otp_email="otp@evoting.local",
        password="DemoSuperPassword123!",
        pin="123456",
        role=AdminRole.CREATOR_SUPERUSER,
    )
    user = AdministrativeUser.objects.get(username="demo_creator")
    assert user.role == AdminRole.CREATOR_SUPERUSER
    assert user.effective_otp_email == "otp@evoting.local"
    assert user.check_pin("123456") is True

    # OpenAPI schema generates cleanly with Sprint 2 routes
    client = APIClient()
    schema_resp = client.get("/api/schema/")
    assert schema_resp.status_code == 200
    body = schema_resp.content.decode("utf-8")
    assert "/api/v1/accounts/auth/login/password/" in body
    assert "/api/v1/accounts/auth/login/otp/" in body
    assert "/api/v1/accounts/auth/login/pin/" in body
    assert "/api/v1/accounts/admins/" in body
    assert "/api/v1/accounts/dashboard/summary/" in body
    assert "/api/v1/audit/events/" in body


@pytest.mark.django_db
def test_production_pagination_search_dashboard_analytics_and_smtp_fallback(monkeypatch):
    import smtplib

    creator = _create_admin(username="alpha_creator", email="alpha@example.com", role=AdminRole.CREATOR_SUPERUSER)
    _create_admin(username="beta_manager", email="beta@example.com", role=AdminRole.ELECTION_MANAGER)
    _create_admin(username="gamma_viewer", email="gamma@example.com", role=AdminRole.VIEWER)
    viewer = AdministrativeUser.objects.get(username="gamma_viewer")

    creator_client = APIClient()
    login_data = _perform_3_layer_login(creator_client, identifier="alpha_creator")
    creator_client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_data['access_token']}")

    # StandardResultsSetPagination metadata + custom page_size + SearchFilter
    page1 = creator_client.get("/api/v1/accounts/admins/?page_size=2&page=1")
    assert page1.status_code == 200
    p1 = page1.json()
    assert p1["count"] == 3
    assert p1["total_pages"] == 2
    assert p1["current_page"] == 1
    assert p1["page_size"] == 2
    assert len(p1["results"]) == 2
    assert "X-Request-ID" in page1

    search_resp = creator_client.get("/api/v1/accounts/admins/?search=beta_manager")
    assert search_resp.status_code == 200
    assert search_resp.json()["count"] == 1
    assert search_resp.json()["results"][0]["username"] == "beta_manager"

    # Server-aggregated dashboard summary endpoint (chart-ready)
    summary_resp = creator_client.get("/api/v1/accounts/dashboard/summary/")
    assert summary_resp.status_code == 200
    summary = summary_resp.json()
    assert summary["total_admins"] == 3
    assert summary["active_admins"] == 3
    assert summary["active_sessions_count"] == 1
    assert len(summary["admins_by_role"]) == len(AdminRole.choices)
    assert isinstance(summary["recent_audit_breakdown_24h"], list)

    # VIEWER cannot access governance analytics summary
    viewer_client = APIClient()
    viewer_login = _perform_3_layer_login(viewer_client, identifier=viewer.username)
    viewer_client.credentials(HTTP_AUTHORIZATION=f"Bearer {viewer_login['access_token']}")
    denied_summary = viewer_client.get("/api/v1/accounts/dashboard/summary/")
    assert denied_summary.status_code == 403
    assert denied_summary.json()["error"]["request_id"] is not None

    # SMTP outage triggers bounded retries, fails cleanly with 503, and marks challenge FAILED
    call_counter = {"calls": 0}

    def failing_send_mail(*args, **kwargs):
        call_counter["calls"] += 1
        raise smtplib.SMTPConnectError(421, b"Mailpit unreachable")

    monkeypatch.setattr("accounts.services.send_mail", failing_send_mail)
    with override_settings(ADMIN_OTP_EMAIL_MAX_RETRIES=2, ADMIN_OTP_EMAIL_RETRY_DELAY_SECONDS=0.0):
        outage_resp = APIClient().post(
            "/api/v1/accounts/auth/login/password/",
            {"identifier": creator.username, "password": "StrongAdminPass123!"},
            format="json",
        )
    assert outage_resp.status_code == 503
    assert outage_resp.json()["error"]["code"] == "EMAIL_DELIVERY_UNAVAILABLE"
    assert call_counter["calls"] == 2
    assert AuditEvent.objects.filter(action="ADMIN_OTP_DELIVERY_FAILED").exists()
    latest_challenge = AdminOTPChallenge.objects.filter(user=creator).first()
    assert latest_challenge is not None
    assert latest_challenge.stage == AdminAuthStage.FAILED
