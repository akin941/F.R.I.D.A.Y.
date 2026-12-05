"""Web search through the local SearXNG sidecar -- the `web` connector's
bridge (Phase 17 D2, ADR-021).

One read, `web_search(query, max_results, language?)`: a GET to
`WEB_SEARCH_URL/search?format=json` (the sidecar on the internal `search`
compose network; the URL is refused at boot and again here unless it is
http:// on loopback or the `searxng` service -- `core.sidecar_url`). The
sidecar is the only thing that talks to search engines; Friday never
contacts a result URL here.

The request: no redirects, no proxy env (`trust_env=False`), identity
encoding, a total deadline (`WEB_SEARCH_TIMEOUT_SECONDS`), a streamed byte
cap, JSON only (the `connectors.bridges.http` parser: no NaN, depth cap).
A per-workspace fixed-window rate limit (`WEB_SEARCH_PER_HOUR`) fails
`rate_limited` -- and fails closed on a cache outage.

The result is a **projection**: per hit only `title`, `url`, `snippet`,
each whitespace-collapsed, stripped of invisible formatting and
length-capped; at most `max_results` (≤ 8) hits, duplicates dropped. A
result URL survives only if it is `http(s)`, has no userinfo, uses port
80/443 and names a DNS host that passes `connectors.http_guard.check_host`
(no IP literal, no `localhost`/single-label name) -- the same static rules
the HTTP executor applies before it would ever dial a host, so a result
can never point Friday at a private address. No DNS lookup happens here.

The query is a capped (200 chars) outbound channel to the search engines
(ADR-021 records the residual risk); Friday never logs it -- the
`connector.read` audit keeps only the keyed argument digest. Everything
returned is third-party text: the read pipeline bounds it and the
assistant fences it as `<connector_result source="web" tool="web_search">`.
"""

import hashlib
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from django.conf import settings
from django.core.cache import cache

from connectors import http_guard
from connectors.bridges import NativeHealth
from connectors.bridges import http as http_bridge
from connectors.mcp_client import CallResult, ConnectorError
from core.sidecar_url import SidecarUrlRefused, sidecar_base_url
from memory.context import strip_invisible_formatting

SERVER_TOOL = "search"
SERVICE_HOST = "searxng"
DEFAULT_PORT = 8080
SEARCH_PATH = "/search"
PROVIDERS = ("searxng",)
LANGUAGES = ("tr", "en", "de", "fr", "es", "all")
QUERY_MAX_CHARS = 200
MAX_RESULTS = 8
DEFAULT_RESULTS = 5
TITLE_CHARS = 200
SNIPPET_CHARS = 400
URL_CHARS = 2000
MAX_BYTES = 1_048_576
PROBE_QUERY = "friday"
_SPACE_RE = re.compile(r"\s+")

# The declared shape of the one operation; its sha256 is the manifest pin
# (a test keeps them equal). Widening it -- another field, a higher cap,
# another provider -- is a reviewed change of the pin and the version.
SHAPE = {
    "server_tool": SERVER_TOOL,
    "providers": list(PROVIDERS),
    "request": {
        "method": "GET",
        "path": SEARCH_PATH,
        "params": ["q", "format=json", "language", "pageno=1", "safesearch=1"],
    },
    "query_chars": QUERY_MAX_CHARS,
    "max_results": MAX_RESULTS,
    "fields": {"title": TITLE_CHARS, "url": URL_CHARS, "snippet": SNIPPET_CHARS},
    "url_rules": ["http", "https", "dns_name_only", "no_userinfo", "ports_80_443"],
    "max_bytes": MAX_BYTES,
}


def shape_pin() -> str:
    material = json.dumps(SHAPE, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(material.encode()).hexdigest()


# Tests swap this for an `httpx.MockTransport` (a fake SearXNG); production
# uses the default transport.
_transport = None


def search_endpoint() -> str:
    """The sidecar's search URL, or `ConnectorError("not_configured")`.
    Settings refuse a bad value at boot; this re-check fails closed if a
    test or a later override changed it."""
    if getattr(settings, "WEB_SEARCH_PROVIDER", "searxng") not in PROVIDERS:
        raise ConnectorError("not_configured")
    try:
        base = sidecar_base_url(
            getattr(settings, "WEB_SEARCH_URL", ""),
            service=SERVICE_HOST,
            default_port=DEFAULT_PORT,
        )
    except SidecarUrlRefused:
        raise ConnectorError("not_configured") from None
    return base + SEARCH_PATH


def _take_rate_slot(workspace) -> None:
    """Per workspace, per clock hour; a cache outage fails closed."""
    window = int(time.time() // 3600)
    key = f"connectors:web_search:rate:{getattr(workspace, 'pk', 'none')}:{window}"
    limit = int(getattr(settings, "WEB_SEARCH_PER_HOUR", 60))
    try:
        cache.add(key, 0, 3700)
        used = cache.incr(key)
    except Exception:  # noqa: BLE001 -- a cache outage fails closed
        raise ConnectorError("rate_limited") from None
    if used > limit:
        raise ConnectorError("rate_limited")


def _text(value, limit) -> str:
    if not isinstance(value, str):
        return ""
    # Bounded before the regex: a hostile snippet cannot make it scan far.
    text = strip_invisible_formatting(value[: limit * 4])
    return _SPACE_RE.sub(" ", text).strip()[:limit]


def safe_result_url(value) -> str:
    """The URL when it is one Friday could ever fetch under the HTTP
    executor's static rules, else "" (the hit is dropped)."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or len(value) > URL_CHARS or any(ch in value for ch in "\r\n\t\\ "):
        return ""
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https"):
        return ""
    if parts.username is not None or parts.password is not None:
        return ""
    if port not in (None, 80, 443):
        return ""
    try:
        http_guard.check_host(parts.hostname or "")
    except http_guard.GuardRefused:
        return ""
    return value


def reduce_results(data, max_results) -> list[dict]:
    """SearXNG's JSON -> at most `max_results` projected hits."""
    raw = data.get("results") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise ConnectorError("protocol_error")
    hits, seen = [], set()
    for item in raw:
        if len(hits) >= max_results:
            break
        if not isinstance(item, dict):
            continue
        url = safe_result_url(item.get("url"))
        if not url or url in seen:
            continue
        seen.add(url)
        hits.append(
            {
                "title": _text(item.get("title"), TITLE_CHARS),
                "url": url,
                "snippet": _text(item.get("content"), SNIPPET_CHARS),
            }
        )
    return hits


def _params(query, language) -> dict:
    params = {"q": query, "format": "json", "pageno": "1", "safesearch": "1"}
    if language:
        params["language"] = language
    return params


def search(query, *, max_results=DEFAULT_RESULTS, language="", timeout=None) -> list[dict]:
    """One search against the sidecar. Raises `ConnectorError` with a
    closed code; no upstream text ever leaves."""
    url = search_endpoint()
    query = (query or "").strip()[:QUERY_MAX_CHARS]
    if not query:
        raise ConnectorError("not_allowed")
    max_results = max(1, min(int(max_results or DEFAULT_RESULTS), MAX_RESULTS))
    seconds = float(timeout or getattr(settings, "WEB_SEARCH_TIMEOUT_SECONDS", 10))
    deadline = time.monotonic() + max(1.0, seconds)
    headers = {
        "User-Agent": settings.FRIDAY_HTTP_USER_AGENT,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    with httpx.Client(
        transport=_transport, timeout=seconds, follow_redirects=False, trust_env=False
    ) as client:
        try:
            response = client.send(
                client.build_request("GET", url, params=_params(query, language), headers=headers),
                stream=True,
            )
        except httpx.TimeoutException:
            raise ConnectorError("timeout") from None
        except httpx.HTTPError:
            raise ConnectorError("transport_error") from None
        try:
            if response.status_code == 429:
                raise ConnectorError("rate_limited")
            if response.status_code != 200:
                raise ConnectorError("protocol_error")
            encoding = response.headers.get("content-encoding", "identity").lower()
            if encoding not in ("", "identity"):
                raise ConnectorError("protocol_error")
            content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if content_type != "application/json":
                raise ConnectorError("protocol_error")
            body = bytearray()
            for chunk in response.iter_raw():
                body.extend(chunk)
                if len(body) > MAX_BYTES:
                    raise ConnectorError("protocol_error")
                if time.monotonic() > deadline:
                    raise ConnectorError("timeout")
        except httpx.TimeoutException:
            raise ConnectorError("timeout") from None
        except httpx.HTTPError:
            raise ConnectorError("transport_error") from None
        finally:
            response.close()
    return reduce_results(http_bridge.parse_json(bytes(body)), max_results)


def probe(*, timeout) -> int:
    """Preflight (`web_search` row): one fixed, non-personal query; the
    number of usable hits. Uses no workspace's rate budget."""
    return len(search(PROBE_QUERY, max_results=MAX_RESULTS, timeout=timeout))


@dataclass(frozen=True)
class WebSearchBridge:
    """The `BRIDGE` of `connectors.manifests.web`."""

    server_name: str = "searxng"
    needs_workspace: bool = True

    def call_tool(
        self,
        manifest,
        *,
        server_tool,
        arguments,
        schema_sha256,
        timeout,
        workspace=None,
        write=False,
    ):
        if server_tool != SERVER_TOOL or write:
            raise ConnectorError("tool_missing")
        if schema_sha256 != shape_pin():
            raise ConnectorError("pin_mismatch")
        if workspace is None:
            raise ConnectorError("not_allowed")
        search_endpoint()  # not configured -> refused before the budget is spent
        _take_rate_slot(workspace)
        hits = search(
            arguments.get("query", ""),
            max_results=arguments.get("max_results") or DEFAULT_RESULTS,
            language=arguments.get("language") or "",
            timeout=timeout,
        )
        return CallResult(
            texts=(),
            structured={"results": hits},
            is_error=False,
            dropped_blocks=0,
            listing=None,
        )

    def check_health(self, manifest, *, timeout):
        """No network call (the preflight row probes the sidecar): a tool
        is `ok` when its pin still matches the declared shape."""
        tools = {
            policy.name: "ok" if policy.schema_sha256 == shape_pin() else "mismatch"
            for policy in manifest.tools
        }
        return NativeHealth(self.server_name, "1", tools=tools)


BRIDGE = WebSearchBridge()
