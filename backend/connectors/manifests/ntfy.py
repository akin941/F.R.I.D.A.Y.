"""ntfy -- push notifications to the owner's phone (Phase 15 branch 6).

A declarative HTTP bridge (`connectors.bridges.http`, ADR-010 amendments
D3 and branch 5) with one **gated write**: `ntfy_publish` posts a message
to one ntfy.sh topic as JSON (`POST https://ntfy.sh/`). Every publish is a
card on `/approvals`; nothing is sent until the owner approves it over the
web, and an unattended flow can only propose the card (ADR-019).

On the public ntfy.sh server a topic name works like a password -- anyone
who knows it can read and post -- so the owner picks a long, random one
and subscribes to it in the ntfy app. Personal data class, personal
workspaces only. No read: Friday never fetches anything from ntfy.
"""

from rest_framework import serializers

from connectors.bridges.http import HttpBridge, HttpOperation
from connectors.manifest import (
    KIND_NATIVE,
    STATUS_ACTIVE,
    TOOL_WRITE,
    WORKSPACE_PERSONAL,
    ConnectorManifest,
    ToolPolicy,
)
from core.channels import CHANNEL_WEB

PRIORITIES = ("1", "2", "3", "4", "5")


class PublishArgs(serializers.Serializer):
    topic = serializers.RegexField(r"\A[A-Za-z0-9_-]{8,64}\Z")
    message = serializers.CharField(min_length=1, max_length=4000)
    title = serializers.CharField(max_length=200, required=False, allow_blank=True)
    priority = serializers.ChoiceField(choices=PRIORITIES, required=False, default="3")

    def validate(self, attrs):
        # ntfy's message limit is in bytes (~4 KB); Turkish text is longer
        # in UTF-8 than in characters.
        if len(attrs["message"].encode("utf-8")) > 4000:
            raise serializers.ValidationError({"message": "at most 4000 bytes"})
        attrs["priority"] = int(attrs["priority"])
        return attrs


def render_publish(arguments):
    """Decision-dialog rows: exactly what is posted."""
    return [
        {"label": "Sunucu", "value": "ntfy.sh (herkese açık)"},
        {"label": "Konu (topic)", "value": arguments["topic"]},
        {"label": "Başlık", "value": arguments.get("title") or "—"},
        {"label": "Mesaj", "value": arguments["message"]},
        {"label": "Öncelik", "value": str(arguments.get("priority", 3))},
    ]


PUBLISH = HttpOperation(
    server_tool="publish",
    host="ntfy.sh",
    path="/",
    method="POST",
    body={
        "topic": "arg:topic",
        "message": "arg:message",
        "title": "arg:title",
        "priority": "arg:priority",
    },
    projection={"id": "id", "time": "time"},
    max_bytes=16_384,
    cache_seconds=0,
)

BRIDGE = HttpBridge((PUBLISH,), server_name="ntfy")

# sha256 of the operation's declared shape (a test keeps them equal).
PUBLISH_PIN = "1454aa5380489440473f78e1bb590bc62ab82ac7f8716fb83e637def332c0c9d"

MANIFEST = ConnectorManifest(
    name="ntfy",
    version=1,
    display_name="ntfy (telefon bildirimi)",
    kind=KIND_NATIVE,
    status=STATUS_ACTIVE,
    data_class="personal",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset({CHANNEL_WEB}),
    tools=(
        ToolPolicy(
            name="ntfy_publish",
            server_tool="publish",
            kind=TOOL_WRITE,
            description=(
                "Send a push notification to the owner's phone through an ntfy.sh topic "
                "(title, message, priority 1-5). Needs the owner's approval each time."
            ),
            argument_serializer=PublishArgs,
            schema_sha256=PUBLISH_PIN,
            gate_name="ntfy_publish",
            renderer=render_publish,
            label="Telefon bildirimi",
            records_work_log=False,
            # The chat router and a flow's approval step draft the card with
            # exact arguments (validated by `PublishArgs`); personal class,
            # so drafting runs on personal-data providers only.
            draft_arguments=True,
        ),
    ),
)
