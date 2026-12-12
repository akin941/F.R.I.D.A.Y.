"""Phase 18 D1: `intents` is a registered, linted, tested kernel app; it may
import only core, workspaces, accounts and audit; only assistant, journey
(Phase 18 D7), ops and `tools.purge` may import it; and it joined the "only X may import
proactive / flows" lists (`lint-imports` enforces them; this test keeps
anyone from quietly narrowing one)."""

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
    "journey",
]
MAY_IMPORT = {"core", "workspaces", "accounts", "audit"}
IMPORTERS = {"assistant", "journey", "ops", "tools"}  # tools: `tools.purge` only (ignore_imports)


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
    assert apps.get_app_config("intents").name == "intents"
    config = _config()
    assert "intents" in config["tool"]["importlinter"]["root_packages"]
    assert "intents" in config["tool"]["pytest"]["ini_options"]["testpaths"]


def test_intents_may_import_only_its_allowlist():
    pairs = _pairs()
    for other in APPS:
        assert (("intents", other) in pairs) == (other not in MAY_IMPORT), other
    assert ("intents", "config") in pairs


def test_only_assistant_ops_and_tools_purge_may_import_intents():
    pairs = _pairs()
    for other in APPS:
        if other in IMPORTERS - {"tools"}:
            assert (other, "intents") not in pairs, other
        else:
            assert (other, "intents") in pairs, other
    [contract] = [
        c
        for c in _contracts()
        if c["name"].startswith("only assistant, journey, ops and tools.purge")
    ]
    assert "tools.purge -> intents.services" in contract["ignore_imports"]


def test_intents_joined_the_kernel_wide_lists():
    pairs = _pairs()
    for target in ("proactive", "flows", "harness", "connectors", "ops", "sandbox", "mcp_server"):
        assert ("intents", target) in pairs, target
    for source in ("core", "ai_core", "audit"):
        assert (source, "intents") in pairs, source
