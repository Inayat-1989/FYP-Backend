import json
import os
import tempfile
import urllib.error
import urllib.request
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any

from django.conf import settings
from rest_framework import status

from core.exceptions import DomainError

MAX_STT_AUDIO_BYTES = 5 * 1024 * 1024


def get_ai_stt_provider() -> str:
    raw = getattr(settings, "AI_STT_PROVIDER", None) or os.environ.get("AI_STT_PROVIDER", "none")
    return (raw or "none").strip().lower()


def is_backend_stt_enabled() -> bool:
    provider = get_ai_stt_provider()
    if provider == "openai_whisper":
        return bool(getattr(settings, "OPENAI_API_KEY", None) or os.environ.get("OPENAI_API_KEY", ""))
    return provider == "faster_whisper"


@lru_cache(maxsize=1)
def _load_faster_whisper_model():
    from faster_whisper import WhisperModel  # noqa: PLC0415

    model_name = getattr(settings, "FASTER_WHISPER_MODEL", "base") or "base"
    return WhisperModel(model_name, device="cpu", compute_type="int8")


def _transcribe_openai_whisper(*, audio_bytes: bytes, filename: str, language: str) -> str:
    api_key = getattr(settings, "OPENAI_API_KEY", None) or os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        raise DomainError(
            detail="OPENAI_API_KEY is not configured for OpenAI Whisper transcription.",
            code="STT_NOT_CONFIGURED",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    boundary = f"----EvotingSttBoundary{uuid.uuid4().hex}"
    parts: list[bytes] = []

    def _add_field(name: str, value: str) -> None:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode(),
        )

    _add_field("model", "whisper-1")
    _add_field("language", "ur" if language == "ur" else "en")
    safe_name = filename or "audio.webm"
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode(),
    )
    parts.append(audio_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    body = b"".join(parts)

    req = urllib.request.Request(
        "https://api.openai.com/v1/audio/transcriptions",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310
            data = json.loads(resp.read().decode("utf-8"))
            return str(data.get("text", "")).strip()
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        raise DomainError(
            detail=f"OpenAI Whisper transcription failed: {exc}",
            code="STT_PROVIDER_UNAVAILABLE",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from exc


def transcribe_audio_bytes(*, audio_bytes: bytes, filename: str, language: str = "ur") -> dict[str, Any]:
    """Optional backend STT transcription (strictly in-memory, zero persistence; ADR-012 / EVOT-88)."""
    if not audio_bytes:
        raise DomainError(
            detail="Audio payload is empty.",
            code="EMPTY_AUDIO",
            accessible_message="No speech audio was received. Please try speaking again.",
            details={
                "accessible_message_en": "No speech audio was received. Please try speaking again.",
                "accessible_message_ur": "آواز کی ریکارڈنگ موصول نہیں ہوئی۔ براہ کرم دوبارہ بولیں۔",
            },
        )
    if len(audio_bytes) > MAX_STT_AUDIO_BYTES:
        raise DomainError(
            detail="Audio clip exceeds maximum 5 MB limit.",
            code="AUDIO_TOO_LARGE",
            accessible_message="The voice recording was too long. Please speak a shorter command.",
            details={
                "accessible_message_en": "The voice recording was too long. Please speak a shorter command.",
                "accessible_message_ur": "آواز کا پیغام بہت لمبا تھا۔ براہ کرم مختصر ہدایت بولیں۔",
            },
        )

    provider = get_ai_stt_provider()
    if provider == "none":
        raise DomainError(
            detail="Backend STT provider is disabled (AI_STT_PROVIDER=none). Use browser Web Speech API.",
            code="STT_NOT_CONFIGURED",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            accessible_message="Server voice transcription is not enabled; browser voice recognition is active.",
            details={
                "accessible_message_en": (
                    "Server voice transcription is not enabled; browser voice recognition is active."
                ),
                "accessible_message_ur": "سرور کی آواز شناخت فعال نہیں ہے؛ براؤزر کی آواز شناخت کام کر رہی ہے۔",
            },
        )

    if provider == "openai_whisper":
        transcript = _transcribe_openai_whisper(audio_bytes=audio_bytes, filename=filename, language=language)
        return {"transcript": transcript, "language": language, "provider": "openai_whisper"}

    if provider == "faster_whisper":
        try:
            model = _load_faster_whisper_model()
        except ImportError as exc:
            raise DomainError(
                detail="faster-whisper is not installed in this container.",
                code="STT_DEPENDENCY_MISSING",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            ) from exc

        suffix = Path(filename or "audio.webm").suffix or ".webm"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
            tmp.write(audio_bytes)
            tmp.flush()
            segments, _ = model.transcribe(tmp.name, language="ur" if language == "ur" else "en")
            transcript = " ".join(seg.text.strip() for seg in segments).strip()
        return {"transcript": transcript, "language": language, "provider": "faster_whisper"}

    raise DomainError(
        detail=f"Unknown AI_STT_PROVIDER '{provider}'.",
        code="INVALID_STT_PROVIDER",
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )
