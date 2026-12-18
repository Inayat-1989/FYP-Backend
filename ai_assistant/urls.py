from django.urls import path

from ai_assistant.views import (
    AiHealthView,
    AiInterpretView,
    AiScopedAssistantView,
    AiSttTranscribeView,
    AiUnifiedRouteView,
)

app_name = "ai_assistant"

urlpatterns = [
    path("health/", AiHealthView.as_view(), name="ai-health"),
    path("route/", AiUnifiedRouteView.as_view(), name="ai-route"),
    path("stt/", AiSttTranscribeView.as_view(), name="ai-stt"),
    path("interpret/", AiInterpretView.as_view(), name="ai-interpret"),
    path("assistant/", AiScopedAssistantView.as_view(), name="ai-assistant"),
]
