import asyncio
import contextlib
import hashlib
import logging
import re
import socket
import threading
import time
from pathlib import Path

import aiohttp
import edge_tts
from django.conf import settings
from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import (
    BlockDeletePermission,
    IsElectionManagerOrAbove,
    IsViewerOrAbove,
    ReadOnlyForViewerPermission,
)
from audit.services import record_audit_event
from core.enums import AdminRole, AuthMethod
from core.exceptions import DomainError
from core.mixins import NonDeletableViewSetMixin, get_client_ip, get_user_agent
from core.throttling import VoterAuthThrottle, VoterTtsThrottle
from elections.selectors import get_active_open_election
from governance.models import ApprovalRequestType
from governance.serializers import (
    ChangeApprovalRequestSerializer,
    PendingApprovalAcceptedSerializer,
    SoftDeleteReasonSerializer,
)
from governance.services import (
    assert_citizen_soft_deletable,
    assert_master_record_not_frozen,
    soft_delete_governed_record,
    submit_approval_request,
)
from voters.selectors import (
    get_biometric_credentials_queryset,
    get_block_serial_assignments_queryset,
    get_citizens_queryset,
    get_election_voters_queryset,
    get_voters_summary,
)
from voters.serializers import (
    BiometricCredentialRevokeRequestSerializer,
    BiometricCredentialSerializer,
    BiometricRegisterOptionsRequestSerializer,
    BiometricRegisterOptionsResponseSerializer,
    BiometricRegisterVerifyRequestSerializer,
    BlockSerialAssignmentSerializer,
    ElectionVoterSerializer,
    NadraCitizenCreateSerializer,
    NadraCitizenSerializer,
    NadraCitizenUpdateSerializer,
    PreVotingGuidanceResponseSerializer,
    VoterAuthOptionsRequestSerializer,
    VoterAuthOptionsResponseSerializer,
    VoterAuthVerifyRequestSerializer,
    VoterAuthVerifyResponseSerializer,
    VoterSessionMeResponseSerializer,
    VotersSummarySerializer,
    VoterTtsRequestSerializer,
)
from voters.services import (
    complete_biometric_registration,
    create_biometric_registration_challenge,
    create_or_update_nadra_citizen,
    create_voter_auth_challenge,
    update_nadra_citizen,
    verify_voter_auth_and_issue_session,
)
from voters.utils import get_pre_voting_tactile_navigation_hints
from voting.authentication import VoterSessionAuthentication
from voting.models import VoterSession

logger = logging.getLogger("evoting.tts")

DEFAULT_TTS_VOICES = {
    "ur": "ur-PK-UzmaNeural",
    "en": "en-GB-SoniaNeural",
}
TTS_ATTEMPT_TIMEOUT_SECONDS = 15.0
TTS_RETRY_DELAYS = (0.0, 0.25, 0.6)
TTS_HEDGE_DELAY_SECONDS = 1.2
TTS_MAX_SINGLE_CHUNK_CHARS = 200
_TTS_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?۔؟])\s+")

# Limit concurrent upstream Edge TTS connections and deduplicate identical in-flight clips
# so we NEVER hammer the endpoint or fall back to a second/third voice.
_EDGE_TTS_SEMAPHORE = threading.Semaphore(4)
_TTS_LOCK_GUARD = threading.Lock()
_TTS_PRUNE_LOCK = threading.Lock()
_TTS_DIGEST_LOCKS: dict[str, threading.Lock] = {}


def _resolve_tts_voice(lang: str) -> str:
    return getattr(
        settings,
        "TTS_URDU_VOICE" if lang == "ur" else "TTS_ENGLISH_VOICE",
        DEFAULT_TTS_VOICES.get(lang, "ur-PK-UzmaNeural"),
    )


def _get_tts_digest_lock(digest_key: str) -> threading.Lock:
    with _TTS_LOCK_GUARD:
        lock = _TTS_DIGEST_LOCKS.get(digest_key)
        if lock is None:
            max_locks = max(int(getattr(settings, "TTS_CACHE_MAX_FILES", 500)) * 2, 100)
            if len(_TTS_DIGEST_LOCKS) >= max_locks:
                stale_keys = [k for k, v in _TTS_DIGEST_LOCKS.items() if not v.locked()]
                for stale_key in stale_keys[: max(len(stale_keys) // 2, 1)]:
                    _TTS_DIGEST_LOCKS.pop(stale_key, None)
            lock = threading.Lock()
            _TTS_DIGEST_LOCKS[digest_key] = lock
        return lock


def _prune_tts_cache_if_needed(cache_dir: Path) -> None:
    """Keep at most TTS_CACHE_MAX_FILES newest .mp3 files by mtime so disk cache stays bounded."""
    max_files = int(getattr(settings, "TTS_CACHE_MAX_FILES", 500))
    if max_files <= 0:
        return
    with _TTS_PRUNE_LOCK:
        mp3_files = list(cache_dir.glob("*.mp3"))
        if len(mp3_files) <= max_files:
            return
        entries: list[tuple[float, Path]] = []
        for path in mp3_files:
            with contextlib.suppress(OSError):
                entries.append((path.stat().st_mtime, path))
        if len(entries) <= max_files:
            return
        entries.sort(key=lambda item: item[0])
        excess = len(entries) - max_files
        for _, old_path in entries[:excess]:
            with contextlib.suppress(OSError):
                old_path.unlink(missing_ok=True)


async def _synthesize_edge_tts_single(
    *,
    text: str,
    voice: str,
    rate: str,
    connector: aiohttp.TCPConnector,
) -> bytes:
    communicate = edge_tts.Communicate(
        text=text,
        voice=voice,
        rate=rate,
        connector=connector,
        connect_timeout=5,
        receive_timeout=10,
        max_retries=0,
    )
    chunks = [
        chunk["data"]
        async for chunk in communicate.stream()
        if chunk.get("type") == "audio" and chunk.get("data")
    ]
    audio_bytes = b"".join(chunks)
    if not audio_bytes:
        raise RuntimeError("Edge neural TTS returned empty audio stream.")
    return audio_bytes


def _split_tts_sentences(text: str, max_chars: int = TTS_MAX_SINGLE_CHUNK_CHARS) -> list[str]:
    """Split long multi-sentence text into <=max_chars chunks so Edge TTS avoids 1006 drops on long Urdu."""
    cleaned = text.strip()
    if len(cleaned) <= max_chars:
        return [cleaned]
    sentences = [s.strip() for s in _TTS_SENTENCE_SPLIT_RE.split(cleaned) if s.strip()]
    if len(sentences) <= 1:
        return [cleaned]
    chunks: list[str] = []
    buf = ""
    for sentence in sentences:
        candidate = f"{buf} {sentence}".strip() if buf else sentence
        if buf and len(candidate) > max_chars:
            chunks.append(buf)
            buf = sentence
        else:
            buf = candidate
    if buf:
        chunks.append(buf)
    return chunks


async def _synthesize_edge_tts_hedged_chunk(
    *,
    text: str,
    voice: str,
    rate: str,
    connector: aiohttp.TCPConnector,
) -> bytes:
    created_tasks: list[asyncio.Task[bytes]] = []
    try:
        primary = asyncio.create_task(
            _synthesize_edge_tts_single(text=text, voice=voice, rate=rate, connector=connector),
        )
        created_tasks.append(primary)
        done, _ = await asyncio.wait({primary}, timeout=TTS_HEDGE_DELAY_SECONDS)
        if done:
            exc = primary.exception()
            if exc is None:
                return primary.result()
            return await _synthesize_edge_tts_single(text=text, voice=voice, rate=rate, connector=connector)

        backup = asyncio.create_task(
            _synthesize_edge_tts_single(text=text, voice=voice, rate=rate, connector=connector),
        )
        created_tasks.append(backup)
        pending: set[asyncio.Task[bytes]] = {primary, backup}
        last_exc: BaseException | None = None
        while pending:
            completed, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in completed:
                exc = task.exception()
                if exc is None:
                    return task.result()
                last_exc = exc
        if isinstance(last_exc, Exception):
            raise last_exc
        raise RuntimeError("Edge neural TTS hedged synthesis failed.")
    finally:
        for task in created_tasks:
            if not task.done():
                task.cancel()
        if created_tasks:
            await asyncio.gather(*created_tasks, return_exceptions=True)


async def _synthesize_edge_tts_bytes(*, text: str, voice: str, rate: str) -> bytes:
    """Synthesize via IPv4-only Edge TTS with sentence chunking and staggered 2-way hedging."""
    connector = aiohttp.TCPConnector(family=socket.AF_INET, limit=6)
    try:
        chunks = _split_tts_sentences(text)
        parts = [
            await _synthesize_edge_tts_hedged_chunk(
                text=chunk,
                voice=voice,
                rate=rate,
                connector=connector,
            )
            for chunk in chunks
        ]
        return b"".join(parts)
    finally:
        await connector.close()


def synthesize_or_load_tts_mp3(*, text: str, lang: str) -> bytes:
    """Return disk-cached MP3 bytes locked strictly to ONE unique neural voice per language."""
    cleaned = text.strip()
    voice = _resolve_tts_voice(lang)
    rate = "+0%"

    cache_dir = Path(settings.MEDIA_ROOT) / "tts_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    # v3 cache namespace isolates strict single-voice neural clips from any legacy fallback files.
    digest = hashlib.sha256(f"v3:{voice}:{rate}:{cleaned}".encode()).hexdigest()[:32]
    cache_file = cache_dir / f"{lang}_{digest}.mp3"

    if cache_file.exists():
        return cache_file.read_bytes()

    digest_lock = _get_tts_digest_lock(f"{lang}_{digest}")
    with digest_lock:
        if cache_file.exists():
            return cache_file.read_bytes()

        audio_bytes: bytes | None = None
        last_exc: Exception | None = None
        for attempt, delay in enumerate(TTS_RETRY_DELAYS, start=1):
            if delay > 0:
                time.sleep(delay)
            try:
                with _EDGE_TTS_SEMAPHORE:
                    audio_bytes = asyncio.run(
                        asyncio.wait_for(
                            _synthesize_edge_tts_bytes(text=cleaned, voice=voice, rate=rate),
                            timeout=TTS_ATTEMPT_TIMEOUT_SECONDS,
                        ),
                    )
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                logger.warning(
                    "Single-voice neural TTS attempt %d/%d failed for %s: %s: %s",
                    attempt,
                    len(TTS_RETRY_DELAYS),
                    voice,
                    type(exc).__name__,
                    exc,
                )

        if audio_bytes is None:
            raise DomainError(
                detail=f"Voice synthesis temporarily unavailable for {voice}: {type(last_exc).__name__}: {last_exc}",
                code="TTS_SYNTHESIS_UNAVAILABLE",
                accessible_message="Voice audio is temporarily busy. Please try again in a moment.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                details={
                    "accessible_message_en": "Voice audio is temporarily busy. Please try again in a moment.",
                    "accessible_message_ur": "آواز کا نظام عارضی طور پر مصروف ہے۔ براہ کرم لمحے بعد دوبارہ کوشش کریں۔",
                },
            ) from last_exc

        tmp_file = cache_file.with_suffix(".tmp")
        tmp_file.write_bytes(audio_bytes)
        tmp_file.replace(cache_file)
        _prune_tts_cache_if_needed(cache_dir)
        return audio_bytes


class PreVotingGuidanceView(APIView):
    """Accessible pre-voting guidance returning bilingual 3-part TTS scripts and ADR-022 tactile hints."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    @extend_schema(
        tags=["Voter Biometric Auth"],
        summary="Get guided pre-voting bilingual TTS & tactile navigation hints",
        responses={200: PreVotingGuidanceResponseSerializer},
    )
    def get(self, request: Request) -> Response:
        open_election = get_active_open_election()
        if open_election is not None:
            welcome_en = (
                f"Voter Sign In screen for {open_election.title}. "
                "Please enter your 13-digit CNIC number and press Enter to verify with your fingerprint. "
                "Press Tab to switch to Urdu, R to repeat, or Escape to clear."
            )
            welcome_ur = (
                f"السلام علیکم! قومی ای ووٹنگ سسٹم، {open_election.title_ur or open_election.title} میں خوش آمدید۔ "
                "براہ کرم اپنا تیرہ ہندسوں کا شناختی کارڈ نمبر درج کریں اور انٹر بٹن دبائیں "
                "تاکہ آپ کے فنگر پرنٹ کی تصدیق کی جا سکے۔ "
                "انگریزی زبان کے لیے ٹیب، دوبارہ سننے کے لیے آر، اور نمبر مٹانے کے لیے اسکیپ بٹن دبائیں۔"
            )
        else:
            welcome_en = (
                "Voter Sign In screen. No election is currently open for voting. "
                "Please wait for the polling officer. Press Tab for Urdu or R to repeat."
            )
            welcome_ur = (
                "السلام علیکم! اس وقت کوئی الیکشن ووٹنگ کے لیے کھلا نہیں ہے۔ "
                "براہ کرم پولنگ افسر کا انتظار کریں۔ انگریزی زبان کے لیے ٹیب یا دوبارہ سننے کے لیے آر بٹن دبائیں۔"
            )

        payload = {
            "has_open_election": open_election is not None,
            "election_code": open_election.code if open_election else None,
            "election_title": open_election.title if open_election else None,
            "election_title_ur": open_election.title_ur if open_election else None,
            "tts_welcome_en": welcome_en,
            "tts_welcome_ur": welcome_ur,
            "supported_auth_methods": list(AuthMethod.values),
            "navigation_hints": get_pre_voting_tactile_navigation_hints(),
        }
        return Response(PreVotingGuidanceResponseSerializer(payload).data, status=status.HTTP_200_OK)


class VoterTtsAudioView(APIView):
    """Synthesize and disk-cache native Urdu (ur) / English (en) MP3 voice prompts for the booth."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [VoterTtsThrottle]

    @extend_schema(
        tags=["Voter Biometric Auth"],
        summary="Synthesize native Urdu or English MP3 voice guidance (disk-cached)",
        request=VoterTtsRequestSerializer,
        responses={200: OpenApiTypes.BINARY},
    )
    def post(self, request: Request) -> HttpResponse:
        serializer = VoterTtsRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        lang = serializer.validated_data["lang"]
        voice = _resolve_tts_voice(lang)
        audio_bytes = synthesize_or_load_tts_mp3(
            text=serializer.validated_data["text"],
            lang=lang,
        )
        response = HttpResponse(audio_bytes, content_type="audio/mpeg")
        response["Cache-Control"] = "public, max-age=86400"
        response["X-TTS-Voice"] = voice
        return response


class BiometricRegistrationOptionsView(APIView):
    """Admin/operator endpoint initiating WebAuthn fingerprint enrollment for a NadraCitizen (US-009)."""

    permission_classes = [IsElectionManagerOrAbove]

    @extend_schema(
        tags=["Voter Biometric Auth"],
        summary="Generate WebAuthn fingerprint enrollment challenge for a NadraCitizen",
        request=BiometricRegisterOptionsRequestSerializer,
        responses={200: BiometricRegisterOptionsResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = BiometricRegisterOptionsRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = create_biometric_registration_challenge(
            citizen=serializer.validated_data["citizen"],
            actor=request.user,
            ip_address=get_client_ip(request),
        )
        return Response(BiometricRegisterOptionsResponseSerializer(payload).data, status=status.HTTP_200_OK)


class BiometricRegistrationVerifyView(APIView):
    """Admin/operator endpoint verifying WebAuthn attestation and binding credential to NadraCitizen."""

    permission_classes = [IsElectionManagerOrAbove]

    @extend_schema(
        tags=["Voter Biometric Auth"],
        summary="Verify WebAuthn registration attestation and save BiometricCredential",
        request=BiometricRegisterVerifyRequestSerializer,
        responses={201: BiometricCredentialSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = BiometricRegisterVerifyRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        credential = complete_biometric_registration(
            challenge_token=serializer.validated_data["challenge_token"],
            credential_payload=serializer.validated_data["credential"],
            provider=serializer.validated_data["biometric_provider"],
            device_label=serializer.validated_data["device_label"],
            actor=request.user,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(BiometricCredentialSerializer(credential).data, status=status.HTTP_201_CREATED)


class VoterAuthOptionsView(APIView):
    """Initiate Fingerprint-First (discoverable) or CNIC-First WebAuthn voter verification (US-010)."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [VoterAuthThrottle]

    @extend_schema(
        tags=["Voter Biometric Auth"],
        summary="Start dual voter authentication (Fingerprint-First or CNIC-First)",
        request=VoterAuthOptionsRequestSerializer,
        responses={200: VoterAuthOptionsResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = VoterAuthOptionsRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = create_voter_auth_challenge(
            auth_method=serializer.validated_data["auth_method"],
            raw_cnic=serializer.validated_data["cnic"],
            ip_address=get_client_ip(request),
        )
        return Response(VoterAuthOptionsResponseSerializer(payload).data, status=status.HTTP_200_OK)


class VoterAuthVerifyView(APIView):
    """Verify WebAuthn fingerprint assertion, materialize Voter, and issue timed VoterSession (US-010/011)."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [VoterAuthThrottle]

    @extend_schema(
        tags=["Voter Biometric Auth"],
        summary="Verify biometric assertion and issue timed VoterSession",
        request=VoterAuthVerifyRequestSerializer,
        responses={200: VoterAuthVerifyResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = VoterAuthVerifyRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        session, raw_token = verify_voter_auth_and_issue_session(
            challenge_token=serializer.validated_data["challenge_token"],
            credential_payload=serializer.validated_data["credential"],
            provider=serializer.validated_data["biometric_provider"],
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        response_data = {
            "access_token": raw_token,
            "token_type": "Bearer",
            "session": session,
            "voter": session.voter,
            "navigation_hints": get_pre_voting_tactile_navigation_hints(),
        }
        response = Response(VoterAuthVerifyResponseSerializer(response_data).data, status=status.HTTP_200_OK)
        cookie_name = getattr(settings, "VOTER_SESSION_COOKIE_NAME", "evoting_voter_session")
        max_age = getattr(settings, "VOTER_SESSION_MAX_MINUTES", 10) * 60
        response.set_cookie(
            key=cookie_name,
            value=raw_token,
            max_age=max_age,
            httponly=True,
            secure=not settings.DEBUG,
            samesite="Lax",
        )
        return response


class VoterSessionMeView(APIView):
    """Return active timed voter session, NA/PA constituencies, polling assignment & tactile cues."""

    authentication_classes = [VoterSessionAuthentication]
    permission_classes = [permissions.AllowAny]

    @extend_schema(
        tags=["Voter Biometric Auth"],
        summary="Get authenticated voter booth profile and remaining session time",
        responses={200: VoterSessionMeResponseSerializer},
    )
    def get(self, request: Request) -> Response:
        session: VoterSession = request.auth
        payload = {
            "session": session,
            "voter": session.voter,
            "navigation_hints": get_pre_voting_tactile_navigation_hints(),
        }
        return Response(VoterSessionMeResponseSerializer(payload).data, status=status.HTTP_200_OK)


class VoterSessionLogoutView(APIView):
    """Immediately revoke the active timed voter booth session (US-011)."""

    authentication_classes = [VoterSessionAuthentication]
    permission_classes = [permissions.AllowAny]

    @extend_schema(
        tags=["Voter Biometric Auth"],
        summary="Logout and revoke active timed voter session",
        request=None,
        responses={200: dict},
    )
    def post(self, request: Request) -> Response:
        session: VoterSession = request.auth
        session.revoke(reason="Voter initiated booth logout.")
        record_audit_event(
            action="VOTER_SESSION_LOGOUT",
            resource_type="VoterSession",
            resource_id=str(session.id),
            reason="Voter logged out from voting booth.",
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        response = Response({"detail": "Voter session closed safely."}, status=status.HTTP_200_OK)
        cookie_name = getattr(settings, "VOTER_SESSION_COOKIE_NAME", "evoting_voter_session")
        response.delete_cookie(cookie_name)
        return response


class VotersSummaryView(APIView):
    """Server-aggregated citizen, biometric enrollment & election-voter KPIs for Admin Portal (ADR-023)."""

    permission_classes = [IsViewerOrAbove]

    @extend_schema(
        tags=["NADRA Citizens & Voters"],
        summary="Get aggregated citizen and voter KPIs",
        responses={200: VotersSummarySerializer},
    )
    def get(self, request: Request) -> Response:
        return Response(VotersSummarySerializer(get_voters_summary()).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(tags=["NADRA Citizens & Voters"], summary="List NADRA citizens (paginated, searchable)"),
    retrieve=extend_schema(tags=["NADRA Citizens & Voters"], summary="Retrieve a NADRA citizen"),
)
class NadraCitizenViewSet(NonDeletableViewSetMixin, viewsets.ModelViewSet):
    """Admin Explorer & management for NadraCitizen records (DELETE strictly blocked -> 405)."""

    serializer_class = NadraCitizenSerializer
    permission_classes = [ReadOnlyForViewerPermission, BlockDeletePermission]
    filterset_fields = ["civil_status", "is_disabled", "is_deceased", "province", "city", "block_code"]
    search_fields = ["full_name", "full_name_ur", "city", "province", "block_code__code"]
    ordering_fields = ["full_name", "serial_number", "created_at"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    protected_resource_name = "NadraCitizen"

    def get_queryset(self):
        return get_citizens_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return NadraCitizenCreateSerializer
        if self.action == "partial_update":
            return NadraCitizenUpdateSerializer
        return NadraCitizenSerializer

    @extend_schema(
        tags=["NADRA Citizens & Voters"],
        summary="Register a NADRA citizen (Maker-Checker: ELECTION_MANAGER submits for SUPER_ADMIN approval)",
        request=NadraCitizenCreateSerializer,
        responses={201: NadraCitizenSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = NadraCitizenCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if request.user.role == AdminRole.ELECTION_MANAGER:
            approval_req = submit_approval_request(
                actor=request.user,
                request_type=ApprovalRequestType.CITIZEN_CREATE,
                target_model="NadraCitizen",
                target_label=f"New Citizen: {serializer.validated_data.get('full_name', '')}",
                proposed_payload=dict(serializer.validated_data),
                reason=f"Register new NADRA citizen '{serializer.validated_data.get('full_name', '')}'.",
                ip_address=get_client_ip(request),
                user_agent=get_user_agent(request),
            )
            return Response(
                {
                    "pending_approval": True,
                    "message": "New citizen registration submitted to Super Admin Approval Queue.",
                    "approval_request": ChangeApprovalRequestSerializer(approval_req).data,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        citizen, _ = create_or_update_nadra_citizen(
            actor=request.user,
            validated_data=dict(serializer.validated_data),
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(NadraCitizenSerializer(citizen).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["NADRA Citizens & Voters"],
        summary="Update a NADRA citizen (Maker-Checker for Managers; identity frozen when sealed)",
        request=NadraCitizenUpdateSerializer,
        responses={200: NadraCitizenSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    def partial_update(self, request: Request, *args, **kwargs) -> Response:
        citizen = self.get_object()
        serializer = NadraCitizenUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)

        # Freeze electoral identity fields (block_code, serial_number, granting disability eligibility) once sealed
        identity_fields = {"block_code", "serial_number", "is_disabled", "full_name", "full_name_ur"}
        if any(f in data for f in identity_fields):
            assert_master_record_not_frozen(citizen, action_label="modify electoral identity of")

        if request.user.role == AdminRole.ELECTION_MANAGER:
            approval_req = submit_approval_request(
                actor=request.user,
                request_type=ApprovalRequestType.CITIZEN_UPDATE,
                target_model="NadraCitizen",
                target_id=str(citizen.id),
                target_label=f"{citizen.full_name} ({citizen.masked_cnic})",
                proposed_payload=data,
                before_snapshot={
                    "full_name": citizen.full_name,
                    "civil_status": citizen.civil_status,
                    "is_disabled": citizen.is_disabled,
                    "is_deceased": citizen.is_deceased,
                    "serial_number": citizen.serial_number,
                },
                reason=f"Update NADRA citizen '{citizen.full_name}'.",
                ip_address=get_client_ip(request),
                user_agent=get_user_agent(request),
            )
            return Response(
                {
                    "pending_approval": True,
                    "message": f"Citizen update for '{citizen.full_name}' submitted to Super Admin Approval Queue.",
                    "approval_request": ChangeApprovalRequestSerializer(approval_req).data,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        updated = update_nadra_citizen(
            actor=request.user,
            citizen=citizen,
            validated_data=data,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(NadraCitizenSerializer(updated).data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["NADRA Citizens & Voters"],
        summary="Traceable soft-delete for unlinked NADRA citizen (blocked if ever materialized as Voter or sealed)",
        request=SoftDeleteReasonSerializer,
        responses={200: NadraCitizenSerializer, 202: PendingApprovalAcceptedSerializer},
    )
    @action(detail=True, methods=["post"], url_path="soft-delete", permission_classes=[IsElectionManagerOrAbove])
    def soft_delete_action(self, request: Request, pk=None) -> Response:
        citizen = self.get_object()
        serializer = SoftDeleteReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data["reason"]
        assert_citizen_soft_deletable(citizen)

        if request.user.role == AdminRole.ELECTION_MANAGER:
            approval_req = submit_approval_request(
                actor=request.user,
                request_type=ApprovalRequestType.CITIZEN_SOFT_DELETE,
                target_model="NadraCitizen",
                target_id=str(citizen.id),
                target_label=f"{citizen.full_name} ({citizen.masked_cnic})",
                proposed_payload={"is_deleted": True},
                before_snapshot={"full_name": citizen.full_name, "masked_cnic": citizen.masked_cnic},
                reason=reason,
                ip_address=get_client_ip(request),
                user_agent=get_user_agent(request),
            )
            return Response(
                {
                    "pending_approval": True,
                    "message": f"Soft-delete for '{citizen.full_name}' submitted to Super Admin Approval Queue.",
                    "approval_request": ChangeApprovalRequestSerializer(approval_req).data,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        soft_delete_governed_record(
            instance=citizen,
            actor=request.user,
            reason=reason,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
        )
        return Response(NadraCitizenSerializer(citizen).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(tags=["NADRA Citizens & Voters"], summary="List materialized per-election voters"),
    retrieve=extend_schema(tags=["NADRA Citizens & Voters"], summary="Retrieve a per-election voter"),
)
class ElectionVoterViewSet(NonDeletableViewSetMixin, viewsets.ReadOnlyModelViewSet):
    """Read-only Admin Explorer for per-election materialized Voter rows (DELETE blocked -> 405)."""

    serializer_class = ElectionVoterSerializer
    permission_classes = [IsViewerOrAbove, BlockDeletePermission]
    filterset_fields = ["election", "voter_status", "na_election_constituency", "pa_election_constituency"]
    search_fields = ["election__code", "citizen__full_name", "citizen__full_name_ur"]
    ordering_fields = ["created_at", "election__code"]
    http_method_names = ["get", "delete", "head", "options"]
    protected_resource_name = "Voter"

    def get_queryset(self):
        return get_election_voters_queryset()


@extend_schema_view(
    list=extend_schema(tags=["NADRA Citizens & Voters"], summary="List enrolled WebAuthn biometric credentials"),
    retrieve=extend_schema(tags=["NADRA Citizens & Voters"], summary="Retrieve a biometric credential"),
)
class BiometricCredentialViewSet(NonDeletableViewSetMixin, viewsets.ReadOnlyModelViewSet):
    """Admin inspection & safe revocation of BiometricCredential rows (DELETE blocked -> 405)."""

    serializer_class = BiometricCredentialSerializer
    permission_classes = [IsViewerOrAbove, BlockDeletePermission]
    filterset_fields = ["citizen", "biometric_provider"]
    search_fields = ["citizen__full_name", "device_label"]
    ordering_fields = ["created_at", "last_used_at"]
    http_method_names = ["get", "post", "delete", "head", "options"]
    protected_resource_name = "BiometricCredential"

    def get_queryset(self):
        return get_biometric_credentials_queryset()

    @extend_schema(
        tags=["NADRA Citizens & Voters"],
        summary="Revoke a compromised or replaced biometric credential",
        request=BiometricCredentialRevokeRequestSerializer,
        responses={200: BiometricCredentialSerializer},
    )
    @action(detail=True, methods=["post"], url_path="revoke", permission_classes=[IsElectionManagerOrAbove])
    def revoke(self, request: Request, pk=None) -> Response:
        credential = self.get_object()
        serializer = BiometricCredentialRevokeRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = (serializer.validated_data.get("reason") or "").strip()
        credential.revoke(actor=request.user, reason=reason)
        audit_reason = reason or f"Revoked biometric credential for '{credential.citizen.full_name}'."
        record_audit_event(
            action="BIOMETRIC_CREDENTIAL_REVOKED",
            resource_type="BiometricCredential",
            resource_id=str(credential.id),
            actor=request.user,
            reason=audit_reason,
            ip_address=get_client_ip(request),
            user_agent=get_user_agent(request),
            metadata={"revocation_reason": reason} if reason else None,
        )
        return Response(BiometricCredentialSerializer(credential).data, status=status.HTTP_200_OK)


@extend_schema_view(
    list=extend_schema(
        tags=["NADRA Citizens & Voters"],
        summary="List per-block assigned serial numbers (fast composite lookup; EVOT-90)",
    ),
    retrieve=extend_schema(
        tags=["NADRA Citizens & Voters"],
        summary="Retrieve a per-block serial assignment record",
    ),
)
class BlockSerialAssignmentViewSet(NonDeletableViewSetMixin, viewsets.ReadOnlyModelViewSet):
    """Read-only Admin explorer for per-block unique serial number assignments (DELETE blocked -> 405)."""

    serializer_class = BlockSerialAssignmentSerializer
    permission_classes = [IsViewerOrAbove, BlockDeletePermission]
    filterset_fields = ["block_code", "serial_number", "citizen"]
    search_fields = ["block_code__code", "citizen__full_name", "citizen__full_name_ur"]
    ordering_fields = ["block_code__code", "serial_number", "created_at"]
    http_method_names = ["get", "delete", "head", "options"]
    protected_resource_name = "BlockSerialAssignment"

    def get_queryset(self):
        return get_block_serial_assignments_queryset()
