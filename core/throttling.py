from rest_framework.settings import api_settings
from rest_framework.throttling import ScopedRateThrottle, SimpleRateThrottle


class NamedScopeRateThrottle(ScopedRateThrottle):
    """Scoped throttle honoring class-level ``scope`` even when views omit ``throttle_scope``."""

    scope: str | None = None
    default_rate: str | None = None

    def get_rate(self) -> str | None:
        rates = api_settings.DEFAULT_THROTTLE_RATES or {}
        if self.scope and self.scope in rates:
            return rates[self.scope]
        if self.default_rate is not None:
            return self.default_rate
        return super().get_rate()

    def allow_request(self, request, view) -> bool:
        resolved_scope = getattr(view, self.scope_attr, None) or type(self).scope
        if not resolved_scope:
            return True
        self.scope = resolved_scope
        self.rate = self.get_rate()
        self.num_requests, self.duration = self.parse_rate(self.rate)
        return SimpleRateThrottle.allow_request(self, request, view)

    def get_cache_key(self, request, view) -> str | None:
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_authenticated", False):
            ident = user.pk
        elif user is not None and getattr(user, "pk", None) is not None:
            ident = f"{user.__class__.__name__}:{user.pk}"
        else:
            ident = self.get_ident(request)
        return self.cache_format % {
            "scope": self.scope,
            "ident": ident,
        }


class AdminAuthScopedThrottle(NamedScopeRateThrottle):
    """Scoped throttle helper for sensitive authentication and OTP endpoints."""

    scope = "admin_auth"
    default_rate = "30/minute"


class VoterAuthThrottle(NamedScopeRateThrottle):
    """Scoped throttle helper for voter WebAuthn challenge and assertion endpoints."""

    scope = "voter_auth"
    default_rate = "30/minute"


class VoterTtsThrottle(NamedScopeRateThrottle):
    """Scoped throttle helper for bilingual neural TTS synthesis requests."""

    scope = "voter_tts"
    default_rate = "240/minute"


class BallotAuthThrottle(NamedScopeRateThrottle):
    """Scoped throttle helper for authenticated RSA blind-signature ballot authorization."""

    scope = "ballot_auth"
    default_rate = "30/minute"


class BallotCastThrottle(NamedScopeRateThrottle):
    """Scoped throttle helper for unauthenticated anonymous ballot submission."""

    scope = "ballot_cast"
    default_rate = "30/minute"


class AiAssistantThrottle(NamedScopeRateThrottle):
    """Scoped throttle helper for bilingual AI Voice Brain & scoped chatbot endpoints."""

    scope = "ai_assistant"
    default_rate = "60/minute"
