"""Phase 18 D1/D7: `journey` is a registered, linted, tested kernel app; it
may import only core, workspaces, accounts, audit, skills, memory and
intents; only `ops` may import it; and it joined the kernel-wide lists
(`lint-imports` enforces them; this test keeps anyone from quietly
narrowing one). It has no model of its own."""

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
]
MAY_IMPORT = {"core", "workspaces", "accounts", "audit", "skills", "memory", "intents"}
IMPORTERS = {"ops"}


def _config():
    return tomllib.loads(PYPROJECT.read_text())


def _pairs():
    pairs = set()
    for contract in _config()["tool"]["importlinter"]["contracts"]:
        if contract["type"] == "forbidden":
            for source in contract["source_modules"]:
                for target in contract["forbidden_modules"]:
                    pairs.add((source, target))
    return pairs


def test_registered_linted_tested_and_modelless():
    config = apps.get_app_config("journey")
    assert config.name == "journey"
    assert list(config.get_models()) == []
    toml = _config()
    assert "journey" in toml["tool"]["importlinter"]["root_packages"]
    assert "journey" in toml["tool"]["pytest"]["ini_options"]["testpaths"]


def test_journey_may_import_only_its_allowlist():
    pairs = _pairs()
    for other in APPS:
        assert (("journey", other) in pairs) == (other not in MAY_IMPORT), other
    assert ("journey", "config") in pairs


def test_only_ops_may_import_journey():
    pairs = _pairs()
    for other in APPS:
        assert ((other, "journey") in pairs) == (other not in IMPORTERS), other


def test_journey_joined_the_kernel_wide_lists():
    pairs = _pairs()
    for target in ("proactive", "flows", "harness", "connectors", "ops", "sandbox", "mcp_server"):
        assert ("journey", target) in pairs, target
    for source in ("core", "ai_core", "audit"):
        assert (source, "journey") in pairs, source
