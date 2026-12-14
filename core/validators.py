import hashlib
import hmac
import re
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError

CNIC_REGEX = re.compile(r"^\d{13}$")
ADMIN_PIN_REGEX = re.compile(r"^\d{4,8}$")


def validate_admin_pin(raw_pin: str) -> None:
    """Validate that an administrative PIN consists of 4 to 8 ASCII digits."""
    if not ADMIN_PIN_REGEX.match((raw_pin or "").strip()):
        raise ValidationError("PIN must be between 4 and 8 numeric digits.")


def normalize_cnic(raw_cnic: str) -> str:
    """Strip dashes/spaces from a CNIC string and validate 13-digit format."""
    cleaned = re.sub(r"[-\s]", "", (raw_cnic or "").strip())
    validate_cnic_format(cleaned)
    return cleaned


def validate_cnic_format(value: str) -> None:
    """Validate that a CNIC consists of exactly 13 ASCII digits."""
    if not CNIC_REGEX.match(value or ""):
        raise ValidationError("CNIC must be exactly 13 digits without letters or extra symbols.")


def compute_cnic_lookup_hash(normalized_cnic: str) -> str:
    """Compute a deterministic keyed HMAC-SHA256 digest for CNIC lookup and uniqueness."""
    secret = settings.CNIC_HMAC_SECRET.encode("utf-8")
    return hmac.new(secret, normalized_cnic.encode("utf-8"), hashlib.sha256).hexdigest()


def validate_csv_file_extension(filename: str) -> None:
    """Ensure uploaded electoral import files use the .csv extension only."""
    suffix = Path(filename or "").suffix.lower()
    if suffix != ".csv":
        raise ValidationError("Only .csv files are supported for electoral data imports.")
