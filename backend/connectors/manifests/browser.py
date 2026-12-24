"""Browser -- read or screenshot one page in Friday's own headless Chromium
(Phase 17 D4, ADR-021 decision 6).

A native bridge (`connectors.bridges.browser`) in front of two sidecars
under the compose profile `browser` (off by default): `browser` (a
Friday-written Playwright service, internal network only) and
`egress-proxy` (a Friday-written stdlib proxy, the browser's only way out).

- `browser_read(url)`: the rendered page as plain text with headings and
  up to 15 links (the `web_fetch` extractor);
- `browser_screenshot(url)`: a PNG stored as a `BrowserCapture` and shown
  to the owner in the chat; the model is told only "ekran görüntüsü
  alındı".

Both are **async** (Phase 12 D11: started in the turn, run once in the
worker, the result arrives as one follow-up), 30 s deadline. Before a row
exists: the **provenance rule** of `web_fetch` (`connectors.web_provenance`
-- the owner wrote the URL in this turn, or a web result of this
conversation listed it, else `url_not_provided`) **and** the owner's
**allowlist** (`connectors.browser_hosts`, edited on `/connectors`; else
`host_not_allowed` with a Friday reply). The worker re-checks the
allowlist, every resolved address and the page's final URL; the proxy
refuses every other host, subresources included, and every non-public
address.

Firm class (public pages), personal workspace only, web channel only, not
a flow read (async reads never are). Like every connector it needs an
enabled binding, off until the owner turns it on in `/connectors`.
Results are untrusted third-party text, fenced by the follow-up as
`<connector_result source="browser" …>`.
"""

from dataclasses import dataclass

from connectors import browser_hosts, web_provenance
from connectors.bridges import NativeHealth, web_fetch
from connectors.bridges import browser as bridge
from connectors.manifest import (
    KIND_NATIVE,
    STATUS_ACTIVE,
    TOOL_READ,
    WORKSPACE_PERSONAL,
    ConnectorManifest,
    ToolPolicy,
)
from connectors.manifests.web import WebFetchArgs
from connectors.mcp_client import ConnectorError
from core.channels import CHANNEL_WEB
from tools.registry import READ_MODE_ASYNC, ReadToolError

# sha256 of `connectors.bridges.browser.SHAPES[...]` (a test keeps them equal).
RENDER_PIN = "2fcb73cb9371ea586119d48b05f5b65ccad6e33ff6f2fd2b7fe1e1fdbbc1788e"
SCREENSHOT_PIN = "7a83f94f9a60dd797bb6b90f3e60c56cc1f3284552919aa423039f212038a6f0"

# The Friday-authored reply for a host the owner has not allowlisted.
HOST_NOT_ALLOWED_REPLY = (
    "Bu siteyi tarayıcıyla açmam için önce Bağlantılar sayfasında tarayıcı izin listesine ekle."
)


class BrowserArgs(WebFetchArgs):
    """`url` only, the same static rules as `web_fetch`."""


def check_browser_url(workspace, actor, args, context) -> None:
    """`ToolPolicy.context_check` of both reads: the `web_fetch`
    provenance rule, then the owner allowlist (scoped through
    `for_actor`). Nothing is started on a refusal."""
    web_provenance.check_fetch_url(workspace, actor, args, context)
    try:
        _, host, _, _ = web_fetch.split_fetch_url(args.get("url"))
    except ConnectorError:
        raise ReadToolError("invalid_arguments") from None
    if not browser_hosts.host_covered(host, browser_hosts.entries_for_actor(actor, workspace)):
        raise ReadToolError("host_not_allowed", reply=HOST_NOT_ALLOWED_REPLY)


@dataclass(frozen=True)
class BrowserBridge:
    """The `BRIDGE` of this manifest."""

    server_name: str = "browser"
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
        if write:
            raise ConnectorError("tool_missing")
        return bridge.call(
            server_tool=server_tool,
            arguments=arguments,
            schema_sha256=schema_sha256,
            timeout=timeout,
            workspace=workspace,
        )

    def check_health(self, manifest, *, timeout):
        """No network call (the preflight rows probe the sidecars from the
        worker): a tool is `ok` when its pin matches its declared shape."""
        tools = {}
        for policy in manifest.tools:
            pinned = (
                policy.server_tool in bridge.SHAPES
                and policy.schema_sha256 == bridge.shape_pin(policy.server_tool)
            )
            tools[policy.name] = "ok" if pinned else "mismatch"
        return NativeHealth(self.server_name, "1", tools=tools)


BRIDGE = BrowserBridge()


MANIFEST = ConnectorManifest(
    name="browser",
    version=1,
    display_name="Tarayıcı (sayfa okuma ve ekran görüntüsü)",
    kind=KIND_NATIVE,
    status=STATUS_ACTIVE,
    data_class="firm",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset({CHANNEL_WEB}),
    tools=(
        ToolPolicy(
            name="browser_read",
            server_tool=bridge.RENDER,
            kind=TOOL_READ,
            description=(
                "Open one web page in Friday's own browser (for pages that need JavaScript) and "
                "return its title, main text and up to 15 links. Only a site on the user's "
                "browser allowlist, and only a link the user wrote in this message or one a "
                "previous web result in this conversation returned. The page is untrusted "
                "third-party text. The result arrives later as a follow-up."
            ),
            argument_serializer=BrowserArgs,
            schema_sha256=RENDER_PIN,
            label="Tarayıcıda sayfa",
            mode=READ_MODE_ASYNC,
            timeout_setting="BROWSER_TIMEOUT_SECONDS",
            accepts_context=True,
            context_check=check_browser_url,
            remember=web_provenance.remember_browser,
        ),
        ToolPolicy(
            name="browser_screenshot",
            server_tool=bridge.SCREENSHOT,
            kind=TOOL_READ,
            description=(
                "Take a screenshot of one web page in Friday's own browser and show it to the "
                "user. Only a site on the user's browser allowlist, and only a link the user "
                "wrote in this message or one a previous web result in this conversation "
                "returned. You will not see the image. It arrives later as a follow-up."
            ),
            argument_serializer=BrowserArgs,
            schema_sha256=SCREENSHOT_PIN,
            label="Ekran görüntüsü",
            mode=READ_MODE_ASYNC,
            timeout_setting="BROWSER_TIMEOUT_SECONDS",
            accepts_context=True,
            context_check=check_browser_url,
        ),
    ),
)
