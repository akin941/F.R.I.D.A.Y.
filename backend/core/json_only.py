"""POST with a JSON body, or nothing: for views without a login of their own.

A web page the owner happens to visit can make the browser post an HTML form
(or load a URL as an image) to `127.0.0.1` without asking anyone. It cannot send
`application/json` that way: that needs a CORS preflight, which only
`CORS_ALLOWED_ORIGINS` pass. So a view that takes a pairing code or counts
anonymous requests accepts nothing else, and says so before anything is counted.
"""

from rest_framework.exceptions import MethodNotAllowed, UnsupportedMediaType
from rest_framework.parsers import JSONParser


class JsonPostOnly:
    """Mixin, left of `APIView`. The check comes right before the throttles:
    DRF runs those for every method, and a parser refuses only once the body is
    read, after they have counted. Authentication still comes first, so a wrong
    bearer keeps its 401."""

    parser_classes = [JSONParser]

    def check_throttles(self, request):
        if request.method != "POST":
            raise MethodNotAllowed(request.method)
        media_type = (request.content_type or "").partition(";")[0].strip().lower()
        if media_type != JSONParser.media_type:
            raise UnsupportedMediaType(media_type)
        super().check_throttles(request)
