"""Wikipedia -- page summaries (Phase 15 D4).

A declarative HTTP bridge (`connectors.bridges.http`, ADR-010 amendment
2026-12-04): one keyless GET to `<lang>.wikipedia.org`'s REST
`page/summary` (the language a closed list), at most two same-host
redirects (Wikipedia answers a redirect title with the canonical one).
Wikimedia's User-Agent policy: `FRIDAY_HTTP_USER_AGENT` (the owner may add
a contact; never set to the owner's name or email by Friday). Text is CC
BY-SA 4.0 -- every result carries the attribution and the page URL. Firm
data class bound to personal workspaces only in v1. Reads only, opted into
approved flows (Phase 15 D1).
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

LANGUAGES = ("tr", "en", "de", "fr", "es")
ATTRIBUTION = "Wikipedia (CC BY-SA 4.0)"


class SummaryArgs(serializers.Serializer):
    title = serializers.CharField(min_length=1, max_length=200)
    lang = serializers.ChoiceField(choices=LANGUAGES, required=False, default="tr")

    def validate_title(self, value):
        value = value.strip().replace(" ", "_")
        if value in (".", "..") or "/" in value or "\\" in value:
            raise serializers.ValidationError("not a page title")
        return value


SUMMARY = HttpOperation(
    server_tool="summary",
    host="{lang}.wikipedia.org",
    host_params={"lang": LANGUAGES},
    path="/api/rest_v1/page/summary/{title}",
    projection={
        "title": "title",
        "description": "description",
        "extract": "extract",
        "url": "content_urls.desktop.page",
        "type": "type",
    },
    max_bytes=131_072,
    cache_seconds=3_600,
    same_host_redirects=2,
    attribution=ATTRIBUTION,
)

BRIDGE = HttpBridge((SUMMARY,), server_name="wikipedia-rest")

SUMMARY_PIN = "9e1bcea34d80768ec41b2582d0468c8613d3de4709cdd148bb962eea79704e06"

MANIFEST = ConnectorManifest(
    name="wikipedia",
    version=1,
    display_name="Wikipedia",
    kind=KIND_NATIVE,
    status=STATUS_ACTIVE,
    data_class="firm",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset({CHANNEL_WEB}),
    tools=(
        ToolPolicy(
            name="wikipedia_summary",
            server_tool="summary",
            kind=TOOL_READ,
            description=(
                "The short summary of one Wikipedia article by its title (Turkish by default; "
                "en, de, fr, es also), with its description and link."
            ),
            argument_serializer=SummaryArgs,
            schema_sha256=SUMMARY_PIN,
            label="Wikipedia",
            flow_read=True,
        ),
    ),
)
