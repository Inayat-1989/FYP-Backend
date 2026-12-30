import base64
import binascii
import json
from dataclasses import dataclass
from typing import Any

import webauthn
from django.conf import settings
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, options_to_json
from webauthn.helpers.structs import (
    AuthenticatorAttachment,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from core.enums import BiometricProvider
from core.exceptions import BiometricVerificationError


@dataclass(frozen=True)
class VerifiedRegistrationResult:
    credential_id: str
    public_key: str
    sign_count: int
    aaguid: str
    biometric_provider: str


@dataclass(frozen=True)
class VerifiedAuthenticationResult:
    credential_id: str
    new_sign_count: int
    biometric_provider: str


def _safe_credential_id_bytes(cred_id: str) -> bytes:
    """Decode base64url WebAuthn credential ID to bytes, with UTF-8 fallback for simulated demo IDs."""
    try:
        return base64url_to_bytes(cred_id)
    except (ValueError, binascii.Error):
        return cred_id.encode("utf-8")


def build_webauthn_registration_options(
    *,
    user_id_bytes: bytes,
    user_name: str,
    user_display_name: str,
    existing_credential_ids: list[str],
) -> tuple[dict[str, Any], str]:
    """Generate FIDO2/WebAuthn registration options locked to the laptop's built-in platform fingerprint sensor."""
    exclude_credentials = [
        PublicKeyCredentialDescriptor(
            id=_safe_credential_id_bytes(cred_id),
            transports=[AuthenticatorTransport.INTERNAL],
        )
        for cred_id in existing_credential_ids
        if cred_id
    ]
    options = webauthn.generate_registration_options(
        rp_id=settings.WEBAUTHN_RP_ID,
        rp_name=settings.WEBAUTHN_RP_NAME,
        user_id=user_id_bytes,
        user_name=user_name,
        user_display_name=user_display_name,
        exclude_credentials=exclude_credentials,
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.PLATFORM,
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
    )
    options_dict = json.loads(options_to_json(options))
    # WebAuthn Level 3 hint directs Chrome/Edge straight to built-in Windows Hello / Touch ID
    # instead of offering external USB security keys or phone QR passkeys.
    options_dict["hints"] = ["client-device"]
    challenge_b64 = bytes_to_base64url(options.challenge)
    return options_dict, challenge_b64


def build_webauthn_authentication_options(
    *,
    allowed_credential_ids: list[str],
) -> tuple[dict[str, Any], str]:
    """Generate FIDO2/WebAuthn authentication options locked to internal platform biometrics."""
    allow_credentials = [
        PublicKeyCredentialDescriptor(
            id=_safe_credential_id_bytes(cred_id),
            transports=[AuthenticatorTransport.INTERNAL],
        )
        for cred_id in allowed_credential_ids
        if cred_id
    ]
    options = webauthn.generate_authentication_options(
        rp_id=settings.WEBAUTHN_RP_ID,
        allow_credentials=allow_credentials,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    options_dict = json.loads(options_to_json(options))
    options_dict["hints"] = ["client-device"]
    challenge_b64 = bytes_to_base64url(options.challenge)
    return options_dict, challenge_b64


def verify_biometric_registration(
    *,
    expected_challenge_b64: str,
    credential_payload: dict[str, Any],
    provider: str = BiometricProvider.WEBAUTHN,
) -> VerifiedRegistrationResult:
    """Verify WebAuthn registration attestation (or controlled SIMULATED provider in dev/test)."""
    if provider == BiometricProvider.SIMULATED:
        if not getattr(settings, "ALLOW_SIMULATED_BIOMETRICS", False):
            raise BiometricVerificationError(
                detail="Simulated biometric credentials are disabled in this environment.",
                code="SIMULATED_BIOMETRICS_DISABLED",
            )
        credential_id = (credential_payload.get("credential_id") or "").strip()
        public_key = (credential_payload.get("public_key") or "").strip()
        provided_challenge = (credential_payload.get("challenge") or "").strip()
        if not credential_id or not public_key or provided_challenge != expected_challenge_b64:
            raise BiometricVerificationError(
                detail="Invalid simulated biometric registration payload or challenge mismatch.",
                code="INVALID_BIOMETRIC_ATTESTATION",
            )
        return VerifiedRegistrationResult(
            credential_id=credential_id,
            public_key=public_key,
            sign_count=int(credential_payload.get("sign_count", 0)),
            aaguid=str(credential_payload.get("aaguid", "00000000-0000-0000-0000-000000000000")),
            biometric_provider=BiometricProvider.SIMULATED,
        )

    try:
        verified = webauthn.verify_registration_response(
            credential=credential_payload,
            expected_challenge=base64url_to_bytes(expected_challenge_b64),
            expected_rp_id=settings.WEBAUTHN_RP_ID,
            expected_origin=settings.WEBAUTHN_ORIGIN,
            require_user_verification=True,
        )
    except Exception as exc:
        raise BiometricVerificationError(
            detail=f"WebAuthn registration attestation verification failed: {exc}",
            code="WEBAUTHN_ATTESTATION_FAILED",
            accessible_message="Fingerprint enrollment could not be verified. Please try scanning again.",
        ) from exc

    return VerifiedRegistrationResult(
        credential_id=bytes_to_base64url(verified.credential_id),
        public_key=bytes_to_base64url(verified.credential_public_key),
        sign_count=int(verified.sign_count),
        aaguid=str(verified.aaguid or ""),
        biometric_provider=BiometricProvider.WEBAUTHN,
    )


def verify_biometric_authentication(
    *,
    expected_challenge_b64: str,
    credential_id: str,
    stored_public_key: str,
    stored_sign_count: int,
    credential_payload: dict[str, Any],
    provider: str = BiometricProvider.WEBAUTHN,
) -> VerifiedAuthenticationResult:
    """Verify WebAuthn assertion and enforce monotonic sign_count replay protection."""
    if provider == BiometricProvider.SIMULATED:
        if not getattr(settings, "ALLOW_SIMULATED_BIOMETRICS", False):
            raise BiometricVerificationError(
                detail="Simulated biometric verification is disabled in this environment.",
                code="SIMULATED_BIOMETRICS_DISABLED",
            )
        provided_challenge = (credential_payload.get("challenge") or "").strip()
        provided_cred_id = (credential_payload.get("credential_id") or "").strip()
        signature_token = (credential_payload.get("simulated_signature") or "").strip()
        new_sign_count = int(credential_payload.get("sign_count", stored_sign_count + 1))

        expected_sig = base64.urlsafe_b64encode(
            f"{stored_public_key}:{expected_challenge_b64}".encode(),
        ).decode("utf-8")

        if (
            provided_cred_id != credential_id
            or provided_challenge != expected_challenge_b64
            or signature_token != expected_sig
        ):
            raise BiometricVerificationError(
                detail="Biometric assertion signature or challenge verification failed.",
                code="BIOMETRIC_ASSERTION_FAILED",
                accessible_message=(
                    "Your fingerprint could not be verified. Please place your finger firmly and try again."
                ),
            )
        if stored_sign_count > 0 and new_sign_count <= stored_sign_count:
            raise BiometricVerificationError(
                detail="Potential cloned authenticator detected: sign_count did not advance.",
                code="BIOMETRIC_REPLAY_DETECTED",
                accessible_message=(
                    "A biometric security anomaly was detected. Please contact the polling officer immediately."
                ),
            )
        return VerifiedAuthenticationResult(
            credential_id=credential_id,
            new_sign_count=new_sign_count,
            biometric_provider=BiometricProvider.SIMULATED,
        )

    try:
        verified = webauthn.verify_authentication_response(
            credential=credential_payload,
            expected_challenge=base64url_to_bytes(expected_challenge_b64),
            expected_rp_id=settings.WEBAUTHN_RP_ID,
            expected_origin=settings.WEBAUTHN_ORIGIN,
            credential_public_key=base64url_to_bytes(stored_public_key),
            credential_current_sign_count=stored_sign_count,
            require_user_verification=True,
        )
    except Exception as exc:
        raise BiometricVerificationError(
            detail=f"WebAuthn biometric assertion failed: {exc}",
            code="WEBAUTHN_ASSERTION_FAILED",
            accessible_message=(
                "Your fingerprint scan could not be verified. Please place your finger firmly and try again."
            ),
        ) from exc

    return VerifiedAuthenticationResult(
        credential_id=credential_id,
        new_sign_count=int(verified.new_sign_count),
        biometric_provider=BiometricProvider.WEBAUTHN,
    )
