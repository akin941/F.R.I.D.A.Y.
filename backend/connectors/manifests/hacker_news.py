"""Hacker News -- front page and story search via HN Search by Algolia
(Phase 15 D4).

A declarative HTTP bridge (`connectors.bridges.http`, ADR-010 amendment
2026-12-04): one keyless GET per read to `hn.algolia.com` (the official
HN search API), public data. Firm data class bound to personal workspaces
only in v1 (Phase 15 D6). A search query leaves Friday as a URL parameter
to Algolia. Reads only, opted into approved flows (Phase 15 D1).
"""

from rest_framework import serializers

from connectors.bridges.http import HttpBridge, HttpOperation
from connectors.manifest import (
    KIND_NATIVE,
    STATUS_ACTIVE,
    TOOL_READ,
    WORKSPACE_PERSONAL,
    ConnectorManifest,
    ToolPolicy,
)
from core.channels import CHANNEL_WEB
from tools.registry import PollItems

STORY = {
    "title": "title",
    "url": "url",
    "points": "points",
    "comments": "num_comments",
    "author": "author",
    "created_at": "created_at",
    "id": "objectID",
}


class FrontPageArgs(serializers.Serializer):
    limit = serializers.IntegerField(min_value=1, max_value=30, required=False, default=10)


class SearchArgs(serializers.Serializer):
    query = serializers.CharField(min_length=2, max_length=120)
    limit = serializers.IntegerField(min_value=1, max_value=30, required=False, default=10)


FRONT_PAGE = HttpOperation(
    server_tool="front_page",
    host="hn.algolia.com",
    path="/api/v1/search",
    query={"tags": "front_page", "hitsPerPage": "arg:limit"},
    projection={"stories": ("hits", STORY)},
    list_cap=30,
    max_bytes=262_144,
    cache_seconds=300,
)

SEARCH = HttpOperation(
    server_tool="search",
    host="hn.algolia.com",
    path="/api/v1/search",
    query={"query": "arg:query", "tags": "story", "hitsPerPage": "arg:limit"},
    projection={"stories": ("hits", STORY)},
    list_cap=30,
    max_bytes=262_144,
    cache_seconds=300,
)

BRIDGE = HttpBridge((FRONT_PAGE, SEARCH), server_name="hn-algolia")

# Phase 20 D5: both reads list `stories` (at most 30, the projection cap and
# the serializer's limit maximum), each identified by its HN story id.
STORIES = PollItems(list_path="stories", key="id", max_items=30, limit_arg="limit")

FRONT_PAGE_PIN = "cfd5817479c30396db8092cbec1429bba98fa8bfbac1f3648f33d0a4c6bc4134"
SEARCH_PIN = "939921bf610fba7841356094d5a47a570d4c36ecedac7cb6ec1b2ca9e107ae33"

MANIFEST = ConnectorManifest(
    name="hacker_news",
    version=1,
    display_name="Hacker News",
    kind=KIND_NATIVE,
    status=STATUS_ACTIVE,
    data_class="firm",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset({CHANNEL_WEB}),
    tools=(
        ToolPolicy(
            name="hn_front_page",
            server_tool="front_page",
            kind=TOOL_READ,
            description=(
                "The stories on the Hacker News front page right now (title, link, points, "
                "comment count, author, time), up to 30."
            ),
            argument_serializer=FrontPageArgs,
            schema_sha256=FRONT_PAGE_PIN,
            label="Hacker News",
            flow_read=True,
            # Phase 20 D5: a poll trigger may watch it (the story id).
            poll_items=STORIES,
        ),
        ToolPolicy(
            name="hn_search",
            server_tool="search",
            kind=TOOL_READ,
            description=(
                "Search Hacker News stories by words (title, link, points, comment count, "
                "author, time), up to 30, most relevant first."
            ),
            argument_serializer=SearchArgs,
            schema_sha256=SEARCH_PIN,
            label="Hacker News arama",
            flow_read=True,
            poll_items=STORIES,
        ),
    ),
)
