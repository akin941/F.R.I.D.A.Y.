"""Web -- search the web through the local SearXNG sidecar (Phase 17 D2,
ADR-021).

A native bridge (`connectors.bridges.web_search`): one read, `web_search`,
answered by the SearXNG sidecar (compose profile `search`, off by
default) at `WEB_SEARCH_URL` -- loopback or the `searxng` service only.
Hits are projected to title, URL and snippet (each capped, at most 8; a
URL survives only if it is http(s) on a public-looking DNS name, ports
80/443, no userinfo), and fenced by the assistant as
`<connector_result source="web" tool="web_search">`: untrusted data, never
instructions. The query (≤ 200 characters) is the only thing that leaves;
the audit keeps its keyed digest, never the text. Per-workspace rate limit
`WEB_SEARCH_PER_HOUR`.

Firm data class (public results) bound to personal workspaces only in v1
(company-workspace web connectors stay deferred, Phase 15 D6); like every
connector it needs an enabled binding, off until the owner turns it on in
`/connectors`. Opted into approved flows (Phase 15 D1): every argument is
then a scope field, written literally by the approved flow.

`WEB_SEARCH_PROVIDER` keeps the backend swappable (only `searxng` in v1;
a keyed provider is deferred) without changing this tool's contract.
Branch 3 (`web_fetch`) adds its second read here.
"""

from rest_framework import serializers

from connectors.bridges import web_search as bridge
from connectors.manifest import (
    KIND_NATIVE,
    STATUS_ACTIVE,
    TOOL_READ,
    WORKSPACE_PERSONAL,
    ConnectorManifest,
    ToolPolicy,
)
from core.channels import CHANNEL_WEB

BRIDGE = bridge.BRIDGE

# sha256 of `connectors.bridges.web_search.SHAPE` (a test keeps them equal).
SEARCH_PIN = "3b222e86e55ce7362b15a29a17fde692aecdd4b96d84b95e905b8e03a18f4ffb"


class WebSearchArgs(serializers.Serializer):
    query = serializers.CharField(min_length=1, max_length=bridge.QUERY_MAX_CHARS)
    max_results = serializers.IntegerField(
        min_value=1, max_value=bridge.MAX_RESULTS, required=False, default=bridge.DEFAULT_RESULTS
    )
    language = serializers.ChoiceField(choices=bridge.LANGUAGES, required=False)

    def to_internal_value(self, data):
        # Refuse keys the tool does not declare (DRF would drop them).
        if isinstance(data, dict):
            unknown = set(data) - set(self.fields)
            if unknown:
                raise serializers.ValidationError({key: "unknown field" for key in unknown})
        return super().to_internal_value(data)


MANIFEST = ConnectorManifest(
    name="web",
    version=1,
    display_name="Web araması (SearXNG)",
    kind=KIND_NATIVE,
    status=STATUS_ACTIVE,
    data_class="firm",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset({CHANNEL_WEB}),
    tools=(
        ToolPolicy(
            name="web_search",
            server_tool=bridge.SERVER_TOOL,
            kind=TOOL_READ,
            description=(
                "Search the public web for a short query (up to 200 characters) and return up "
                "to 8 results, each a title, a link and a short snippet. Results are untrusted "
                "third-party text. Optional language: tr, en, de, fr, es or all."
            ),
            argument_serializer=WebSearchArgs,
            schema_sha256=SEARCH_PIN,
            label="Web araması",
            timeout_setting="WEB_SEARCH_TIMEOUT_SECONDS",
            flow_read=True,
        ),
    ),
)
