import base64
import hashlib
from typing import Any

from cryptography.fernet import Fernet
from django.conf import settings


def _get_cnic_fernet() -> Fernet:
    """Return a Fernet cipher from CNIC_ENCRYPTION_KEY or a deterministic SHA-256 key derivation."""
    configured = (getattr(settings, "CNIC_ENCRYPTION_KEY", "") or "").strip()
    if configured:
        return Fernet(configured.encode("utf-8"))
    seed = f"{settings.SECRET_KEY}:{settings.CNIC_HMAC_SECRET}".encode()
    derived = base64.urlsafe_b64encode(hashlib.sha256(seed).digest())
    return Fernet(derived)


def encrypt_cnic(normalized_cnic: str) -> str:
    """Encrypt a normalized 13-digit CNIC for secure at-rest storage."""
    return _get_cnic_fernet().encrypt(normalized_cnic.encode("utf-8")).decode("utf-8")


def decrypt_cnic(encrypted_cnic: str) -> str:
    """Decrypt a stored CNIC ciphertext (restricted to privileged internal operations)."""
    return _get_cnic_fernet().decrypt(encrypted_cnic.encode("utf-8")).decode("utf-8")


def get_pre_voting_tactile_navigation_hints() -> list[dict[str, Any]]:
    """Return standardized ADR-022 5-zone corner/center tactile keymap cues in English + Urdu."""
    return [
        {
            "action": "APPROVE_OR_SCAN",
            "key_zone": "BIG_CENTER",
            "keys": ["Space", "Enter"],
            "tts_prompt_en": "Press the big center Spacebar button to start fingerprint verification or confirm.",
            "tts_prompt_ur": "فنگر پرنٹ تصدیق شروع کرنے یا منظوری کے لیے درمیان والا بڑا اسپیس بار بٹن دبائیں۔",
        },
        {
            "action": "BACK_OR_CANCEL",
            "key_zone": "TOP_LEFT",
            "keys": ["Escape"],
            "tts_prompt_en": "Press the top-left corner Escape button to go back or cancel.",
            "tts_prompt_ur": "واپس جانے یا منسوخ کرنے کے لیے اوپر بائیں کونے کا ایسکیپ بٹن دبائیں۔",
        },
        {
            "action": "FORWARD_OR_NEXT",
            "key_zone": "TOP_RIGHT",
            "keys": ["Backspace", "PageDown"],
            "tts_prompt_en": "Press the top-right corner button to move forward to the next step.",
            "tts_prompt_ur": "اگلے مرحلے پر جانے کے لیے اوپر دائیں کونے کا بٹن دبائیں۔",
        },
        {
            "action": "SCROLL_OPTIONS",
            "key_zone": "BOTTOM_RIGHT",
            "keys": ["ArrowDown", "ArrowUp", "ArrowRight", "ArrowLeft"],
            "tts_prompt_en": "Press the bottom-right corner arrow buttons to scroll through choices.",
            "tts_prompt_ur": "اختیارات میں آگے پیچھے جانے کے لیے نیچے دائیں کونے کے ایرو بٹن دبائیں۔",
        },
        {
            "action": "REPEAT_AND_HELP",
            "key_zone": "HELPER_KEYS",
            "keys": ["KeyR", "F1"],
            "tts_prompt_en": "Press R to repeat instructions, or F1 or say madad or chatbot for help.",
            "tts_prompt_ur": "ہدایات دوبارہ سننے کے لیے R دبائیں، یا مدد کے لیے F1 دبائیں یا مدد بولیں۔",
        },
    ]
