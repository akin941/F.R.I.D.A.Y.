"""Phase 17 D8 (brief D1): `sandbox` is a registered, linted and tested
kernel app with one-way imports -- it may import core, workspaces,
accounts, audit and tools only; nothing but `ops` imports it; the runner
imports no project package. `lint-imports` enforces the contracts; this
test keeps anyone from quietly deleting or narrowing one."""

import ast
import tomllib
from pathlib import Path

from django.apps import apps

BACKEND = Path(__file__).resolve().parents[2]
PYPROJECT = BACKEND / "pyproject.toml"

KERNEL_APPS = [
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
    "skills",
    "agents",
    "integrations",
    "harness",
    "connectors",
    "deploys",
    "voice",
    "hud",
    "nodes",
    "proactive",
    "flows",
    "channels",
]
ALLOWED = {"core", "workspaces", "accounts", "audit", "tools"}


def _config():
    return tomllib.loads(PYPROJECT.read_text())


def _forbidden_pairs():
    pairs = set()
    for contract in _config()["tool"]["importlinter"]["contracts"]:
        if contract["type"] != "forbidden":
            continue
        for source in contract["source_modules"]:
            for target in contract["forbidden_modules"]:
                pairs.add((source, target))
    return pairs


def test_the_app_is_registered_linted_and_tested():
    assert apps.get_app_config("sandbox").name == "sandbox"
    config = _config()
    assert "sandbox" in config["tool"]["importlinter"]["root_packages"]
    assert "sandbox" in config["tool"]["pytest"]["ini_options"]["testpaths"]


def test_sandbox_may_import_only_its_allowlist():
    pairs = _forbidden_pairs()
    for other in KERNEL_APPS:
        forbidden = ("sandbox", other) in pairs
        assert forbidden == (other not in ALLOWED), other
    assert ("sandbox", "config") in pairs


def test_no_app_but_ops_imports_sandbox():
    pairs = _forbidden_pairs()
    for other in KERNEL_APPS:
        assert (other, "sandbox") in pairs, other
    assert ("ops", "sandbox") not in pairs


def test_the_runner_imports_the_standard_library_only():
    """The sidecar image holds this one file: every import is stdlib."""
    import sys

    source = (BACKEND / "sandbox" / "docker" / "code_runner.py").read_text()
    for node in ast.walk(ast.parse(source)):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        for name in names:
            assert name.split(".")[0] in sys.stdlib_module_names, name
