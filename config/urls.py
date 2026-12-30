from django.conf import settings
from django.contrib import admin
from django.http import Http404
from django.urls import include, path, re_path
from django.views.static import serve
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from core.views import (
    ApiNotFoundView,
    ServiceIndexView,
    json_bad_request,
    json_page_not_found,
    json_permission_denied,
    json_server_error,
)

handler400 = json_bad_request
handler403 = json_permission_denied
handler404 = json_page_not_found
handler500 = json_server_error

# Strictly allow-listed public electoral artwork prefixes served via /media/.
# Private PII CSV imports (imports/), TTS cache (tts_cache/), and staging dirs are NEVER exposed.
PUBLIC_MEDIA_PREFIXES = ("party_flags/", "electoral_symbols/", "parties/", "symbols/")


def serve_media(request, path: str):
    """Serve ONLY allow-listed public electoral artwork (party flags & ballot symbols) from MEDIA_ROOT."""
    if not path or "\\" in path or "\x00" in path:
        raise Http404("Media asset not found.")
    normalized = path.lstrip("/")
    segments = [segment for segment in normalized.split("/") if segment]
    if not segments or any(segment in {".", ".."} for segment in segments):
        raise Http404("Media asset not found.")
    canonical = "/".join(segments)
    if not canonical.startswith(PUBLIC_MEDIA_PREFIXES):
        raise Http404("Media asset not found.")
    return serve(request, canonical, document_root=settings.MEDIA_ROOT)


_expose_admin_and_docs = bool(settings.DEBUG or getattr(settings, "EXPOSE_API_DOCS", False))

urlpatterns = [
    path("", ServiceIndexView.as_view(), name="service-root"),
    *(
        [
            path("admin/", admin.site.urls),
            path("api/schema/", SpectacularAPIView.as_view(), name="api-schema"),
            path("api/docs/", SpectacularSwaggerView.as_view(url_name="api-schema"), name="api-docs"),
        ]
        if _expose_admin_and_docs
        else []
    ),
    path("api/", ServiceIndexView.as_view(), name="api-root-index"),
    path("api/v1/", ServiceIndexView.as_view(), name="api-v1-index"),
    path("api/v1/", include("core.urls")),
    path("api/v1/accounts/", include("accounts.urls")),
    path("api/v1/audit/", include("audit.urls")),
    path("api/v1/elections/", include("elections.urls")),
    path("api/v1/constituencies/", include("constituencies.urls")),
    path("api/v1/candidates/", include("candidates.urls")),
    path("api/v1/polling/", include("polling.urls")),
    path("api/v1/voters/", include("voters.urls")),
    path("api/v1/imports/", include("imports.urls")),
    path("api/v1/governance/", include("governance.urls")),
    path("api/v1/voting/", include("voting.urls")),
    path("api/v1/results/", include("results.urls")),
    path("api/v1/ai/", include("ai_assistant.urls")),
    re_path(r"^media/(?P<path>.*)$", serve_media),
    re_path(
        r"^(?!admin/|static/|media/).*$" if _expose_admin_and_docs else r"^(?!static/|media/).*$",
        ApiNotFoundView.as_view(),
        name="global-not-found",
    ),
]
