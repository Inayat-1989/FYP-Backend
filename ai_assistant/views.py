from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from ai_assistant.brain import (
    answer_scoped_voting_question,
    get_active_llm_provider,
    get_ai_brain_provider,
    get_fallback_llm_provider,
    interpret_voter_utterance,
    route_voter_utterance,
)
from ai_assistant.serializers import (
    AiAssistantRequestSerializer,
    AiAssistantResponseSerializer,
    AiHealthResponseSerializer,
    AiInterpretRequestSerializer,
    AiInterpretResponseSerializer,
    AiSttTranscribeRequestSerializer,
    AiSttTranscribeResponseSerializer,
    AiUnifiedRouteRequestSerializer,
    AiUnifiedRouteResponseSerializer,
)
from ai_assistant.stt import get_ai_stt_provider, is_backend_stt_enabled, transcribe_audio_bytes
from core.throttling import AiAssistantThrottle


class AiHealthView(APIView):
    """Health & configuration telemetry for the constrained bilingual AI Voice Brain."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    @extend_schema(
        tags=["AI Voice Brain & Assistant (ADR-021)"],
        summary="Get AI Brain health, LLM/STT providers, and privacy configuration",
        responses={200: AiHealthResponseSerializer},
    )
    def get(self, request: Request) -> Response:
        payload = {
            "status": "ok",
            "brain_provider": get_ai_brain_provider(),
            "llm_provider": get_active_llm_provider(),
            "llm_fallback_provider": get_fallback_llm_provider(),
            "stt_provider": get_ai_stt_provider(),
            "stt_enabled": is_backend_stt_enabled(),
            "fast_path_enabled": True,
            "ballot_transcript_logging": False,
            "supported_languages": ["ur", "en"],
        }
        return Response(AiHealthResponseSerializer(payload).data, status=status.HTTP_200_OK)


class AiUnifiedRouteView(APIView):
    """Unified 3-Layer Hybrid Voice Brain (Deterministic -> Curated Rules -> Grounded Structured-JSON LLM)."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [AiAssistantThrottle]

    @extend_schema(
        tags=["AI Voice Brain & Assistant (ADR-021)"],
        summary="Route a voter utterance to an executable screen ACTION or a grounded bilingual ANSWER (EVOT-88)",
        request=AiUnifiedRouteRequestSerializer,
        responses={200: AiUnifiedRouteResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = AiUnifiedRouteRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = route_voter_utterance(
            utterance=serializer.validated_data["utterance"],
            screen=serializer.validated_data["screen"],
            language=serializer.validated_data["language"],
            option_count=serializer.validated_data["option_count"],
            source=serializer.validated_data.get("source", "voice_command"),
            screen_state=serializer.validated_data.get("screen_state", {}),
            history=serializer.validated_data.get("history", []),
        )
        return Response(AiUnifiedRouteResponseSerializer(result).data, status=status.HTTP_200_OK)


class AiSttTranscribeView(APIView):
    """Optional backend Speech-to-Text fallback (faster-whisper / OpenAI Whisper; zero audio persistence)."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    parser_classes = [MultiPartParser, FormParser]
    throttle_classes = [AiAssistantThrottle]

    @extend_schema(
        tags=["AI Voice Brain & Assistant (ADR-021)"],
        summary="Transcribe a short voter speech clip when backend STT provider is enabled (EVOT-88)",
        request=AiSttTranscribeRequestSerializer,
        responses={200: AiSttTranscribeResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = AiSttTranscribeRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uploaded = serializer.validated_data["audio"]
        result = transcribe_audio_bytes(
            audio_bytes=uploaded.read(),
            filename=getattr(uploaded, "name", "audio.webm"),
            language=serializer.validated_data["language"],
        )
        return Response(AiSttTranscribeResponseSerializer(result).data, status=status.HTTP_200_OK)


class AiInterpretView(APIView):
    """Constrained bilingual EN+UR voice command interpreter (zero ballot transcript logging)."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [AiAssistantThrottle]

    @extend_schema(
        tags=["AI Voice Brain & Assistant (ADR-021)"],
        summary="Interpret bilingual English/Urdu voter voice command within screen policy",
        request=AiInterpretRequestSerializer,
        responses={200: AiInterpretResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = AiInterpretRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = interpret_voter_utterance(
            utterance=serializer.validated_data["utterance"],
            screen=serializer.validated_data["screen"],
            language=serializer.validated_data["language"],
            option_count=serializer.validated_data["option_count"],
        )
        return Response(AiInterpretResponseSerializer(result).data, status=status.HTTP_200_OK)


class AiScopedAssistantView(APIView):
    """Always-on scoped wake-word chatbot grounded in voting_rules.json (refuses partisan queries)."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [AiAssistantThrottle]

    @extend_schema(
        tags=["AI Voice Brain & Assistant (ADR-021)"],
        summary="Ask the neutral, scoped bilingual voting help assistant",
        request=AiAssistantRequestSerializer,
        responses={200: AiAssistantResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = AiAssistantRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = answer_scoped_voting_question(
            question=serializer.validated_data["question"],
            language=serializer.validated_data["language"],
            screen=serializer.validated_data.get("screen", "PRE_VOTING_LOGIN"),
            history=serializer.validated_data.get("history", []),
        )
        return Response(AiAssistantResponseSerializer(result).data, status=status.HTTP_200_OK)
