import secrets
import smtplib
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from rest_framework import status

from accounts.authentication import hash_session_token
from accounts.models import AdministrativeUser, AdminOTPChallenge, AdminSession
from accounts.selectors import get_admin_user_by_identifier
from audit.services import record_audit_event
from core.enums import AdminAuthStage, AdminRole
from core.exceptions import (
    AccountLockedError,
    AuthenticationError,
    AuthStageViolationError,
    DomainError,
    RolePrivilegeError,
    ServiceUnavailableError,
    SessionExpiredError,
)
from core.resilience import execute_with_retry


def generate_numeric_otp(length: int = 6) -> str:
    """Generate a cryptographically secure numeric OTP code."""
    upper_bound = 10**length
    return f"{secrets.randbelow(upper_bound):0{length}d}"


MIN_UNMASKED_EMAIL_LOCAL_LENGTH = 2


def mask_email(email: str) -> str:
    """Return a privacy-preserving masked email address for Layer-1 responses."""
    if "@" not in email:
        return "***"
    local_part, domain = email.split("@", 1)
    if len(local_part) <= MIN_UNMASKED_EMAIL_LOCAL_LENGTH:
        masked_local = f"{local_part[0]}*" if local_part else "*"
    else:
        masked_local = f"{local_part[0]}{'*' * (len(local_part) - 2)}{local_part[-1]}"
    return f"{masked_local}@{domain}"


def send_admin_otp_email(
    *,
    recipient_email: str,
    username: str,
    otp_code: str,
    expiry_minutes: int,
) -> None:
    """Dispatch Layer-2 admin OTP via configured backend (Mailpit/SMTP) with bounded retry & fallback."""
    subject = "[E-Voting Admin] Your One-Time Login Verification Code"
    message = (
        f"Hello {username},\n\n"
        f"Your Layer-2 administrative verification code is: {otp_code}\n\n"
        f"This code expires in {expiry_minutes} minute(s).\n"
        "After verifying this OTP, you will be prompted for your Layer-3 administrative PIN.\n\n"
        "If you did not initiate this login attempt, notify a CREATOR_SUPERUSER immediately."
    )

    def _dispatch() -> None:
        send_mail(
            subject=subject,
            message=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient_email],
            fail_silently=False,
        )

    def _fallback(_exc: BaseException) -> None:
        raise ServiceUnavailableError(
            detail="Unable to deliver the Email OTP right now. Verify Mailpit/SMTP connectivity and try again.",
            code="EMAIL_DELIVERY_UNAVAILABLE",
            accessible_message="We could not send your verification code email right now. Please try again shortly.",
        )

    execute_with_retry(
        _dispatch,
        operation_name="send_admin_otp_email",
        retryable_exceptions=(smtplib.SMTPException, OSError, TimeoutError),
        max_attempts=getattr(settings, "ADMIN_OTP_EMAIL_MAX_RETRIES", 3),
        base_delay_seconds=getattr(settings, "ADMIN_OTP_EMAIL_RETRY_DELAY_SECONDS", 0.2),
        fallback=_fallback,
    )


def _record_failed_attempt_and_maybe_lock(
    *,
    user: AdministrativeUser,
    ip_address: str | None,
    user_agent: str,
    reason: str,
) -> bool:
    """Increment user failed login attempts and apply temporary lockout if threshold is reached."""
    max_attempts = getattr(settings, "ADMIN_LOGIN_MAX_FAILED_ATTEMPTS", 5)
    lockout_minutes = getattr(settings, "ADMIN_LOGIN_LOCKOUT_MINUTES", 15)

    user.failed_login_attempts += 1
    locked = False
    if user.failed_login_attempts >= max_attempts:
        user.locked_until = timezone.now() + timedelta(minutes=lockout_minutes)
        locked = True
    user.save(update_fields=["failed_login_attempts", "locked_until", "updated_at"])

    if locked:
        record_audit_event(
            action="ADMIN_ACCOUNT_LOCKED",
            resource_type="AdministrativeUser",
            resource_id=str(user.id),
            actor=user,
            reason=reason,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"locked_until": user.locked_until.isoformat(), "failed_attempts": user.failed_login_attempts},
        )
    return locked


def _lock_user_immediately(
    *,
    user: AdministrativeUser,
    ip_address: str | None,
    user_agent: str,
    reason: str,
) -> None:
    """Immediately lock an admin account after exhausting OTP or PIN attempts."""
    lockout_minutes = getattr(settings, "ADMIN_LOGIN_LOCKOUT_MINUTES", 15)
    max_attempts = getattr(settings, "ADMIN_LOGIN_MAX_FAILED_ATTEMPTS", 5)
    user.failed_login_attempts = max(user.failed_login_attempts + 1, max_attempts)
    user.locked_until = timezone.now() + timedelta(minutes=lockout_minutes)
    user.save(update_fields=["failed_login_attempts", "locked_until", "updated_at"])
    record_audit_event(
        action="ADMIN_ACCOUNT_LOCKED",
        resource_type="AdministrativeUser",
        resource_id=str(user.id),
        actor=user,
        reason=reason,
        ip_address=ip_address,
        user_agent=user_agent,
        metadata={"locked_until": user.locked_until.isoformat()},
    )


def revoke_user_sessions(
    *,
    target_user: AdministrativeUser,
    revoked_by: AdministrativeUser | None,
    reason: str,
    exclude_session_id: Any = None,
) -> int:
    """Revoke all active AdminSession rows for a target administrative user."""
    queryset = AdminSession.objects.filter(user=target_user, revoked_at__isnull=True)
    if exclude_session_id is not None:
        queryset = queryset.exclude(id=exclude_session_id)
    now = timezone.now()
    count = queryset.update(
        revoked_at=now,
        revoked_by=revoked_by,
        revocation_reason=reason[:255],
        updated_at=now,
    )
    return count


def initiate_password_login(
    *,
    identifier: str,
    password: str,
    ip_address: str | None,
    user_agent: str,
) -> dict[str, Any]:
    """Layer 1: Verify username/email + password and dispatch a time-limited Email OTP."""
    normalized_identifier = (identifier or "").strip()
    user = get_admin_user_by_identifier(normalized_identifier)

    if user is None:
        record_audit_event(
            action="ADMIN_LOGIN_PASSWORD_FAILED",
            resource_type="AdministrativeUser",
            reason="Password login attempted for unrecognized identifier.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"identifier": normalized_identifier},
        )
        raise DomainError(
            detail="Invalid username/email or password.",
            code="INVALID_CREDENTIALS",
            accessible_message="The username, email, or password is incorrect.",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    if user.is_locked_out:
        record_audit_event(
            action="ADMIN_LOGIN_BLOCKED_LOCKOUT",
            resource_type="AdministrativeUser",
            resource_id=str(user.id),
            actor=user,
            reason="Login attempted while account is temporarily locked.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        raise DomainError(
            detail="Account is temporarily locked due to repeated failed authentication attempts.",
            code="ACCOUNT_LOCKED",
            accessible_message="This admin account is temporarily locked. Please wait or contact a Super Admin.",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )

    if not user.is_active or not user.check_password(password):
        locked = _record_failed_attempt_and_maybe_lock(
            user=user,
            ip_address=ip_address,
            user_agent=user_agent,
            reason="Account locked after repeated invalid password attempts.",
        )
        record_audit_event(
            action="ADMIN_LOGIN_PASSWORD_FAILED",
            resource_type="AdministrativeUser",
            resource_id=str(user.id),
            actor=user if user.is_active else None,
            reason="Invalid password or inactive admin account.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"account_active": user.is_active, "locked": locked},
        )
        if locked:
            raise DomainError(
                detail="Account locked due to too many failed password attempts.",
                code="ACCOUNT_LOCKED",
                accessible_message="Too many failed login attempts. Your account is temporarily locked.",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        raise DomainError(
            detail="Invalid username/email or password.",
            code="INVALID_CREDENTIALS",
            accessible_message="The username, email, or password is incorrect.",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    if not user.has_pin_configured:
        record_audit_event(
            action="ADMIN_LOGIN_PIN_NOT_CONFIGURED",
            resource_type="AdministrativeUser",
            resource_id=str(user.id),
            actor=user,
            reason="Admin login blocked because Layer-3 PIN is not configured.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        raise DomainError(
            detail="Administrative PIN is not configured for this account. Ask a Super Admin to set a PIN first.",
            code="PIN_NOT_CONFIGURED",
            accessible_message="Your admin PIN is not set yet. Contact a Super Admin to configure it.",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    expiry_minutes = getattr(settings, "ADMIN_OTP_EXPIRY_MINUTES", 5)
    max_otp_attempts = getattr(settings, "ADMIN_OTP_MAX_ATTEMPTS", 5)
    max_pin_attempts = getattr(settings, "ADMIN_PIN_MAX_ATTEMPTS", 5)
    raw_challenge_token = secrets.token_urlsafe(32)
    raw_otp = generate_numeric_otp(6)
    now = timezone.now()
    expires_at = now + timedelta(minutes=expiry_minutes)
    delivery_email = user.effective_otp_email

    with transaction.atomic():
        if user.failed_login_attempts or user.locked_until:
            user.failed_login_attempts = 0
            user.locked_until = None
            user.save(update_fields=["failed_login_attempts", "locked_until", "updated_at"])

        AdminOTPChallenge.objects.filter(
            user=user,
            stage__in=[AdminAuthStage.PASSWORD_VERIFIED, AdminAuthStage.OTP_VERIFIED],
        ).update(stage=AdminAuthStage.EXPIRED, updated_at=now)

        challenge = AdminOTPChallenge.objects.create(
            user=user,
            challenge_token_hash=hash_session_token(raw_challenge_token),
            otp_hash=make_password(raw_otp),
            delivery_email=delivery_email,
            stage=AdminAuthStage.PASSWORD_VERIFIED,
            max_otp_attempts=max_otp_attempts,
            max_pin_attempts=max_pin_attempts,
            last_otp_sent_at=now,
            expires_at=expires_at,
            ip_address=ip_address,
            user_agent=user_agent,
        )

    try:
        send_admin_otp_email(
            recipient_email=delivery_email,
            username=user.username,
            otp_code=raw_otp,
            expiry_minutes=expiry_minutes,
        )
    except ServiceUnavailableError:
        AdminOTPChallenge.objects.filter(id=challenge.id).update(
            stage=AdminAuthStage.FAILED,
            updated_at=timezone.now(),
        )
        record_audit_event(
            action="ADMIN_OTP_DELIVERY_FAILED",
            resource_type="AdminOTPChallenge",
            resource_id=str(challenge.id),
            actor=user,
            reason="Email OTP delivery failed after retries; challenge invalidated.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        raise

    record_audit_event(
        action="ADMIN_LOGIN_PASSWORD_VERIFIED",
        resource_type="AdminOTPChallenge",
        resource_id=str(challenge.id),
        actor=user,
        reason="Layer-1 password verified; Layer-2 Email OTP dispatched.",
        ip_address=ip_address,
        user_agent=user_agent,
        metadata={"masked_otp_email": mask_email(delivery_email)},
    )

    return {
        "challenge_token": raw_challenge_token,
        "next_step": "OTP",
        "stage": challenge.stage,
        "masked_otp_email": mask_email(delivery_email),
        "expires_at": expires_at,
    }


def resend_otp_challenge(
    *,
    challenge_token: str,
    ip_address: str | None,
    user_agent: str,
) -> dict[str, Any]:
    """Resend a fresh Layer-2 Email OTP for an active PASSWORD_VERIFIED challenge."""
    cooldown_seconds = getattr(settings, "ADMIN_OTP_RESEND_COOLDOWN_SECONDS", 30)
    max_resends = getattr(settings, "ADMIN_OTP_MAX_RESENDS", 3)
    expiry_minutes = getattr(settings, "ADMIN_OTP_EXPIRY_MINUTES", 5)

    with transaction.atomic():
        challenge = (
            AdminOTPChallenge.objects.select_for_update()
            .select_related("user")
            .filter(challenge_token_hash=hash_session_token(challenge_token))
            .first()
        )
        if challenge is None:
            raise DomainError(
                detail="Invalid login challenge token.",
                code="INVALID_CHALLENGE",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        if challenge.stage != AdminAuthStage.PASSWORD_VERIFIED:
            raise DomainError(
                detail="OTP resend is only allowed while awaiting Layer-2 OTP verification.",
                code="INVALID_AUTH_STAGE",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        if not challenge.user.is_active or challenge.user.is_locked_out:
            raise DomainError(
                detail="Administrative account is inactive or temporarily locked.",
                code="ACCOUNT_LOCKED",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        if challenge.resend_count >= max_resends:
            raise DomainError(
                detail="Maximum OTP resend limit reached for this login challenge. Restart login from Step 1.",
                code="OTP_RESEND_LIMIT_EXCEEDED",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        now = timezone.now()
        elapsed = (now - challenge.last_otp_sent_at).total_seconds()
        if elapsed < cooldown_seconds:
            remaining = int(cooldown_seconds - elapsed) + 1
            raise DomainError(
                detail=f"Please wait {remaining} second(s) before requesting another OTP.",
                code="OTP_RESEND_COOLDOWN",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        raw_otp = generate_numeric_otp(6)
        challenge.otp_hash = make_password(raw_otp)
        challenge.resend_count += 1
        challenge.last_otp_sent_at = now
        challenge.expires_at = now + timedelta(minutes=expiry_minutes)
        challenge.delivery_email = challenge.user.effective_otp_email
        challenge.save(
            update_fields=[
                "otp_hash",
                "resend_count",
                "last_otp_sent_at",
                "expires_at",
                "delivery_email",
                "updated_at",
            ],
        )

    send_admin_otp_email(
        recipient_email=challenge.delivery_email,
        username=challenge.user.username,
        otp_code=raw_otp,
        expiry_minutes=expiry_minutes,
    )

    record_audit_event(
        action="ADMIN_OTP_RESENT",
        resource_type="AdminOTPChallenge",
        resource_id=str(challenge.id),
        actor=challenge.user,
        reason="Layer-2 Email OTP resent.",
        ip_address=ip_address,
        user_agent=user_agent,
        metadata={"resend_count": challenge.resend_count},
    )

    return {
        "challenge_token": challenge_token,
        "next_step": "OTP",
        "stage": challenge.stage,
        "masked_otp_email": mask_email(challenge.delivery_email),
        "expires_at": challenge.expires_at,
    }


def verify_otp_challenge(
    *,
    challenge_token: str,
    otp_code: str,
    ip_address: str | None,
    user_agent: str,
) -> dict[str, Any]:
    """Layer 2: Verify the time-limited Email OTP and advance the challenge to OTP_VERIFIED."""
    error: DomainError | None = None
    result_payload: dict[str, Any] = {}

    with transaction.atomic():
        challenge = (
            AdminOTPChallenge.objects.select_for_update()
            .select_related("user")
            .filter(challenge_token_hash=hash_session_token(challenge_token))
            .first()
        )
        if challenge is None:
            record_audit_event(
                action="ADMIN_LOGIN_OTP_FAILED",
                resource_type="AdminOTPChallenge",
                reason="OTP submitted with unknown challenge token.",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            error = DomainError(
                detail="Invalid or expired login challenge.",
                code="INVALID_CHALLENGE",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        else:
            user = challenge.user
            if not user.is_active or user.is_locked_out:
                error = DomainError(
                    detail="Administrative account is inactive or temporarily locked.",
                    code="ACCOUNT_LOCKED",
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                )
            elif challenge.stage != AdminAuthStage.PASSWORD_VERIFIED:
                record_audit_event(
                    action="ADMIN_LOGIN_OTP_INVALID_STAGE",
                    resource_type="AdminOTPChallenge",
                    resource_id=str(challenge.id),
                    actor=user,
                    reason=f"OTP submitted for challenge in stage {challenge.stage}.",
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                error = DomainError(
                    detail="This login challenge is no longer accepting OTP verification.",
                    code="INVALID_AUTH_STAGE",
                    status_code=status.HTTP_401_UNAUTHORIZED,
                )
            elif challenge.is_expired:
                challenge.stage = AdminAuthStage.EXPIRED
                challenge.save(update_fields=["stage", "updated_at"])
                record_audit_event(
                    action="ADMIN_LOGIN_OTP_EXPIRED",
                    resource_type="AdminOTPChallenge",
                    resource_id=str(challenge.id),
                    actor=user,
                    reason="Layer-2 OTP expired before verification.",
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                error = DomainError(
                    detail="The Email OTP has expired. Please restart login from Step 1.",
                    code="OTP_EXPIRED",
                    accessible_message="Your email verification code has expired. Please log in again.",
                    status_code=status.HTTP_401_UNAUTHORIZED,
                )
            elif not challenge.check_otp(otp_code):
                challenge.otp_attempts += 1
                exhausted = challenge.otp_attempts >= challenge.max_otp_attempts
                if exhausted:
                    challenge.stage = AdminAuthStage.FAILED
                challenge.save(update_fields=["otp_attempts", "stage", "updated_at"])

                if exhausted:
                    _lock_user_immediately(
                        user=user,
                        ip_address=ip_address,
                        user_agent=user_agent,
                        reason="Account locked after exceeding Layer-2 Email OTP attempts.",
                    )
                    record_audit_event(
                        action="ADMIN_LOGIN_OTP_LOCKED",
                        resource_type="AdminOTPChallenge",
                        resource_id=str(challenge.id),
                        actor=user,
                        reason="Maximum Layer-2 OTP verification attempts exceeded.",
                        ip_address=ip_address,
                        user_agent=user_agent,
                        metadata={"otp_attempts": challenge.otp_attempts},
                    )
                    error = DomainError(
                        detail="Maximum OTP attempts exceeded. Account temporarily locked.",
                        code="OTP_MAX_ATTEMPTS_EXCEEDED",
                        accessible_message="Too many incorrect verification codes. Account temporarily locked.",
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    )
                else:
                    remaining = challenge.max_otp_attempts - challenge.otp_attempts
                    record_audit_event(
                        action="ADMIN_LOGIN_OTP_FAILED",
                        resource_type="AdminOTPChallenge",
                        resource_id=str(challenge.id),
                        actor=user,
                        reason="Invalid Layer-2 OTP code submitted.",
                        ip_address=ip_address,
                        user_agent=user_agent,
                        metadata={"otp_attempts": challenge.otp_attempts, "remaining_attempts": remaining},
                    )
                    error = DomainError(
                        detail=f"Invalid OTP code. {remaining} attempt(s) remaining.",
                        code="INVALID_OTP",
                        accessible_message="The email verification code is incorrect. Please try again.",
                        status_code=status.HTTP_401_UNAUTHORIZED,
                    )
            else:
                now = timezone.now()
                challenge.stage = AdminAuthStage.OTP_VERIFIED
                challenge.otp_verified_at = now
                challenge.save(update_fields=["stage", "otp_verified_at", "updated_at"])

                record_audit_event(
                    action="ADMIN_LOGIN_OTP_VERIFIED",
                    resource_type="AdminOTPChallenge",
                    resource_id=str(challenge.id),
                    actor=user,
                    reason="Layer-2 Email OTP verified; awaiting Layer-3 PIN.",
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                result_payload = {
                    "challenge_token": challenge_token,
                    "next_step": "PIN",
                    "stage": challenge.stage,
                    "expires_at": challenge.expires_at,
                }

    if error is not None:
        raise error
    return result_payload


def _handle_invalid_pin_attempt(
    *,
    challenge: AdminOTPChallenge,
    ip_address: str | None,
    user_agent: str,
) -> DomainError:
    user = challenge.user
    challenge.pin_attempts += 1
    exhausted = challenge.pin_attempts >= challenge.max_pin_attempts
    if exhausted:
        challenge.stage = AdminAuthStage.FAILED
    challenge.save(update_fields=["pin_attempts", "stage", "updated_at"])

    if exhausted:
        _lock_user_immediately(
            user=user,
            ip_address=ip_address,
            user_agent=user_agent,
            reason="Account locked after exceeding Layer-3 PIN attempts.",
        )
        record_audit_event(
            action="ADMIN_LOGIN_PIN_LOCKED",
            resource_type="AdminOTPChallenge",
            resource_id=str(challenge.id),
            actor=user,
            reason="Maximum Layer-3 PIN verification attempts exceeded.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"pin_attempts": challenge.pin_attempts},
        )
        return AccountLockedError(
            detail="Maximum PIN attempts exceeded. Account temporarily locked.",
            code="PIN_MAX_ATTEMPTS_EXCEEDED",
            accessible_message="Too many incorrect PIN attempts. Account temporarily locked.",
            details={"pin_attempts": challenge.pin_attempts},
        )

    remaining = challenge.max_pin_attempts - challenge.pin_attempts
    record_audit_event(
        action="ADMIN_LOGIN_PIN_FAILED",
        resource_type="AdminOTPChallenge",
        resource_id=str(challenge.id),
        actor=user,
        reason="Invalid Layer-3 PIN submitted.",
        ip_address=ip_address,
        user_agent=user_agent,
        metadata={"pin_attempts": challenge.pin_attempts, "remaining_attempts": remaining},
    )
    return AuthenticationError(
        detail=f"Invalid administrative PIN. {remaining} attempt(s) remaining.",
        code="INVALID_PIN",
        accessible_message="The PIN entered is incorrect. Please try again.",
        details={"remaining_attempts": remaining},
    )


def _complete_pin_challenge_and_issue_session(
    *,
    challenge: AdminOTPChallenge,
    ip_address: str | None,
    user_agent: str,
) -> tuple[AdminSession, str, str]:
    user = challenge.user
    now = timezone.now()
    access_minutes = getattr(settings, "ADMIN_ACCESS_TOKEN_TTL_MINUTES", 15)
    max_hours = getattr(settings, "ADMIN_SESSION_MAX_HOURS", 8)
    raw_access_token = secrets.token_urlsafe(48)
    raw_refresh_token = secrets.token_urlsafe(48)

    challenge.stage = AdminAuthStage.COMPLETED
    challenge.completed_at = now
    challenge.save(update_fields=["stage", "completed_at", "updated_at"])

    user.last_login = now
    user.failed_login_attempts = 0
    user.locked_until = None
    user.save(update_fields=["last_login", "failed_login_attempts", "locked_until", "updated_at"])

    issued_session = AdminSession.objects.create(
        user=user,
        challenge=challenge,
        token_hash=hash_session_token(raw_access_token),
        refresh_token_hash=hash_session_token(raw_refresh_token),
        last_activity_at=now,
        access_expires_at=now + timedelta(minutes=access_minutes),
        expires_at=now + timedelta(hours=max_hours),
        ip_address=ip_address,
        user_agent=user_agent,
    )

    record_audit_event(
        action="ADMIN_LOGIN_SUCCEEDED",
        resource_type="AdminSession",
        resource_id=str(issued_session.id),
        actor=user,
        reason="Completed 3-layer administrative authentication (Password -> Email OTP -> PIN).",
        ip_address=ip_address,
        user_agent=user_agent,
        metadata={"challenge_id": str(challenge.id), "role": user.role},
    )
    return issued_session, raw_access_token, raw_refresh_token


def verify_pin_and_issue_session(
    *,
    challenge_token: str,
    pin: str,
    ip_address: str | None,
    user_agent: str,
) -> tuple[AdminSession, str, str]:
    """Layer 3: Verify administrative PIN for an OTP_VERIFIED challenge and issue an AdminSession."""
    error: DomainError | None = None
    issued_session: AdminSession | None = None
    raw_access_token = ""
    raw_refresh_token = ""

    with transaction.atomic():
        challenge = (
            AdminOTPChallenge.objects.select_for_update()
            .select_related("user")
            .filter(challenge_token_hash=hash_session_token(challenge_token))
            .first()
        )
        if challenge is None:
            record_audit_event(
                action="ADMIN_LOGIN_PIN_FAILED",
                resource_type="AdminOTPChallenge",
                reason="PIN submitted with unknown challenge token.",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            error = DomainError(
                detail="Invalid or expired login challenge.",
                code="INVALID_CHALLENGE",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        elif not challenge.user.is_active or challenge.user.is_locked_out:
            error = DomainError(
                detail="Administrative account is inactive or temporarily locked.",
                code="ACCOUNT_LOCKED",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        elif challenge.stage == AdminAuthStage.PASSWORD_VERIFIED:
            record_audit_event(
                action="ADMIN_LOGIN_STAGE_BYPASS_ATTEMPT",
                resource_type="AdminOTPChallenge",
                resource_id=str(challenge.id),
                actor=challenge.user,
                reason="Attempted Layer-3 PIN verification before completing Layer-2 Email OTP.",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            error = AuthStageViolationError(
                detail="Email OTP verification (Step 2) must be completed before PIN verification.",
                code="OTP_VERIFICATION_REQUIRED",
                accessible_message="You must verify your email OTP code before entering your PIN.",
                details={"current_stage": challenge.stage, "required_stage": AdminAuthStage.OTP_VERIFIED},
            )
        elif challenge.stage != AdminAuthStage.OTP_VERIFIED:
            record_audit_event(
                action="ADMIN_LOGIN_PIN_INVALID_STAGE",
                resource_type="AdminOTPChallenge",
                resource_id=str(challenge.id),
                actor=challenge.user,
                reason=f"PIN submitted for challenge in stage {challenge.stage}.",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            error = DomainError(
                detail="This login challenge is no longer valid for PIN verification.",
                code="INVALID_AUTH_STAGE",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        elif challenge.is_expired:
            challenge.stage = AdminAuthStage.EXPIRED
            challenge.save(update_fields=["stage", "updated_at"])
            record_audit_event(
                action="ADMIN_LOGIN_CHALLENGE_EXPIRED",
                resource_type="AdminOTPChallenge",
                resource_id=str(challenge.id),
                actor=challenge.user,
                reason="Login challenge expired before PIN verification.",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            error = DomainError(
                detail="Your login challenge has expired. Please restart login from Step 1.",
                code="CHALLENGE_EXPIRED",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        elif not challenge.user.check_pin(pin):
            error = _handle_invalid_pin_attempt(
                challenge=challenge,
                ip_address=ip_address,
                user_agent=user_agent,
            )
        else:
            issued_session, raw_access_token, raw_refresh_token = _complete_pin_challenge_and_issue_session(
                challenge=challenge,
                ip_address=ip_address,
                user_agent=user_agent,
            )

    if error is not None:
        raise error
    if issued_session is None:
        raise DomainError(detail="Failed to issue administrative session.", code="SESSION_ISSUE_ERROR")
    return issued_session, raw_access_token, raw_refresh_token


def refresh_admin_session(
    *,
    raw_refresh_token: str,
    ip_address: str | None,
    user_agent: str,
) -> tuple[AdminSession, str, str]:
    """Rotate short-lived access token (15m) & refresh token backed by revocable AdminSession (EVOT-65)."""
    token_clean = (raw_refresh_token or "").strip()
    if not token_clean:
        raise AuthenticationError(
            detail="A valid refresh token is required.",
            code="REFRESH_TOKEN_REQUIRED",
        )

    error: DomainError | None = None
    refreshed_session: AdminSession | None = None
    new_access_token = ""
    new_refresh_token = ""

    with transaction.atomic():
        session = (
            AdminSession.objects.select_for_update(of=("self",))
            .select_related("user")
            .filter(refresh_token_hash=hash_session_token(token_clean))
            .first()
        )
        if session is None:
            error = AuthenticationError(
                detail="Invalid or already-rotated refresh token.",
                code="INVALID_REFRESH_TOKEN",
            )
        elif session.is_revoked:
            error = SessionExpiredError(
                detail="Admin session has been revoked. Please sign in again.",
                code="ADMIN_SESSION_REVOKED",
            )
        elif session.is_expired:
            session.revoke(reason="Absolute session timeout exceeded during refresh.")
            error = SessionExpiredError(
                detail="Admin refresh session has expired. Please sign in again.",
                code="ADMIN_SESSION_EXPIRED",
            )
        elif session.is_idle_expired:
            session.revoke(reason="Idle session timeout exceeded during refresh.")
            error = SessionExpiredError(
                detail="Admin session expired due to inactivity. Please sign in again.",
                code="ADMIN_SESSION_IDLE_EXPIRED",
            )
        elif not session.user.is_active or session.user.is_locked_out:
            session.revoke(reason="Administrative account is inactive or locked.")
            error = AuthenticationError(
                detail="Administrative account is inactive or locked.",
                code="ADMIN_ACCOUNT_INACTIVE_OR_LOCKED",
            )
        else:
            now = timezone.now()
            access_minutes = getattr(settings, "ADMIN_ACCESS_TOKEN_TTL_MINUTES", 15)
            new_access_token = secrets.token_urlsafe(48)
            new_refresh_token = secrets.token_urlsafe(48)
            session.token_hash = hash_session_token(new_access_token)
            session.refresh_token_hash = hash_session_token(new_refresh_token)
            session.access_expires_at = now + timedelta(minutes=access_minutes)
            session.last_activity_at = now
            session.save(
                update_fields=[
                    "token_hash",
                    "refresh_token_hash",
                    "access_expires_at",
                    "last_activity_at",
                    "updated_at",
                ],
            )
            record_audit_event(
                action="ADMIN_SESSION_REFRESHED",
                resource_type="AdminSession",
                resource_id=str(session.id),
                actor=session.user,
                reason="Rotated short-lived admin access and refresh tokens.",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            refreshed_session = session

    if error is not None:
        raise error
    if refreshed_session is None:
        raise AuthenticationError(detail="Unable to refresh admin session.")
    return refreshed_session, new_access_token, new_refresh_token


def change_own_pin(
    *,
    user: AdministrativeUser,
    current_pin: str,
    new_pin: str,
    current_session: AdminSession | None,
    ip_address: str | None,
    user_agent: str,
) -> int:
    """Allow an authenticated admin to rotate their own Layer-3 PIN inside the dashboard."""
    if not user.check_pin(current_pin):
        record_audit_event(
            action="ADMIN_SELF_PIN_CHANGE_FAILED",
            resource_type="AdministrativeUser",
            resource_id=str(user.id),
            actor=user,
            reason="Incorrect current PIN supplied during self-service PIN change.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        raise DomainError(
            detail="Current PIN is incorrect.",
            code="INVALID_CURRENT_PIN",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    if current_pin.strip() == new_pin.strip():
        raise DomainError(
            detail="New PIN must be different from your current PIN.",
            code="PIN_UNCHANGED",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    with transaction.atomic():
        user.set_pin(new_pin)
        user.updated_by = user
        user.save(update_fields=["pin_hash", "pin_updated_at", "updated_by", "updated_at"])
        revoked_count = revoke_user_sessions(
            target_user=user,
            revoked_by=user,
            reason="Other sessions revoked after self-service PIN rotation.",
            exclude_session_id=current_session.id if current_session else None,
        )
        record_audit_event(
            action="ADMIN_SELF_PIN_CHANGED",
            resource_type="AdministrativeUser",
            resource_id=str(user.id),
            actor=user,
            reason="Admin updated their own Layer-3 PIN.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"revoked_other_sessions": revoked_count},
        )
    return revoked_count


def create_admin_account(
    *,
    actor: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None,
    user_agent: str,
) -> AdministrativeUser:
    """Create a new administrative account enforcing 4-tier RBAC hierarchy."""
    target_role = validated_data["role"]
    if not actor.can_manage_role(target_role):
        record_audit_event(
            action="ADMIN_ROLE_ESCALATION_BLOCKED",
            resource_type="AdministrativeUser",
            actor=actor,
            reason=f"{actor.role} attempted to create account with role {target_role}.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"requested_role": target_role},
        )
        raise RolePrivilegeError(
            detail=f"{actor.role} is not permitted to create accounts with role {target_role}.",
            code="ROLE_PRIVILEGE_ESCALATION_DENIED",
            details={"actor_role": actor.role, "requested_role": target_role},
        )

    password = validated_data.pop("password")
    pin = validated_data.pop("pin")
    is_creator = target_role == AdminRole.CREATOR_SUPERUSER
    is_staff = target_role in {AdminRole.CREATOR_SUPERUSER, AdminRole.SUPER_ADMIN}

    with transaction.atomic():
        admin_user = AdministrativeUser(
            username=validated_data["username"],
            email=validated_data["email"],
            otp_email=validated_data.get("otp_email", ""),
            first_name=validated_data.get("first_name", ""),
            last_name=validated_data.get("last_name", ""),
            role=target_role,
            is_active=validated_data.get("is_active", True),
            is_staff=is_staff,
            is_superuser=is_creator,
            created_by=actor,
            updated_by=actor,
        )
        admin_user.set_password(password)
        admin_user.set_pin(pin)
        admin_user.save()

        record_audit_event(
            action="ADMIN_ACCOUNT_CREATED",
            resource_type="AdministrativeUser",
            resource_id=str(admin_user.id),
            actor=actor,
            reason=f"Created administrative account '{admin_user.username}' with role {admin_user.role}.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "username": admin_user.username,
                "role": admin_user.role,
                "masked_otp_email": mask_email(admin_user.effective_otp_email),
            },
        )
    return admin_user


def _ensure_not_removing_last_creator(target_user: AdministrativeUser, *, new_role: str, new_is_active: bool) -> None:
    if target_user.role != AdminRole.CREATOR_SUPERUSER:
        return
    if new_role == AdminRole.CREATOR_SUPERUSER and new_is_active:
        return
    other_active_creators = (
        AdministrativeUser.objects.filter(role=AdminRole.CREATOR_SUPERUSER, is_active=True)
        .exclude(id=target_user.id)
        .exists()
    )
    if not other_active_creators:
        raise DomainError(
            detail="Cannot demote or deactivate the last active CREATOR_SUPERUSER account.",
            code="LAST_CREATOR_PROTECTED",
            status_code=status.HTTP_400_BAD_REQUEST,
        )


def update_admin_account(
    *,
    actor: AdministrativeUser,
    target_user: AdministrativeUser,
    validated_data: dict[str, Any],
    ip_address: str | None,
    user_agent: str,
) -> AdministrativeUser:
    """Update admin metadata, OTP email, role, or active state with strict RBAC and session revocation."""
    if not actor.can_manage_user(target_user):
        raise DomainError(
            detail=f"{actor.role} cannot modify an account with role {target_user.role}.",
            code="INSUFFICIENT_ROLE_PRIVILEGE",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    new_role = validated_data.get("role", target_user.role)
    if "role" in validated_data and not actor.can_manage_role(new_role):
        record_audit_event(
            action="ADMIN_ROLE_ESCALATION_BLOCKED",
            resource_type="AdministrativeUser",
            resource_id=str(target_user.id),
            actor=actor,
            reason=f"{actor.role} attempted to change {target_user.username}'s role to {new_role}.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"previous_role": target_user.role, "requested_role": new_role},
        )
        raise RolePrivilegeError(
            detail=f"{actor.role} is not permitted to assign role {new_role}.",
            code="ROLE_PRIVILEGE_ESCALATION_DENIED",
            details={"actor_role": actor.role, "requested_role": new_role},
        )

    new_is_active = validated_data.get("is_active", target_user.is_active)
    _ensure_not_removing_last_creator(target_user, new_role=new_role, new_is_active=new_is_active)

    role_changed = new_role != target_user.role
    deactivated = target_user.is_active and not new_is_active
    otp_email_changed = "otp_email" in validated_data and validated_data["otp_email"] != target_user.otp_email
    changed_fields: list[str] = []

    with transaction.atomic():
        for field in ("first_name", "last_name", "otp_email", "role", "is_active"):
            if field in validated_data:
                setattr(target_user, field, validated_data[field])
                changed_fields.append(field)

        if role_changed:
            target_user.is_superuser = target_user.role == AdminRole.CREATOR_SUPERUSER
            target_user.is_staff = target_user.role in {AdminRole.CREATOR_SUPERUSER, AdminRole.SUPER_ADMIN}

        target_user.updated_by = actor
        target_user.save()

        revoked_count = 0
        if role_changed or deactivated:
            reason = "Account deactivated by administrator." if deactivated else "Administrative role changed."
            revoked_count = revoke_user_sessions(
                target_user=target_user,
                revoked_by=actor,
                reason=reason,
            )

        if deactivated:
            action = "ADMIN_ACCOUNT_DEACTIVATED"
        elif otp_email_changed and changed_fields == ["otp_email"]:
            action = "ADMIN_OTP_EMAIL_UPDATED"
        else:
            action = "ADMIN_ACCOUNT_UPDATED"
        record_audit_event(
            action=action,
            resource_type="AdministrativeUser",
            resource_id=str(target_user.id),
            actor=actor,
            reason=f"Updated administrative account '{target_user.username}'.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "changed_fields": changed_fields,
                "role": target_user.role,
                "is_active": target_user.is_active,
                "revoked_sessions": revoked_count,
            },
        )
    return target_user


def reset_admin_pin(
    *,
    actor: AdministrativeUser,
    target_user: AdministrativeUser,
    new_pin: str,
    revoke_sessions: bool,
    ip_address: str | None,
    user_agent: str,
) -> int:
    """Allow CREATOR_SUPERUSER or SUPER_ADMIN (for managed roles) to reset another admin's PIN."""
    if not actor.can_manage_user(target_user):
        raise DomainError(
            detail=f"{actor.role} cannot reset the PIN for an account with role {target_user.role}.",
            code="INSUFFICIENT_ROLE_PRIVILEGE",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    with transaction.atomic():
        target_user.set_pin(new_pin)
        target_user.updated_by = actor
        target_user.save(update_fields=["pin_hash", "pin_updated_at", "updated_by", "updated_at"])

        revoked_count = 0
        if revoke_sessions:
            revoked_count = revoke_user_sessions(
                target_user=target_user,
                revoked_by=actor,
                reason="PIN reset by superior administrator.",
            )

        record_audit_event(
            action="ADMIN_PIN_RESET",
            resource_type="AdministrativeUser",
            resource_id=str(target_user.id),
            actor=actor,
            reason=f"Reset Layer-3 PIN for '{target_user.username}'.",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"revoked_sessions": revoked_count},
        )
    return revoked_count


def unlock_admin_account(
    *,
    actor: AdministrativeUser,
    target_user: AdministrativeUser,
    ip_address: str | None,
    user_agent: str,
) -> None:
    """Clear lockout and failed-login counter for a managed admin account."""
    if not actor.can_manage_user(target_user):
        raise DomainError(
            detail=f"{actor.role} cannot unlock an account with role {target_user.role}.",
            code="INSUFFICIENT_ROLE_PRIVILEGE",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    with transaction.atomic():
        target_user.failed_login_attempts = 0
        target_user.locked_until = None
        target_user.updated_by = actor
        target_user.save(update_fields=["failed_login_attempts", "locked_until", "updated_by", "updated_at"])
        record_audit_event(
            action="ADMIN_ACCOUNT_UNLOCKED",
            resource_type="AdministrativeUser",
            resource_id=str(target_user.id),
            actor=actor,
            reason=f"Cleared authentication lockout for '{target_user.username}'.",
            ip_address=ip_address,
            user_agent=user_agent,
        )
