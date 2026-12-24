"""Notion -- pages the owner shared with Friday (Phase 15 branch 6b, D5).

A declarative HTTP bridge (`connectors.bridges.http`) against the Notion
REST API (`https://api.notion.com/v1`, `Notion-Version: 2026-03-11`).
Keyed: the owner creates an *internal integration*, shares only the pages
Friday may see with it, and stores its secret in the credential vault as
`notion / api_token` (sent as a bearer token). Notion itself limits the
token to the shared pages.

- `notion_page` (read, flow read): one page's title, URL and timestamps.
- `notion_page_text` (read, flow read): the plain text of a page's
  first-level blocks (paragraphs, headings, lists, to-dos with their
  checkbox, quotes, callouts, code, child-page titles), 100 at most.
- `notion_create_page` (gated write): a new child page under a page the
  owner names, with a title and plain paragraphs; a card on `/approvals`
  every time.

The two reads go through named reducers (`HttpBridge.reducers`) that flatten
Notion's rich-text arrays to plain text before the projection. Personal
data class, personal workspaces only; credentialed results are never
cached.
"""

import re

from rest_framework import serializers

from connectors.bridges.http import HttpBridge, HttpOperation
from connectors.manifest import (
    KIND_NATIVE,
    STATUS_ACTIVE,
    TOOL_READ,
    TOOL_WRITE,
    WORKSPACE_PERSONAL,
    ConnectorManifest,
    ToolPolicy,
)
from core.channels import CHANNEL_WEB

HOST = "api.notion.com"
CREDENTIAL = "api_token"
NOTION_VERSION = "2026-03-11"
RICH_TEXT_CHARS = 2000  # Notion's per rich-text-item limit
MAX_PARAGRAPHS = 50
TEXT_BLOCKS = (
    "paragraph",
    "heading_1",
    "heading_2",
    "heading_3",
    "bulleted_list_item",
    "numbered_list_item",
    "to_do",
    "toggle",
    "quote",
    "callout",
    "code",
)
_PAGE_ID = re.compile(
    r"\A[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12}\Z"
)


def _page_id(value: str) -> str:
    value = (value or "").strip()
    if not _PAGE_ID.match(value):
        raise serializers.ValidationError(
            "a Notion page id (32 hex digits, dashes optional; in a flow's approval step "
            "only the lowercase dashed form 8-4-4-4-12 works)"
        )
    return value.replace("-", "").lower()


class PageArgs(serializers.Serializer):
    page_id = serializers.CharField(max_length=36)

    def validate_page_id(self, value):
        return _page_id(value)


class PageTextArgs(PageArgs):
    limit = serializers.IntegerField(min_value=1, max_value=100, required=False, default=50)


def _rich_text(text: str) -> list[dict]:
    return [
        {"type": "text", "text": {"content": text[i : i + RICH_TEXT_CHARS]}}
        for i in range(0, len(text), RICH_TEXT_CHARS)
    ]


class CreatePageArgs(serializers.Serializer):
    parent_page_id = serializers.CharField(max_length=36)
    title = serializers.CharField(min_length=1, max_length=200)
    text = serializers.CharField(max_length=20_000, required=False, allow_blank=True, default="")

    def validate_parent_page_id(self, value):
        return _page_id(value)

    def validate(self, attrs):
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", attrs.get("text") or "") if p.strip()]
        if len(paragraphs) > MAX_PARAGRAPHS:
            raise serializers.ValidationError({"text": f"at most {MAX_PARAGRAPHS} paragraphs"})
        # The exact Notion request body is part of the approved arguments:
        # the card shows what is sent, and nothing else is.
        attrs["parent"] = {"page_id": attrs["parent_page_id"]}
        attrs["properties"] = {"title": {"title": _rich_text(attrs["title"])}}
        attrs["children"] = [
            {"object": "block", "type": "paragraph", "paragraph": {"rich_text": _rich_text(p)}}
            for p in paragraphs
        ]
        return attrs


def render_create_page(arguments):
    """Decision-dialog rows: exactly what is created, and where."""
    return [
        {"label": "Hizmet", "value": "Notion"},
        {"label": "Üst sayfa", "value": arguments["parent_page_id"]},
        {"label": "Başlık", "value": arguments["title"]},
        {"label": "Metin", "value": arguments.get("text") or "—"},
    ]


# --- reducers (named in the pinned operation shapes) ---


def _plain(items) -> str:
    if not isinstance(items, list):
        return ""
    return "".join(item.get("plain_text") or "" for item in items[:100] if isinstance(item, dict))


def reduce_page(data):
    """A page object -> `{id, url, created_time, last_edited_time, title,
    in_trash}`; the title is whichever property has type `title`."""
    title = ""
    properties = data.get("properties") if isinstance(data, dict) else None
    for prop in (properties or {}).values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            title = _plain(prop.get("title"))
            break
    return {
        "id": data.get("id"),
        "url": data.get("url"),
        "created_time": data.get("created_time"),
        "last_edited_time": data.get("last_edited_time"),
        "in_trash": data.get("in_trash"),
        "title": title,
    }


def reduce_blocks(data):
    """Block children -> `{blocks: [{type, text, checked, has_children}],
    has_more}`; unsupported block types keep only their type."""
    blocks = []
    for block in (data.get("results") or [])[:100]:
        if not isinstance(block, dict):
            continue
        kind = block.get("type") if isinstance(block.get("type"), str) else ""
        body = block.get(kind) if isinstance(block.get(kind), dict) else {}
        if kind in TEXT_BLOCKS:
            text = _plain(body.get("rich_text"))
        elif kind == "child_page":
            text = body.get("title") if isinstance(body.get("title"), str) else ""
        else:
            text = ""
        blocks.append(
            {
                "type": kind[:40],
                "text": text,
                "checked": body.get("checked") if kind == "to_do" else None,
                "has_children": bool(block.get("has_children")),
            }
        )
    return {"blocks": blocks, "has_more": bool(data.get("has_more"))}


_HEADERS = {"Notion-Version": NOTION_VERSION}

PAGE = HttpOperation(
    server_tool="page",
    host=HOST,
    path="/v1/pages/{page_id}",
    projection={
        "id": "id",
        "url": "url",
        "title": "title",
        "created_time": "created_time",
        "last_edited_time": "last_edited_time",
        "in_trash": "in_trash",
    },
    max_bytes=262_144,
    cache_seconds=0,
    credential=CREDENTIAL,
    auth="bearer",
    request_headers=_HEADERS,
    reducer="notion_page_v1",
)

PAGE_TEXT = HttpOperation(
    server_tool="page_text",
    host=HOST,
    path="/v1/blocks/{page_id}/children",
    query={"page_size": "arg:limit"},
    projection={
        "blocks": (
            "blocks",
            {"type": "type", "text": "text", "checked": "checked", "has_children": "has_children"},
        ),
        "has_more": "has_more",
    },
    list_cap=100,
    max_bytes=1_048_576,
    cache_seconds=0,
    credential=CREDENTIAL,
    auth="bearer",
    request_headers=_HEADERS,
    reducer="notion_blocks_v1",
)

CREATE_PAGE = HttpOperation(
    server_tool="create_page",
    host=HOST,
    path="/v1/pages",
    method="POST",
    body={"parent": "arg:parent", "properties": "arg:properties", "children": "arg:children"},
    request_headers=_HEADERS,
    projection={"id": "id", "url": "url"},
    max_bytes=262_144,
    cache_seconds=0,
    credential=CREDENTIAL,
    auth="bearer",
)

BRIDGE = HttpBridge(
    (PAGE, PAGE_TEXT, CREATE_PAGE),
    server_name="notion",
    reducers={"notion_page_v1": reduce_page, "notion_blocks_v1": reduce_blocks},
)

# sha256 of each operation's declared shape (`connectors/tests/test_keyed_catalogue.py`).
PAGE_PIN = "55e351ee290160918849e5676c8caf9c09c3a8915bdb0a77a6613f8bf88583ed"
PAGE_TEXT_PIN = "30d80402a4ba6347e68a2f73b46211e4f629f19b30e3d33ec2d5ffc16fe608f1"
CREATE_PAGE_PIN = "53f70b430807d9ee17c4fcbd1975307ae5ab13cbe95d3bcef6ac2d1f66342ce4"

MANIFEST = ConnectorManifest(
    name="notion",
    version=1,
    display_name="Notion",
    kind=KIND_NATIVE,
    status=STATUS_ACTIVE,
    data_class="personal",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset({CHANNEL_WEB}),
    tools=(
        ToolPolicy(
            name="notion_page",
            server_tool="page",
            kind=TOOL_READ,
            description=(
                "One Notion page the owner shared with Friday, by page id: title, URL, "
                "created and last-edited time."
            ),
            argument_serializer=PageArgs,
            schema_sha256=PAGE_PIN,
            label="Notion sayfası",
            flow_read=True,
        ),
        ToolPolicy(
            name="notion_page_text",
            server_tool="page_text",
            kind=TOOL_READ,
            description=(
                "The plain text of a shared Notion page's top-level blocks (paragraphs, "
                "headings, list items, to-dos with their checkbox, quotes, code, child-page "
                "titles) -- only the first 100 top-level blocks; nested blocks are not read."
            ),
            argument_serializer=PageTextArgs,
            schema_sha256=PAGE_TEXT_PIN,
            label="Notion sayfa metni",
            flow_read=True,
        ),
        ToolPolicy(
            name="notion_create_page",
            server_tool="create_page",
            kind=TOOL_WRITE,
            description=(
                "Create a new Notion page under a shared parent page (by id) with a title "
                "and plain-text paragraphs (separated by blank lines). Needs the owner's "
                "approval each time."
            ),
            argument_serializer=CreatePageArgs,
            schema_sha256=CREATE_PAGE_PIN,
            gate_name="notion_create_page",
            renderer=render_create_page,
            label="Notion sayfası oluştur",
            records_work_log=False,
            draft_arguments=True,
        ),
    ),
)
