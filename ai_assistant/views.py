from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from ai_assistant.brain import (
    answer_scoped_voting_question,
    get_ai_brain_provider,
    interpret_voter_utterance,
)
from ai_assistant.serializers import (
    AiAssistantRequestSerializer,
    AiAssistantResponseSerializer,
    AiHealthResponseSerializer,
    AiInterpretRequestSerializer,
    AiInterpretResponseSerializer,
)
from core.throttling import AiAssistantThrottle


class AiHealthView(APIView):
    """Health & configuration telemetry for the constrained bilingual AI Voice Brain."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    @extend_schema(
        tags=["AI Voice Brain & Assistant (ADR-021)"],
        summary="Get AI Brain health and privacy configuration",
        responses={200: AiHealthResponseSerializer},
    )
    def get(self, request: Request) -> Response:
        payload = {
            "status": "ok",
            "brain_provider": get_ai_brain_provider(),
            "fast_path_enabled": True,
            "ballot_transcript_logging": False,
            "supported_languages": ["ur", "en"],
        }
        return Response(AiHealthResponseSerializer(payload).data, status=status.HTTP_200_OK)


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
