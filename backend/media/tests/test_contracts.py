"""Phase 19 D1: `media` is a registered, linted, tested kernel app; it may
import only core, workspaces, audit, ai_core and `tools.registry`; only
`tools.purge` and `ops` may import it; and it joined the kernel-wide lists
(`lint-imports` enforces them; this test keeps anyone from quietly
narrowing one)."""

import tomllib
from pathlib import Path

from django.apps import apps

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
APPS = [
    "core",
    "accounts",
    "workspaces",
    "audit",
    "ai_core",
    "assistant",
    "memory",
    "knowledge",
    "tasks",
    "approvals",
    "tools",
    "agents",
    "skills",
    "integrations",
    "harness",
    "connectors",
    "deploys",
    "ops",
    "voice",
    "hud",
    "nodes",
    "proactive",
    "flows",
    "channels",
    "sandbox",
    "mcp_server",
    "intents",
    "journey",
    "attachments",
]
# `tools`: only `tools.registry` (every other tools module is forbidden by
# name); `accounts`: not on the brief's forbidden list (workspaces uses it).
MAY_IMPORT = {"core", "workspaces", "audit", "ai_core", "tools", "accounts"}
NEVER = {"assistant", "approvals", "connectors", "flows", "proactive", "memory", "skills"}
NEVER |= {"channels", "voice", "ops", "config"}


def _config():
    return tomllib.loads(PYPROJECT.read_text())


def _contracts():
    return _config()["tool"]["importlinter"]["contracts"]


def _pairs():
    pairs = set()
    for contract in _contracts():
        if contract["type"] == "forbidden":
            for source in contract["source_modules"]:
                for target in contract["forbidden_modules"]:
                    pairs.add((source, target))
    return pairs


def test_registered_linted_and_tested():
    assert apps.get_app_config("media").name == "media"
    config = _config()
    assert "media" in config["tool"]["importlinter"]["root_packages"]
    assert "media" in config["tool"]["pytest"]["ini_options"]["testpaths"]


def test_media_may_import_only_its_allowlist():
    pairs = _pairs()
    for other in APPS:
        assert (("media", other) in pairs) == (other not in MAY_IMPORT), other
    for other in NEVER:
        assert ("media", other) in pairs, other
    for module in ("tools.purge", "tools.home_ports", "tools.work_log", "tools.models"):
        assert ("media", module) in pairs, module
    assert ("media", "tools.registry") not in pairs


def test_only_tools_purge_and_ops_may_import_media():
    pairs = _pairs()
    for other in APPS:
        if other == "ops":
            assert (other, "media") not in pairs
        else:
            assert (other, "media") in pairs, other
    [contract] = [c for c in _contracts() if c["name"].startswith("only tools.purge and ops")]
    assert "tools.purge -> media.services" in contract["ignore_imports"]


def test_media_joined_the_kernel_wide_lists():
    pairs = _pairs()
    for target in ("proactive", "flows", "harness", "connectors", "ops", "sandbox", "mcp_server"):
        assert ("media", target) in pairs, target
    for source in ("core", "ai_core", "audit"):
        assert (source, "media") in pairs, source
