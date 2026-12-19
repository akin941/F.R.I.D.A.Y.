"""What may leave in an error report (ADR-028 decision 9), install-wide.

`config.settings.base.SENTRY_OPTIONS` hands these hooks to `sentry_sdk.init`.
`include_local_variables=False` and `max_request_body_size="never"` already
drop frame variables and request bodies; the hooks drop what the SDK's
integrations still attach without `send_default_pii`:

- the request's query string (a search, an OAuth code) and headers;
- the URL of every outgoing HTTP call, in breadcrumbs and spans (a mail or web
  search; the Telegram bot token is part of the path) and the command line of
  every subprocess;
- log call arguments and `extra`, `sys.argv`;
- the later lines of an exception or log message, where Postgres puts the
  failing row, pydantic the input and asyncio the failed task.

What stays: exception types, stack traces (source code only), the first line
of a message with its URLs cut, SQL without its parameters. The SDK drops an
event whose hook raises. No Django import: settings import this module.
"""

import re
from urllib.parse import urlsplit

MAX_TEXT = 300
FILTERED = "[Filtered]"
_REQUEST_FIELDS = ("method", "url")
_HTTP_FIELDS = ("http.method", "http.response.status_code", "reason")
# Set by the Celery integration; its args and kwargs are "[Filtered]".
_EXTRA = ("celery-job",)
_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"<>]+")
_QUERY = re.compile(r"\?[^\s'\"<>]+")


def _host_only(url):
    try:
        parts = urlsplit(url)
        # `hostname`, not `netloc`: a password may stand before the host.
        return f"{parts.scheme}://{parts.hostname or ''}"
    except ValueError:
        return FILTERED


def clean_text(value):
    """The first line, at most MAX_TEXT characters, URLs cut to their host."""
    lines = str(value or "").strip().splitlines()
    if not lines:
        return ""
    text = _URL.sub(lambda match: _host_only(match.group()), lines[0])
    return _QUERY.sub(f"?{FILTERED}", text)[:MAX_TEXT]


def _http_data(data):
    kept = {key: data[key] for key in _HTTP_FIELDS if key in data}
    if data.get("url"):
        kept["url"] = _host_only(str(data["url"]))
    return kept


def _program(command):
    return (str(command or "").split() or [""])[0].rsplit("/", 1)[-1]


def before_breadcrumb(crumb, hint=None):
    category = crumb.get("category")
    if category == "query":  # SQL text; its parameters are never recorded
        return crumb
    if category == "httplib":
        crumb["data"] = _http_data(crumb.get("data") or {})
    else:
        crumb.pop("data", None)
    if category == "subprocess":
        crumb["message"] = _program(crumb.get("message"))
    elif crumb.get("message"):
        crumb["message"] = clean_text(crumb["message"])
    return crumb


def _clean_common(event):
    request = event.get("request")
    if request:
        kept = {key: request[key] for key in _REQUEST_FIELDS if key in request}
        if "url" in kept:
            kept["url"] = str(kept["url"]).split("?", 1)[0]
        event["request"] = kept
    extra = event.pop("extra", None) or {}
    event["extra"] = {key: extra[key] for key in _EXTRA if key in extra}
    return event


def before_send(event, hint=None):
    _clean_common(event)
    for error in (event.get("exception") or {}).get("values") or []:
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
        operation = str(span.get("op") or "")
        data = span.get("data") or {}
        if operation == "http.client":
            span["data"] = _http_data(data)
            method = str(span.get("description") or "").split(" ", 1)[0]
            span["description"] = f"{method} {span['data'].get('url', '')}".strip()
        elif operation.startswith("subprocess"):
            span["data"] = {}
            span["description"] = _program(span.get("description"))
    return event
