"""Committed connector manifests (ADR-010 decision 3, brief D3).

`BUILTIN` names every manifest module in this package; `load_builtin()`
registers them at startup (`ConnectorsConfig.ready`). A new connector is a
new module here, its name added to `BUILTIN`, its governance twin
`docs/mcp/<name>.md` and its row in `docs/mcp/allowlist.md` -- one reviewed
commit (`connectors/tests/test_manifests.py` checks all four stay in step).
"""

from importlib import import_module

from connectors.manifest import get_manifest, register_manifest

BUILTIN = (
    "browser",
    # Phase 16 N2: vault-only stubs for the channel secrets (status `stub`).
    "channel_discord",
    "channel_email",
    "channel_signal",
    "channel_slack",
    "channel_telegram",
    "external_installation",
    "feeds",
    "github",
    "google",
    "hacker_news",
    "home_assistant",
    "n8n",
    "notion",
    "ntfy",
    "todoist",
    "weather",
    "web",
    "wikipedia",
)


def check_http_policies(manifest, bridge):
    """Phase 15 branch 5: on a declarative HTTP bridge every read policy
    names a GET operation and every write policy a POST (a read can never
    reach a POST, which would skip the approval gate)."""
    from connectors.bridges.http import HttpBridge
    from connectors.manifest import TOOL_WRITE

    if not isinstance(bridge, HttpBridge):
        return
    for policy in manifest.tools:
        op = bridge.operation(policy.server_tool)
        if op is None:
            raise ValueError(f"{manifest.name}.{policy.name}: no such operation")
        if (policy.kind == TOOL_WRITE) != (op.method == "POST"):
            raise ValueError(f"{manifest.name}.{policy.name}: kind and method disagree")


def load_builtin():
    for name in BUILTIN:
        module = import_module(f"connectors.manifests.{name}")
        manifest = module.MANIFEST
        check_http_policies(manifest, getattr(module, "BRIDGE", None))
        if get_manifest(manifest.name) is None:
            register_manifest(manifest)
