"""Content negotiation for the byte routes (Phase 7b closeout).

A view whose success is the raw bytes of a picture (an `HttpResponse`,
never rendered) is asked for by the BFF with `Accept: image/png, ...` --
no JSON renderer matches that, so DRF's default negotiation answered 406
before the view ran (the page's `<img>` of such a picture never loaded).
`BinaryContentNegotiation` keeps the default choice when one matches and
otherwise falls back to the first renderer (JSON): the bytes are returned
as they are, and an error (401/403/404) is still a JSON body."""

from rest_framework.exceptions import NotAcceptable
from rest_framework.negotiation import DefaultContentNegotiation


class BinaryContentNegotiation(DefaultContentNegotiation):
    def select_renderer(self, request, renderers, format_suffix=None):
        try:
            return super().select_renderer(request, renderers, format_suffix)
        except NotAcceptable:
            renderer = renderers[0]
            return renderer, renderer.media_type
