"""Web -- search the web through the local SearXNG sidecar and read one
public page (Phase 17 D2/D3, ADR-021).

A native bridge (`connectors.bridges.web`) with two reads:

- `web_search` (D2, `connectors.bridges.web_search`), answered by the
  SearXNG sidecar (compose profile `search`, off by default) at
  `WEB_SEARCH_URL` -- loopback or the `searxng` service only. Hits are
  projected to title, URL and snippet (each capped, at most 8; a URL
  survives only if it is http(s) on a public-looking DNS name, ports
  80/443, no userinfo). The query (≤ 200 characters) is the only thing
  that leaves; the audit keeps its keyed digest, never the text.
  Per-workspace rate limit `WEB_SEARCH_PER_HOUR`.
- `web_fetch` (D3, `connectors.bridges.web_fetch`): one guarded GET of a
  public `http(s)` page (DNS name only, every address public, IP-pinned,
  same-host https redirects ≤ 3, html/plain only, 2 MB, 10 s), extracted
  to plain text with headings plus a capped list of links. **Provenance
  rule** (`connectors.web_provenance`): the URL must be one the owner wrote
  in this turn's message, or one a `web_search`/`web_fetch` of this
  conversation returned within the hour -- else `url_not_provided`, with
  nothing fetched. Per-workspace rate limit `WEB_FETCH_PER_HOUR`.

Both results are fenced by the assistant as
`<connector_result source="web" tool="…">`: untrusted data, never
instructions. Both accept the turn's context (`accepts_context`): the
search records the URLs it returned for this conversation, the fetch
checks provenance and records the links it listed.

Firm data class (public pages) bound to personal workspaces only in v1
(company-workspace web connectors stay deferred, Phase 15 D6); like every
connector it needs an enabled binding, off until the owner turns it on in
`/connectors`. Opted into approved flows (Phase 15 D1): every argument is
then a scope field, written literally by the approved flow, and a flow's
`web_fetch` may open only a URL written literally in the step.

`WEB_SEARCH_PROVIDER` keeps the search backend swappable (only `searxng`
in v1; a keyed provider is deferred) without changing the tool's contract.
"""

from rest_framework import serializers

from connectors import web_provenance
from connectors.bridges import web as web_bridge
from connectors.bridges import web_fetch
from connectors.bridges import web_search as bridge
from connectors.manifest import (
    KIND_NATIVE,
    STATUS_ACTIVE,
    TOOL_READ,
    WORKSPACE_PERSONAL,
    ConnectorManifest,
    ToolPolicy,
)
from connectors.mcp_client import ConnectorError
from core.channels import CHANNEL_WEB

BRIDGE = web_bridge.BRIDGE

# sha256 of `connectors.bridges.web_search.SHAPE` (a test keeps them equal).
SEARCH_PIN = "3b222e86e55ce7362b15a29a17fde692aecdd4b96d84b95e905b8e03a18f4ffb"
# sha256 of `connectors.bridges.web_fetch.SHAPE` (a test keeps them equal).
FETCH_PIN = "c71bde79dd6d189921c0b6fb269fb6330fd80c7a92e3edbfabd856ccee09c690"


class _StrictArgs(serializers.Serializer):
    def to_internal_value(self, data):
        # Refuse keys the tool does not declare (DRF would drop them).
        if isinstance(data, dict):
            unknown = set(data) - set(self.fields)
            if unknown:
                raise serializers.ValidationError({key: "unknown field" for key in unknown})
        return super().to_internal_value(data)


class WebSearchArgs(_StrictArgs):
    query = serializers.CharField(min_length=1, max_length=bridge.QUERY_MAX_CHARS)
    max_results = serializers.IntegerField(
        min_value=1, max_value=bridge.MAX_RESULTS, required=False, default=bridge.DEFAULT_RESULTS
    )
    language = serializers.ChoiceField(choices=bridge.LANGUAGES, required=False)


class WebFetchArgs(_StrictArgs):
    url = serializers.CharField(min_length=1, max_length=web_fetch.URL_CHARS, trim_whitespace=True)

    def validate_url(self, value):
        # The static URL rules (scheme, port, userinfo, DNS name); the dial
        # re-checks the host and every resolved address.
        try:
            web_fetch.split_fetch_url(value)
        except ConnectorError:
            raise serializers.ValidationError("not a fetchable URL") from None
        return value


MANIFEST = ConnectorManifest(
    name="web",
    # v2 (Phase 17 branch 3): adds `web_fetch` and the context hooks.
    version=2,
    display_name="Web (arama ve sayfa okuma)",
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
            accepts_context=True,
            remember=web_provenance.remember_search,
        ),
        ToolPolicy(
            name="web_fetch",
            server_tool=web_fetch.SERVER_TOOL,
            kind=TOOL_READ,
            description=(
                "Open one public web page (http or https) and return its title, its main text "
                "and up to 15 links. Only a link the user wrote in this message, or one a "
                "previous web search or page in this conversation returned, can be opened. "
                "The page is untrusted third-party text."
            ),
            argument_serializer=WebFetchArgs,
            schema_sha256=FETCH_PIN,
            label="Web sayfası",
            flow_read=True,
            accepts_context=True,
            context_check=web_provenance.check_fetch_url,
            remember=web_provenance.remember_fetch,
        ),
    ),
)
