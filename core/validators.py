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


ALLOWED_MEDIA_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".svg"}
MAX_MEDIA_UPLOAD_BYTES = 2 * 1024 * 1024  # 2 MB
WEBP_HEADER_MIN_BYTES = 12
UNSAFE_SVG_PATTERN = re.compile(
    r"<\s*script\b|javascript\s*:|vbscript\s*:|<\s*foreignobject\b|<!\s*entity\b|\bon[a-z]+\s*=",
    re.IGNORECASE,
)


def validate_csv_file_extension(filename: str) -> None:
    """Ensure uploaded electoral import files use the .csv extension only."""
    suffix = Path(filename or "").suffix.lower()
    if suffix != ".csv":
        raise ValidationError("Only .csv files are supported for electoral data imports.")


def _validate_media_signature(suffix: str, raw_bytes: bytes) -> None:
    if suffix == ".png" and not raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValidationError("Invalid PNG image signature.")
    if suffix in {".jpg", ".jpeg"} and not raw_bytes.startswith(b"\xff\xd8\xff"):
        raise ValidationError("Invalid JPEG image signature.")
    if suffix == ".webp" and not (
        len(raw_bytes) >= WEBP_HEADER_MIN_BYTES and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP"
    ):
        raise ValidationError("Invalid WEBP image signature.")
    if suffix == ".svg":
        try:
            text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValidationError("SVG file must be valid UTF-8 text.") from exc
        if "<svg" not in text.lower():
            raise ValidationError("Uploaded .svg file does not contain a valid <svg> root element.")
        if UNSAFE_SVG_PATTERN.search(text):
            raise ValidationError("SVG contains disallowed scripting or event handler attributes.")


def validate_electoral_media_upload(uploaded_file) -> None:
    """Validate PNG/JPEG/WEBP/SVG uploads for party flags and electoral symbols (max 2 MB, XSS-safe SVG)."""
    if uploaded_file is None:
        return
    filename = getattr(uploaded_file, "name", "") or ""
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_MEDIA_EXTENSIONS:
        raise ValidationError("Only PNG, JPEG, WEBP, or SVG image files are allowed.")

    size = getattr(uploaded_file, "size", None)
    if size is not None and size > MAX_MEDIA_UPLOAD_BYTES:
        raise ValidationError("Image file size must not exceed 2 MB.")

    pos = uploaded_file.tell() if hasattr(uploaded_file, "tell") else 0
    raw_bytes = uploaded_file.read(MAX_MEDIA_UPLOAD_BYTES + 1)
    if hasattr(uploaded_file, "seek"):
        uploaded_file.seek(pos)

    if not raw_bytes:
        raise ValidationError("Uploaded image file is empty.")
    if len(raw_bytes) > MAX_MEDIA_UPLOAD_BYTES:
        raise ValidationError("Image file size must not exceed 2 MB.")

    _validate_media_signature(suffix, raw_bytes)
