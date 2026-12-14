from rest_framework.exceptions import NotAcceptable
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.renderers import JSONRenderer


class FallbackJSONContentNegotiation(DefaultContentNegotiation):
    """Gracefully fall back to JSONRenderer when direct browser hits send Accept: text/html."""

    def select_renderer(self, request, renderers, format_suffix=None):
        try:
            return super().select_renderer(request, renderers, format_suffix=format_suffix)
        except NotAcceptable:
            for renderer in renderers:
                if isinstance(renderer, JSONRenderer):
                    return (renderer, renderer.media_type)
            raise
