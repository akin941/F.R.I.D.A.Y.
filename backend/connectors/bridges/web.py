"""The `web` connector's bridge (Phase 17, ADR-021): one native bridge
for its two reads, each with its own declared shape and pin.

- `search` -> `connectors.bridges.web_search` (D2, the SearXNG sidecar);
- `fetch` -> `connectors.bridges.web_fetch` (D3, one guarded page GET).

Reads only: a `write=True` call is refused (`tool_missing`), like an
unknown operation.
"""

from dataclasses import dataclass

from connectors.bridges import NativeHealth, web_fetch, web_search
from connectors.mcp_client import ConnectorError

OPERATIONS = {
    web_search.SERVER_TOOL: web_search,
    web_fetch.SERVER_TOOL: web_fetch,
}


@dataclass(frozen=True)
class WebBridge:
    """The `BRIDGE` of `connectors.manifests.web`."""

    server_name: str = "web"
    needs_workspace: bool = True
    # Phase 18 D4: the turn's `ToolCallContext` reaches `fetch` only (its
    # `result_max_chars` opt-in for `/öğren`); `search` never sees it.
    accepts_context: bool = True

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
        context=None,
    ):
        operation = OPERATIONS.get(server_tool)
        if operation is None or write:
            raise ConnectorError("tool_missing")
        if operation is web_fetch:
            return operation.call(
                arguments=arguments,
                schema_sha256=schema_sha256,
                timeout=timeout,
                workspace=workspace,
                context=context,
            )
        return operation.call(
            arguments=arguments,
            schema_sha256=schema_sha256,
            timeout=timeout,
            workspace=workspace,
        )

    def check_health(self, manifest, *, timeout):
        """No network call (the preflight row probes the sidecar): a tool
        is `ok` when its pin still matches its operation's declared
        shape."""
        tools = {}
        for policy in manifest.tools:
            operation = OPERATIONS.get(policy.server_tool)
            pinned = operation is not None and policy.schema_sha256 == operation.shape_pin()
            tools[policy.name] = "ok" if pinned else "mismatch"
        return NativeHealth(self.server_name, "1", tools=tools)


BRIDGE = WebBridge()
