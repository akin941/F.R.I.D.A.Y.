"""Feeds -- the owner's RSS/Atom feeds by name (Phase 15 D4).

A native bridge (`connectors.bridges.feeds`) over the declarative HTTP
executor: one read, `feed_items`, naming a feed the owner listed on
`/connectors` (`connectors.Feed`); the URL is never an argument, so
neither the chat router nor a flow can make Friday fetch an arbitrary
URL. Personal data class (the feed list reflects the owner's interests),
personal workspaces only. Opted into approved flows (Phase 15 D1).
"""

from rest_framework import serializers

from connectors.bridges import feeds as bridge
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

BRIDGE = bridge.BRIDGE

# sha256 of `connectors.bridges.feeds.SHAPE` (a test keeps them equal).
ITEMS_PIN = "a7438a99ba9381afa8679bcd3b4b3166bf2c94bf1527c6da6442eaf3a63e3f21"


class FeedItemsArgs(serializers.Serializer):
    feed = serializers.RegexField(r"\A[a-z][a-z0-9_]{0,63}\Z")
    limit = serializers.IntegerField(min_value=1, max_value=20, required=False, default=10)


MANIFEST = ConnectorManifest(
    name="feeds",
    version=1,
    display_name="Beslemeler (RSS/Atom)",
    kind=KIND_NATIVE,
    status=STATUS_ACTIVE,
    data_class="personal",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset({CHANNEL_WEB}),
    tools=(
        ToolPolicy(
            name="feed_items",
            server_tool="items",
            kind=TOOL_READ,
            description=(
                "The newest items (title, link, date, short summary) of one of the owner's "
                "RSS/Atom feeds, by the feed's name as listed on the connectors page."
            ),
            argument_serializer=FeedItemsArgs,
            schema_sha256=ITEMS_PIN,
            label="Besleme",
            flow_read=True,
            # Phase 20 D5: a poll trigger may watch it. The projection has no
            # entry id, so an item is identified by its (safe) link.
            poll_items=PollItems(list_path="items", key="link", max_items=20, limit_arg="limit"),
        ),
    ),
)
