from django.urls import path

from ai_assistant.views import AiHealthView, AiInterpretView, AiScopedAssistantView

app_name = "ai_assistant"

urlpatterns = [
    path("health/", AiHealthView.as_view(), name="ai-health"),
    path("interpret/", AiInterpretView.as_view(), name="ai-interpret"),
    path("assistant/", AiScopedAssistantView.as_view(), name="ai-assistant"),
]
