"""RSS / Atom feeds -- the `feeds` connector's bridge (Phase 15 D4).

The read names one of the owner's feeds (`connectors.Feed`); the URL is
never an argument. The fetch reuses the declarative HTTP executor
(`connectors.bridges.http.fetch`: the SSRF guard, pinned connection,
identity encoding, deadline, byte cap) with up to three https redirects
that may change host -- each new host is checked and resolved again, and
a feed never carries a credential. The XML is parsed with `defusedxml`
(no DTDs, no entities, no external references); RSS 2.0 `<item>` and Atom
`<entry>` are reduced to title, link, published and a plain-text summary
(HTML stripped, 500 characters), at most `limit` (≤ 20) items.
"""

import hashlib
import html
import json
import re
import time
from dataclasses import dataclass
from xml.etree.ElementTree import Element

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

from connectors.bridges import NativeHealth
from connectors.bridges import http as http_bridge
from connectors.mcp_client import CallResult, ConnectorError

XML_TYPES = (
    "application/rss+xml",
    "application/atom+xml",
    "application/xml",
    "text/xml",
    "application/rdf+xml",
)
MAX_BYTES = 1_048_576
MAX_ITEMS = 20
SUMMARY_CHARS = 500
TITLE_CHARS = 300
REDIRECTS = 3
ATOM = "{http://www.w3.org/2005/Atom}"
_TAG_RE = re.compile(r"<[^>]{0,2000}>")
_SPACE_RE = re.compile(r"\s+")

# The declared shape of the one operation; its sha256 is the manifest pin.
SHAPE = {
    "server_tool": "items",
    "source": "owner feed list (connectors.Feed), by name",
    "accept": list(XML_TYPES),
    "max_bytes": MAX_BYTES,
    "max_items": MAX_ITEMS,
    "summary_chars": SUMMARY_CHARS,
    "redirects": REDIRECTS,
    "fields": ["title", "link", "published", "summary"],
}


def shape_pin() -> str:
    material = json.dumps(SHAPE, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(material.encode()).hexdigest()


_OPERATION = http_bridge.HttpOperation(
    server_tool="items",
    host="feed.invalid",  # never used: the host comes from the owner's feed URL
    path="/",
    projection={"items": "items"},
    max_bytes=MAX_BYTES,
    cache_seconds=0,
    accept=XML_TYPES,
)


def _text(value, limit):
    if not value:
        return ""
    # Bounded before the regex: a hostile feed cannot make it scan 1 MB.
    plain = html.unescape(_TAG_RE.sub(" ", value[: limit * 8]))
    return _SPACE_RE.sub(" ", plain).strip()[:limit]


def _child_text(element: Element, *names) -> str:
    for name in names:
        child = element.find(name)
        if child is not None and (child.text or "").strip():
            return child.text.strip()
    return ""


def _atom_link(entry: Element) -> str:
    fallback = ""
    for link in entry.findall(f"{ATOM}link"):
        href = link.get("href", "")
        if link.get("rel", "alternate") == "alternate" and href:
            return href
        fallback = fallback or href
    return fallback


def _safe_link(value: str) -> str:
    value = (value or "").strip()
    return value[:2000] if value.startswith(("https://", "http://")) else ""


def parse_feed(body: bytes, limit: int) -> list[dict]:
    try:
        root = SafeET.fromstring(body, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (DefusedXmlException, SafeET.ParseError, ValueError, RecursionError):
        raise ConnectorError("protocol_error") from None
    items = []
    if root.tag == f"{ATOM}feed":
        for entry in root.findall(f"{ATOM}entry")[:limit]:
            items.append(
                {
                    "title": _text(_child_text(entry, f"{ATOM}title"), TITLE_CHARS),
                    "link": _safe_link(_atom_link(entry)),
                    "published": _child_text(entry, f"{ATOM}published", f"{ATOM}updated")[:64],
                    "summary": _text(
                        _child_text(entry, f"{ATOM}summary", f"{ATOM}content"), SUMMARY_CHARS
                    ),
                }
            )
        return items
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ConnectorError("protocol_error")
    for item in channel.findall("item")[:limit]:
        items.append(
            {
                "title": _text(_child_text(item, "title"), TITLE_CHARS),
                "link": _safe_link(_child_text(item, "link")),
                "published": _child_text(item, "pubDate")[:64],
                "summary": _text(_child_text(item, "description"), SUMMARY_CHARS),
            }
        )
    return items


@dataclass(frozen=True)
class FeedsBridge:
    """The `BRIDGE` of `connectors.manifests.feeds`."""

    server_name: str = "feeds"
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
        from connectors.feeds import FeedError, check_feed_url, live_feed

        if server_tool != "items" or write:
            raise ConnectorError("tool_missing")
        if schema_sha256 != shape_pin():
            raise ConnectorError("pin_mismatch")
        feed = live_feed(workspace, arguments.get("feed")) if workspace is not None else None
        if feed is None:
            raise ConnectorError("target_missing")
        try:
            # The guard re-resolves inside `fetch`; here only the shape.
            host, path, query = check_feed_url(feed.url, resolve=False)
        except FeedError:
            raise ConnectorError("not_allowed") from None
        http_bridge._take_rate_slot(manifest.name)
        deadline = time.monotonic() + max(1.0, float(timeout))
        params = http_bridge.httpx.QueryParams(query)
        _ctype, body = http_bridge.fetch(
            _OPERATION,
            host,
            path,
            params,
            headers={},
            deadline=deadline,
            cross_host_redirects=REDIRECTS,
        )
        limit = min(int(arguments.get("limit") or 10), MAX_ITEMS)
        items = parse_feed(body, limit)
        return CallResult(
            texts=(),
            structured={"feed": feed.name, "items": items},
            is_error=False,
            dropped_blocks=0,
            listing=None,
        )

    def check_health(self, manifest, *, timeout):
        tools = {
            policy.name: "ok" if policy.schema_sha256 == shape_pin() else "mismatch"
            for policy in manifest.tools
        }
        return NativeHealth(self.server_name, "1", tools=tools)


BRIDGE = FeedsBridge()
