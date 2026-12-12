"""Native bridges next to MCP manifests (ADR-010, brief D8/D9).

A `native` manifest has no MCP server: Friday calls the vendor's REST API
itself through a bridge object the manifest module exports as `BRIDGE`.
The read and write paths (`connectors.reads`, `connectors.writes`) stay the
same for both kinds -- serializer, scope check, snapshot, gate, audit --
and only the last hop differs: `call_tool` below dispatches to the MCP
client for `mcp` manifests and to the bridge for `native` ones.

A bridge implements:

- `call_tool(manifest, *, server_tool, arguments, schema_sha256, timeout)`
  -> `mcp_client.CallResult` (the same reduced shape an MCP call returns;
  `listing` is `None`), raising `mcp_client.ConnectorError` with `sent`
  set exactly like the MCP client (a write whose request reached the
  transport ends `unknown_outcome`, never re-sent);
- `check_health(manifest, *, timeout)` -> `NativeHealth`: the per-tool
  availability the pin beat records (`connectors.services`).
"""

from dataclasses import dataclass, field
from importlib import import_module

from connectors import mcp_client
from connectors.manifest import KIND_NATIVE


@dataclass(frozen=True)
class NativeHealth:
    """What a native bridge's health check found. `tools` maps every
    manifest tool name to a status (`ok` or a non-sticky refusal such as
    `scope_missing` / `scope_extra`); `error` is a closed-vocabulary code
    (`reconnect_required`, `not_configured`, ...) when the check itself
    failed, in which case `tools` is empty and nothing is re-enabled."""

    server_name: str
    server_version: str
    tools: dict = field(default_factory=dict)
    error: str = ""
    # Non-secret facts worth showing the owner (e.g. granted OAuth scopes).
    details: dict = field(default_factory=dict)


def get_bridge(manifest):
    """The bridge object of a native manifest (its module's `BRIDGE`)."""
    if manifest.kind != KIND_NATIVE:
        return None
    module_name = f"connectors.manifests.{manifest.name}"
    try:
        module = import_module(module_name)
    except ModuleNotFoundError as exc:
        # A native manifest without a committed module has no bridge: it
        # cannot be called (`not_configured`), never falls back to anything.
        if exc.name != module_name:
            raise
        return None
    return getattr(module, "BRIDGE", None)


def call_tool(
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
    """`context` (Phase 18 D4, a `tools.registry.ToolCallContext` or None)
    reaches only a bridge that declares `accepts_context` (the `web`
    bridge, for `web_fetch`'s `result_max_chars`); every other bridge and
    every MCP call is called exactly as before."""
    if manifest.kind == KIND_NATIVE:
        bridge = get_bridge(manifest)
        if bridge is None:
            raise mcp_client.ConnectorError("not_configured")
        if getattr(bridge, "accepts_context", False):
            return bridge.call_tool(
                manifest,
                server_tool=server_tool,
                arguments=arguments,
                schema_sha256=schema_sha256,
                timeout=timeout,
                workspace=workspace,
                write=write,
                context=context,
            )
        if getattr(bridge, "needs_workspace", False):
            # Phase 15 D3: a declarative HTTP bridge reads the workspace's
            # vault credential bound to this manifest (never another's).
            return bridge.call_tool(
                manifest,
                server_tool=server_tool,
                arguments=arguments,
                schema_sha256=schema_sha256,
                timeout=timeout,
                workspace=workspace,
                # Only `connectors.writes` passes write=True: a declarative
                # POST refuses any other caller (CLAUDE.md rule 4).
                write=write,
            )
        return bridge.call_tool(
            manifest,
            server_tool=server_tool,
            arguments=arguments,
            schema_sha256=schema_sha256,
            timeout=timeout,
        )
    return mcp_client.call_tool(
        manifest,
        server_tool=server_tool,
        arguments=arguments,
        schema_sha256=schema_sha256,
        timeout=timeout,
    )
