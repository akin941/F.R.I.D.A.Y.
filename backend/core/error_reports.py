"""What may leave in an error report (ADR-028 decision 9), install-wide.

`config.settings.base.SENTRY_OPTIONS` hands these hooks to `sentry_sdk.init`;
its `include_local_variables=False` and `max_request_body_size="never"` drop
frame variables and request bodies. The hooks drop what the SDK's integrations
still attach without `send_default_pii`: the query string and headers of a
request, the URL of an outgoing call beyond its host (a search; the Telegram
bot token is in the path), subprocess command lines, log arguments and
`extra`, `sys.argv`, span data and names of unlisted spans (Redis keys).

Of an exception or log message only the first line stays (Postgres puts the
failing row on a later one), at most MAX_TEXT characters, without its quoted
parts, `<...>`, `{...}` and `[...]` reprs, and URLs beyond the host. A KeyError
keeps nothing: its message is the key.

What stays: exception types, stack traces (source lines, no values), SQL
without its parameters, request paths, names written in code (tasks, routes,
templates, loggers) -- and the UNQUOTED words of a message. So this can still
leak: text that code puts into a message without quotes (`ValueError(text)`,
`logger.error("failed: %s", text)`), a value that itself contains quote marks
(a part between two of them may stay), a literal inside raw SQL. Code must not
do that with content.

The SDK drops an event whose hook raises. No Django import: settings import
this module.
"""

import re
from urllib.parse import urlsplit

MAX_TEXT = 300
# Cut before the patterns run (their cost grows with the square of the line).
_MAX_LINE = 2000
FILTERED = "[Filtered]"
# FILTERED while a text is being cleaned: no bracket, so it nests in a repr.
_MARK = "\x00"
_REQUEST_FIELDS = ("method", "url")
_HTTP_FIELDS = ("http.method", "http.response.status_code", "reason")
# Set by the Celery integration; its args and kwargs are "[Filtered]".
_EXTRA = ("celery-job",)
# Spans named by code, not by data: SQL, middleware, signals, views,
# templates, Celery tasks and queues, the route of the request.
_NAMED_SPANS = {
    "db",
    "event.django",
    "http.server",
    "middleware.django",
    "queue.process",
    "queue.publish",
    "queue.submit.celery",
    "queue.task.celery",
    "template.render",
    "view.render",
    "view.response.render",
}
_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"<>]+")
_QUERY = re.compile(r"\?[^\s'\"<>]+")
# An opening quote does not follow a word character (the apostrophe of
# "can't"), except as the prefix of a bytes or string literal; a closing one
# is not escaped and not followed by one ('it's').
_OPEN = r"(?<!\w)(?:[bBrRuUfF]{1,2})?"
_QUOTED = re.compile(
    _OPEN
    + r"(?:'(?:\\.|[^\\])*?'(?!\w)"
    + r'|"(?:\\.|[^\\])*?"(?!\w)'
    + r"|`[^`]*`(?!\w)|“[^”]*”|‘.*?’(?!\w)|„[^“”]*[“”]|«[^»]*»)"
)
# What is left after that has no partner: cut the rest of the line.
_STRAY = re.compile(_OPEN + r"['\"`“‘„«].*|.*[\"`”»].*")
_REPR = re.compile(r"<[^<>\s][^<>]*>|\{[^{}]*\}|\[(?!Errno )[^\[\]]*\]")
_OPEN_REPR = re.compile(r"<(?=[^\s<>=]).*|\{.*|\[(?!Errno ).*")


def _host_only(url):
    try:
        parts = urlsplit(url)
        # `hostname`, not `netloc`: a password may stand before the host.
        return f"{parts.scheme}://{parts.hostname or ''}"
    except ValueError:
        return FILTERED


def _without_quotes(text):
    cleaned = _QUOTED.sub(_MARK, text)
    if _STRAY.search(cleaned):
        # Unbalanced (a value cut by the line end, or one that holds quotes):
        # everything from the first quote on goes.
        first = re.search(_OPEN + r"['\"`“‘„«]|[\"`”»]", text)
        cleaned = text[: first.start()] + _MARK
    return cleaned


def _without_reprs(text):
    previous = None
    while previous != text:  # innermost first
        previous, text = text, _REPR.sub(_MARK, text)
    return _OPEN_REPR.sub(_MARK, text)


def clean_text(value):
    """A message without its quoted parts, reprs and URLs (module docstring)."""
    lines = str(value or "").strip().splitlines()
    if not lines:
        return ""
    text = _URL.sub(
        lambda match: _host_only(match.group()), lines[0][:_MAX_LINE].replace(_MARK, "")
    )
    text = _without_reprs(_without_quotes(text))
    return _QUERY.sub("?" + _MARK, text).replace(_MARK, FILTERED)[:MAX_TEXT]


def _http_data(data):
    kept = {key: data[key] for key in _HTTP_FIELDS if key in data}
    if data.get("url"):
        kept["url"] = _host_only(str(data["url"]))
    return kept


def _first_word(text):
    return (str(text or "").split() or [""])[0]


def _program(command):
    return _first_word(command).rsplit("/", 1)[-1]


def before_breadcrumb(crumb, hint=None):
    category, data = crumb.get("category"), crumb.get("data") or {}
    message = crumb.get("message")
    crumb["data"] = _http_data(data) if category == "httplib" else {}
    if category == "subprocess":
        crumb["message"] = _program(message)
    elif category == "redis":
        crumb["message"] = _first_word(message)  # the command, not the key
    elif category != "query" and message:  # a query is SQL without parameters
        crumb["message"] = clean_text(message)
    return crumb


def _clean_span(span):
    """A span, or the `trace` context that describes the current one."""
    operation = str(span.get("op") or "")
    data, description = span.get("data") or {}, span.get("description")
    span.pop("tags", None)
    span["data"] = {}
    if operation == "http.client":
        span["data"] = _http_data(data)
        method, url = _first_word(description), span["data"].get("url", "")
        span["description"] = f"{method} {url}".strip()
    elif operation.startswith("subprocess"):
        span["description"] = _program(description)
    elif operation not in _NAMED_SPANS:
        span["description"] = operation


def _clean_common(event):
    request = event.get("request")
    if request:
        kept = {key: request[key] for key in _REQUEST_FIELDS if key in request}
        if "url" in kept:
            kept["url"] = str(kept["url"]).split("?", 1)[0]
        event["request"] = kept
    extra = event.pop("extra", None) or {}
    event["extra"] = {key: extra[key] for key in _EXTRA if key in extra}
    trace = (event.get("contexts") or {}).get("trace")
    if trace:
        _clean_span(trace)
    return event


def before_send(event, hint=None):
    _clean_common(event)
    for error in (event.get("exception") or {}).get("values") or []:
        if str(error.get("type") or "").endswith("KeyError"):
            error["value"] = FILTERED
        else:
            error["value"] = clean_text(error.get("value"))
    if event.get("message"):
        event["message"] = clean_text(event["message"])
    entry = event.get("logentry")
    if entry:
        # `params` goes; the template groups, the rendered line explains.
        event["logentry"] = {
            key: clean_text(entry[key]) for key in ("message", "formatted") if entry.get(key)
        }
    return event


def before_send_transaction(event, hint=None):
    _clean_common(event)
    for span in event.get("spans") or []:
        _clean_span(span)
    return event
