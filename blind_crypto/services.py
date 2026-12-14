import base64
import hashlib
import math
import secrets

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings
from django.db import transaction

from accounts.models import AdministrativeUser
from audit.services import record_audit_event
from blind_crypto.models import ConstituencySigningKey
from constituencies.models import ElectionConstituency
from core.exceptions import DomainError
from elections.models import Election

BLIND_DOMAIN_PREFIX = b"EVOTING_BLIND_BALLOT_V1:"
MIN_BALLOT_TOKEN_BYTES = 16


def _get_crypto_fernet() -> Fernet:
    configured = (getattr(settings, "BLIND_CRYPTO_ENCRYPTION_KEY", "") or "").strip()
    if configured:
        return Fernet(configured.encode("utf-8"))
    seed = f"blind_crypto:{settings.SECRET_KEY}".encode()
    derived = base64.urlsafe_b64encode(hashlib.sha256(seed).digest())
    return Fernet(derived)


def _encrypt_private_d(d_hex: str) -> str:
    return _get_crypto_fernet().encrypt(d_hex.encode("utf-8")).decode("utf-8")


def _decrypt_private_d(ciphertext: str) -> int:
    d_hex = _get_crypto_fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    return int(d_hex, 16)


def hash_token_to_int(token_hex: str, modulus_n: int) -> int:
    """Deterministically hash a random ballot token into an integer message representative < n."""
    try:
        token_bytes = bytes.fromhex(token_hex.strip())
    except ValueError as exc:
        raise DomainError(detail="Ballot token must be a valid hex string.", code="INVALID_TOKEN_HEX") from exc
    if len(token_bytes) < MIN_BALLOT_TOKEN_BYTES:
        raise DomainError(detail="Ballot token must be at least 128 bits (32 hex chars).", code="WEAK_BALLOT_TOKEN")

    digest = hashlib.sha256(BLIND_DOMAIN_PREFIX + token_bytes).digest()
    msg_int = int.from_bytes(digest, "big") % modulus_n
    if msg_int <= 1:
        msg_int += 2
    return msg_int


def compute_token_hash(token_hex: str) -> str:
    """Return unique SHA-256 hex digest of an unblinded ballot token (stored on AnonymousBallot)."""
    token_bytes = bytes.fromhex(token_hex.strip())
    return hashlib.sha256(token_bytes).hexdigest()


def generate_random_ballot_token() -> str:
    """Generate a cryptographically secure 256-bit random ballot token (64 hex chars)."""
    return secrets.token_hex(32)


def blind_token(*, token_hex: str, n_hex: str, e: int) -> tuple[str, str]:
    """Client-side RSA blinding: m' = (H(token) * r^e) mod n. Returns (blinded_hex, r_hex)."""
    n = int(n_hex, 16)
    m = hash_token_to_int(token_hex, n)
    while True:
        r = secrets.randbelow(n - 3) + 2
        if math.gcd(r, n) == 1:
            break
    blinded = (m * pow(r, e, n)) % n
    return format(blinded, "x"), format(r, "x")


def sign_blinded_token(*, signing_key: ConstituencySigningKey, blinded_token_hex: str) -> str:
    """Server-side blind signing: s' = (m')^d mod n without ever learning the underlying token."""
    try:
        blinded_int = int(blinded_token_hex.strip(), 16)
    except ValueError as exc:
        raise DomainError(
            detail="blinded_token_hex must be a valid hex integer.",
            code="INVALID_BLINDED_TOKEN",
        ) from exc

    n = int(signing_key.public_modulus_hex, 16)
    if blinded_int <= 1 or blinded_int >= n:
        raise DomainError(
            detail="Blinded token integer is outside the valid RSA modulus range.",
            code="BLINDED_TOKEN_OUT_OF_RANGE",
        )

    d = _decrypt_private_d(signing_key.private_d_encrypted)
    blinded_sig = pow(blinded_int, d, n)
    return format(blinded_sig, "x")


def unblind_signature(*, blinded_sig_hex: str, r_hex: str, n_hex: str) -> str:
    """Client-side unblinding: s = (s' * r^-1) mod n."""
    n = int(n_hex, 16)
    r = int(r_hex, 16)
    blinded_sig = int(blinded_sig_hex, 16)
    r_inv = pow(r, -1, n)
    sig = (blinded_sig * r_inv) % n
    return format(sig, "x")


def verify_unblinded_signature(
    *,
    signing_key: ConstituencySigningKey,
    token_hex: str,
    unblinded_signature_hex: str,
) -> bool:
    """Unauthenticated verification: checks s^e mod n == H(token) mod n."""
    try:
        sig_int = int(unblinded_signature_hex.strip(), 16)
    except ValueError:
        return False

    n = int(signing_key.public_modulus_hex, 16)
    if sig_int <= 1 or sig_int >= n:
        return False

    try:
        expected_m = hash_token_to_int(token_hex, n)
    except DomainError:
        return False

    recovered_m = pow(sig_int, signing_key.public_exponent, n)
    return recovered_m == expected_m


def get_or_create_signing_key(
    *,
    election: Election,
    election_constituency: ElectionConstituency,
    actor: AdministrativeUser | None = None,
) -> ConstituencySigningKey:
    """Return or generate a 2048-bit RSA signing keypair for (election, election_constituency)."""
    existing = ConstituencySigningKey.objects.filter(
        election=election,
        election_constituency=election_constituency,
        is_active=True,
    ).first()
    if existing is not None:
        return existing

    with transaction.atomic():
        existing = (
            ConstituencySigningKey.objects.select_for_update()
            .filter(election=election, election_constituency=election_constituency)
            .first()
        )
        if existing is not None:
            return existing

        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pub_numbers = private_key.public_key().public_numbers()
        priv_numbers = private_key.private_numbers()

        n_hex = format(pub_numbers.n, "x")
        d_hex = format(priv_numbers.d, "x")
        fingerprint = hashlib.sha256(f"{n_hex}:{pub_numbers.e}".encode()).hexdigest()

        key = ConstituencySigningKey.objects.create(
            election=election,
            election_constituency=election_constituency,
            public_modulus_hex=n_hex,
            public_exponent=pub_numbers.e,
            private_d_encrypted=_encrypt_private_d(d_hex),
            key_size_bits=2048,
            key_fingerprint_sha256=fingerprint,
            created_by=actor,
            updated_by=actor,
        )
        record_audit_event(
            action="BLIND_SIGNING_KEY_GENERATED",
            resource_type="ConstituencySigningKey",
            resource_id=str(key.id),
            actor=actor,
            reason=(
                f"Generated 2048-bit RSA blind-signing key for election '{election.code}' "
                f"constituency '{election_constituency.constituency.code}'."
            ),
            metadata={"key_fingerprint_sha256": fingerprint},
        )
        return key
