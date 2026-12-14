from rest_framework.throttling import ScopedRateThrottle


class AdminAuthScopedThrottle(ScopedRateThrottle):
    """Scoped throttle helper for sensitive authentication and OTP endpoints."""

    scope = "admin_auth"


class VoterAuthThrottle(ScopedRateThrottle):
    """Scoped throttle helper for voter WebAuthn challenge and assertion endpoints."""

    scope = "voter_auth"


class AiAssistantThrottle(ScopedRateThrottle):
    """Scoped throttle helper for bilingual AI Voice Brain & scoped chatbot endpoints."""

    scope = "ai_assistant"
