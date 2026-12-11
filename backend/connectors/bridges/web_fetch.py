"""Read one public web page -- the `web` connector's `web_fetch` (Phase 17
D3, ADR-021 decision 5).

`web_fetch(url)` GETs one `http(s)` page from the calling process (web or
worker) through the Phase 15 executor's guarded dial
(`connectors.bridges.http.pinned_url`), generalised from a fixed host to a
validated URL:

- the URL: `http` or `https` only, the scheme's own port (80/443) only, no
  userinfo, a DNS name only (no IP literal, no single-label or `localhost`
  name -- `http_guard.check_host`), at most `URL_CHARS`;
- every resolved address public, the connection pinned to the validated IP
  literal (`Host`, TLS SNI and verification against the hostname), so a
  DNS answer that changes between check and connect is never used;
- no proxy env, no cookies, no auth headers, no POST, identity encoding
  only (a compressed body is refused);
- redirects: at most `MAX_REDIRECTS` (3), followed only to `https` on the
  **same host**, the guard re-run on each hop. A redirect anywhere else is
  not followed: the result names its target as a listed link (when it
  passes the result-URL rules), so a later `web_fetch` in the same
  conversation may open it -- the provenance rule decides, not the page;
- `text/html` or `text/plain` only, `MAX_BYTES` (2 MB) streamed cap,
  `DEADLINE_SECONDS` (10 s) total deadline;
- a per-workspace fixed-window rate limit (`WEB_FETCH_PER_HOUR`) that fails
  `rate_limited`, and fails closed on a cache outage.

Extraction (`extract`): `readability-lxml` over an lxml HTML parser with
network access off (`no_network=True`; the HTML parser expands no external
entities), comments and processing instructions dropped. The output is
plain text with markdown-style headings, invisible formatting stripped,
whitespace collapsed; links are dropped from the text, and only a capped
list of absolute `http(s)` URLs that pass the same rules as a search
result (`web_search.safe_result_url`) survives. The whole structured result
is sized to fit `CONNECTOR_RESULT_MAX_CHARS` -- or, for the `/öğren` learn
path's opt-in only (Phase 18 D4), `ToolCallContext.result_max_chars` capped
at `SKILLS_LEARN_SOURCE_MAX_CHARS`.

Residual (ADR-021): parsing and readability scoring have no time bound of
their own. The input is bounded (2 MB) and libxml2 keeps its default depth
and size limits (no `huge_tree`), so the cost is bounded by input size, but
a hostile 2 MB page can hold the calling request/worker for its parse.

Whether a URL may be fetched at all is decided before this module runs:
`connectors.web_provenance.check_fetch_url` (the owner wrote it, or a web
result of this conversation listed it). Everything returned here is
third-party text: the assistant fences it as
`<connector_result source="web" tool="web_fetch">`. No upstream error text
ever leaves: closed codes only.
"""

import codecs
import hashlib
import json
import re
import time
from urllib.parse import urljoin, urlsplit

import httpx
import lxml.etree
import lxml.html
from django.conf import settings
from django.core.cache import cache
from readability import Document

from connectors import http_guard
from connectors.bridges import http as http_bridge
from connectors.bridges.web_search import safe_result_url
from connectors.mcp_client import CallResult, ConnectorError
from memory.context import strip_invisible_formatting

SERVER_TOOL = "fetch"
SCHEMES = ("http", "https")
CONTENT_TYPES = ("text/html", "text/plain")
URL_CHARS = 2000
MAX_BYTES = 2_097_152
DEADLINE_SECONDS = 10
MAX_REDIRECTS = 3
TITLE_CHARS = 300
LINK_CHARS = 300
MAX_LINKS = 15
_SPACE_RE = re.compile(r"[ \t\f\v ]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_INLINE_SPACE_RE = re.compile(r"\s+")
_CHARSET_RE = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9._:-]{1,40})", re.IGNORECASE)

# The declared shape of the one operation; its sha256 is the manifest pin
# (a test keeps them equal). Widening it -- another scheme, a port, a
# content type, a higher cap, cross-host redirects -- is a reviewed change
# of the pin and the manifest version.
SHAPE = {
    "server_tool": SERVER_TOOL,
    "request": {"method": "GET", "headers": ["Host", "User-Agent", "Accept", "Accept-Encoding"]},
    "url_rules": [
        "http",
        "https",
        "scheme_default_port_only",
        "dns_name_only",
        "every_address_public",
        "ip_pinned",
        "no_userinfo",
        "no_proxy_env",
        "no_cookies",
    ],
    "redirects": {"max": MAX_REDIRECTS, "follow": "same_host_https", "else": "listed"},
    "content_types": list(CONTENT_TYPES),
    "max_bytes": MAX_BYTES,
    "deadline_seconds": DEADLINE_SECONDS,
    "extract": "readability-lxml==0.9, no_network",
    "fields": {"url": URL_CHARS, "title": TITLE_CHARS, "links": [MAX_LINKS, LINK_CHARS]},
}


def shape_pin() -> str:
    material = json.dumps(SHAPE, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(material.encode()).hexdigest()


# --- the URL ---


def split_fetch_url(value):
    """`(scheme, host, path, query)` of a URL `web_fetch` may dial, or
    `ConnectorError("not_allowed")`. Static rules only (no DNS); the dial
    re-checks the host and resolves it through the guard."""
    if not isinstance(value, str):
        raise ConnectorError("not_allowed")
    value = value.strip()
    if not value or len(value) > URL_CHARS or any(ch in value for ch in "\r\n\t\\ "):
        raise ConnectorError("not_allowed")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ConnectorError("not_allowed") from None
    if parts.scheme not in SCHEMES:
        raise ConnectorError("not_allowed")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ConnectorError("not_allowed")
    if port not in (None, http_bridge.SCHEME_PORTS[parts.scheme]):
        raise ConnectorError("not_allowed")
    try:
        host = http_guard.check_host(parts.hostname or "")
    except http_guard.GuardRefused:
        raise ConnectorError("not_allowed") from None
    path = parts.path or "/"
    if not path.startswith("/"):
        raise ConnectorError("not_allowed")
    return parts.scheme, host, path, parts.query


def _display_url(scheme, host, path, query) -> str:
    return f"{scheme}://{host}{path}" + (f"?{query}" if query else "")


def _redirect(scheme, host, path, query, location):
    """`("follow", parts)` for a same-host https hop, `("list", url)` for
    any other target that passes the result-URL rules; refused otherwise."""
    if not location or "\\" in location or any(ch in location for ch in "\r\n"):
        raise ConnectorError("not_allowed")
    target = urljoin(_display_url(scheme, host, path, query), location.strip())
    target = target.split("#", 1)[0]
    try:
        parts = split_fetch_url(target)
    except ConnectorError:
        listed = safe_result_url(target)
        if not listed:
            raise
        return "list", listed
    if parts[0] == "https" and parts[1] == host:
        return "follow", parts
    listed = safe_result_url(target)
    if not listed:
        raise ConnectorError("not_allowed")
    return "list", listed


# --- the fetch ---


def _take_rate_slot(workspace) -> None:
    """Per workspace, per clock hour; a cache outage fails closed."""
    window = int(time.time() // 3600)
    key = f"connectors:web_fetch:rate:{getattr(workspace, 'pk', 'none')}:{window}"
    limit = int(getattr(settings, "WEB_FETCH_PER_HOUR", 60))
    try:
        cache.add(key, 0, 3700)
        used = cache.incr(key)
    except Exception:  # noqa: BLE001 -- a cache outage fails closed
        raise ConnectorError("rate_limited") from None
    if used > limit:
        raise ConnectorError("rate_limited")


def _deadline_left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise ConnectorError("timeout")
    return left


def fetch_page(url, *, timeout=DEADLINE_SECONDS):
    """One guarded GET (+ same-host https redirects). Returns a dict:
    `{"url", "content_type", "charset", "body"}` for a page, or
    `{"url", "redirected_to"}` for a redirect that was listed, not followed.
    Raises `ConnectorError` with a closed code."""
    scheme, host, path, query = split_fetch_url(url)
    deadline = time.monotonic() + max(
        1.0, min(float(timeout or DEADLINE_SECONDS), DEADLINE_SECONDS)
    )
    redirects_left = MAX_REDIRECTS
    while True:
        pinned = http_bridge.pinned_url(scheme, host, path, query=query)
        headers = {
            "Host": host,
            "User-Agent": settings.FRIDAY_HTTP_USER_AGENT,
            "Accept": "text/html, text/plain;q=0.9",
            "Accept-Encoding": "identity",
        }
        with http_bridge.guarded_client(_deadline_left(deadline)) as client:
            request = http_bridge.pinned_request(client, pinned, host, headers=headers)
            try:
                response = client.send(request, stream=True)
            except httpx.TimeoutException:
                raise ConnectorError("timeout") from None
            except httpx.HTTPError:
                raise ConnectorError("transport_error") from None
            try:
                if response.status_code in (301, 302, 303, 307, 308):
                    if redirects_left <= 0:
                        raise ConnectorError("protocol_error")
                    action, target = _redirect(
                        scheme, host, path, query, response.headers.get("location")
                    )
                    if action == "list":
                        return {
                            "url": _display_url(scheme, host, path, query),
                            "redirected_to": target,
                        }
                    scheme, host, path, query = target
                    redirects_left -= 1
                    continue
                if response.status_code == 429:
                    raise ConnectorError("rate_limited", upstream=True)
                if response.status_code in (404, 410):
                    raise ConnectorError("target_missing")
                if response.status_code != 200:
                    raise ConnectorError("protocol_error")
                encoding = response.headers.get("content-encoding", "identity").strip().lower()
                if encoding not in ("", "identity"):
                    raise ConnectorError("protocol_error")
                raw_type = response.headers.get("content-type", "")
                content_type = raw_type.split(";")[0].strip().lower()
                if content_type not in CONTENT_TYPES:
                    raise ConnectorError("unsupported_content")
                declared = response.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > MAX_BYTES:
                    raise ConnectorError("too_large")
                body = bytearray()
                for chunk in response.iter_raw():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        raise ConnectorError("too_large")
                    _deadline_left(deadline)
                match = _CHARSET_RE.search(raw_type)
                return {
                    "url": _display_url(scheme, host, path, query),
                    "content_type": content_type,
                    "charset": match.group(1) if match else "",
                    "body": bytes(body),
                }
            except httpx.TimeoutException:
                raise ConnectorError("timeout") from None
            except httpx.HTTPError:
                raise ConnectorError("transport_error") from None
            finally:
                response.close()


# --- extraction ---

# Network access off; comments and processing instructions dropped; no
# huge-tree mode (libxml2's own depth and size limits stay on). The HTML
# parser never loads a DTD or expands an external entity.
_PARSER = lxml.html.HTMLParser(
    encoding="utf-8", no_network=True, remove_comments=True, remove_pis=True, huge_tree=False
)
_SKIP_TAGS = frozenset(
    {"script", "style", "noscript", "template", "svg", "math", "iframe", "object", "head"}
)
_BLOCK_TAGS = frozenset(
    {
        "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
        "figcaption", "figure", "footer", "form", "header", "hr", "li", "main", "nav",
        "ol", "p", "pre", "section", "table", "tbody", "td", "th", "thead", "tr", "ul",
    }
)  # fmt: skip
_HEADINGS = {f"h{level}": level for level in range(1, 7)}


def _parse_html(text: str):
    return lxml.html.document_fromstring(text.encode("utf-8", "replace"), parser=_PARSER)


class _SafeDocument(Document):
    """readability's `Document`, but every parse goes through `_PARSER`
    (readability's own module-level parser is never used)."""

    def _parse(self, input):  # noqa: A002 -- readability's own signature
        return super()._parse(_parse_html(input))


def _decode(body: bytes, charset: str) -> str:
    """The header's charset, else a `<meta charset>` in the first 4 KB,
    else UTF-8; undecodable bytes are replaced, never an error. The charset
    is page-controlled: an unknown name or a non-text codec (`zlib`,
    `base64`, `hex`, `rot13`, ...) falls back to UTF-8, and a text codec
    that still raises (`idna`) does too."""
    if not charset:
        match = _CHARSET_RE.search(body[:4096].decode("ascii", "replace"))
        charset = match.group(1) if match else ""
    name = "utf-8"
    if charset:
        try:
            info = codecs.lookup(charset)
        except LookupError:
            info = None
        if info is not None and getattr(info, "_is_text_encoding", False):
            name = info.name
    try:
        return body.decode(name, "replace")
    except (LookupError, UnicodeError, ValueError, TypeError):
        return body.decode("utf-8", "replace")


def _collapse(text: str) -> str:
    text = strip_invisible_formatting(text.replace("\r", "\n"))
    lines = [_SPACE_RE.sub(" ", line).strip() for line in text.split("\n")]
    return _BLANK_LINES_RE.sub("\n\n", "\n".join(lines)).strip()


def _walk(element, out: list) -> None:
    tag = element.tag if isinstance(element.tag, str) else ""
    tag = tag.lower()
    if tag in _SKIP_TAGS:
        return
    if tag in _HEADINGS:
        heading = _SPACE_RE.sub(" ", " ".join(element.itertext())).strip()
        if heading:
            out.append("\n\n" + "#" * _HEADINGS[tag] + " " + heading + "\n\n")
        return
    block = tag in _BLOCK_TAGS
    if block:
        out.append("\n")
    if tag == "li":
        out.append("- ")
    # HTML whitespace: a line break inside a text node is a space; lines
    # come from the block structure only.
    if element.text and tag:
        out.append(_INLINE_SPACE_RE.sub(" ", element.text))
    for child in element:
        _walk(child, out)
        if child.tail:
            out.append(_INLINE_SPACE_RE.sub(" ", child.tail))
    if block:
        out.append("\n")


def html_to_text(fragment: str) -> str:
    try:
        root = _parse_html(fragment)
    except (lxml.etree.ParserError, ValueError):
        return ""
    out: list = []
    _walk(root, out)
    return _collapse("".join(out))


def _links(doc, base_url: str) -> list[str]:
    links, seen = [], set()
    for anchor in doc.iter("a"):
        href = (anchor.get("href") or "").strip()
        if not href or href.startswith("#"):
            continue
        try:
            absolute = urljoin(base_url, href).split("#", 1)[0]
        except ValueError:
            continue
        url = safe_result_url(absolute)
        if not url or len(url) > LINK_CHARS or url in seen:
            continue
        seen.add(url)
        links.append(url)
        if len(links) >= MAX_LINKS:
            break
    return links


def extract(body: bytes, *, content_type: str, charset: str, base_url: str):
    """`(title, text, links)` of a fetched page."""
    text = _decode(body, charset)
    if content_type == "text/plain":
        return "", _collapse(text), []
    try:
        doc = _parse_html(text)
    except (lxml.etree.ParserError, ValueError):
        return "", "", []
    links = _links(doc, base_url)
    title_el = doc.find(".//title")
    title = _collapse(" ".join(title_el.itertext()))[:TITLE_CHARS] if title_el is not None else ""
    try:
        summary = _SafeDocument(text).summary(html_partial=True)
        content = html_to_text(summary)
    except Exception:  # noqa: BLE001 -- readability gave up: fall back to the body text
        content = ""
    if not content:
        body_el = doc.find(".//body")
        out: list = []
        _walk(body_el if body_el is not None else doc, out)
        content = _collapse("".join(out))
    return title, content, links


def result_limit(context=None) -> int:
    """The result cap of one fetch: `CONNECTOR_RESULT_MAX_CHARS`, or -- for
    the `/öğren` learn path's opt-in (Phase 18 D4,
    `ToolCallContext.result_max_chars`) -- that value capped at
    `SKILLS_LEARN_SOURCE_MAX_CHARS` (40 000)."""
    wanted = int(getattr(context, "result_max_chars", 0) or 0)
    if wanted > 0:
        return min(wanted, int(settings.SKILLS_LEARN_SOURCE_MAX_CHARS))
    return int(settings.CONNECTOR_RESULT_MAX_CHARS)


def _fit(result: dict, limit: int | None = None) -> dict:
    """Cut `text` so the whole result, serialised exactly as the read
    pipeline does, fits `limit` (default `CONNECTOR_RESULT_MAX_CHARS`;
    nothing is cut mid-JSON later)."""
    limit = int(settings.CONNECTOR_RESULT_MAX_CHARS) if limit is None else int(limit)

    def size(value):
        return len(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))

    while size(result) > limit:
        text = result["text"]
        if not text:
            # Only the links are left to give up.
            if not result["links"]:
                break
            result = {**result, "links": result["links"][:-1]}
            continue
        overshoot = size(result) - limit
        keep = max(0, len(text) - max(overshoot, 16) - 1)
        result = {**result, "text": text[:keep].rstrip() + "…" if keep else "", "truncated": True}
    return result


def read_page(url, *, timeout=DEADLINE_SECONDS, limit=None) -> dict:
    """Fetch and extract: the structured result of one `web_fetch`, fitted
    to `limit` (`result_limit`)."""
    page = fetch_page(url, timeout=timeout)
    if "redirected_to" in page:
        return {
            "url": page["url"],
            "redirected_to": page["redirected_to"],
            "title": "",
            "text": "",
            "links": [page["redirected_to"]],
            "truncated": False,
        }
    title, text, links = extract(
        page["body"],
        content_type=page["content_type"],
        charset=page["charset"],
        base_url=page["url"],
    )
    return _fit(
        {
            "url": page["url"],
            "title": title,
            "text": text,
            "links": links,
            "truncated": False,
        },
        limit,
    )


def call(*, arguments, schema_sha256, timeout, workspace, context=None):
    """The `fetch` operation of the `web` bridge. `context` carries only the
    learn path's `result_max_chars` opt-in (Phase 18 D4)."""
    if schema_sha256 != shape_pin():
        raise ConnectorError("pin_mismatch")
    if workspace is None:
        raise ConnectorError("not_allowed")
    url = arguments.get("url", "")
    split_fetch_url(url)  # a refused URL never spends the budget
    _take_rate_slot(workspace)
    result = read_page(url, timeout=timeout, limit=result_limit(context))
    return CallResult(texts=(), structured=result, is_error=False, dropped_blocks=0, listing=None)
