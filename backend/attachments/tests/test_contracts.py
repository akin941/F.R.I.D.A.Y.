"""Phase 22 D1: `attachments` is a registered, linted, tested kernel app; it
may import only core, workspaces, accounts, audit, ai_core and knowledge;
only `assistant`, `tools.purge` and `ops` may import it (`lint-imports`
enforces the contracts; this test keeps anyone from quietly narrowing one)."""

import tomllib
from pathlib import Path

from django.apps import apps

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
MAY_IMPORT = {"core", "workspaces", "accounts", "audit", "ai_core", "knowledge"}
IMPORTERS = {"assistant", "ops"}
# Not Friday apps, or covered by their own contract (module packs).
NOT_APPS = {"mcp", "apps", "attachments"}

CONFIG = tomllib.loads(PYPROJECT.read_text())
LINTER = CONFIG["tool"]["importlinter"]
APPS = set(LINTER["root_packages"]) - NOT_APPS


def _contract(prefix):
    [contract] = [c for c in LINTER["contracts"] if c["name"].startswith(prefix)]
    return contract


def test_registered_linted_and_tested():
    assert apps.get_app_config("attachments").name == "attachments"
    assert "attachments" in LINTER["root_packages"]
    assert "attachments" in CONFIG["tool"]["pytest"]["ini_options"]["testpaths"]


def test_attachments_may_import_only_its_allowlist():
    contract = _contract("attachments may import only")
    assert set(contract["forbidden_modules"]) - {"mcp"} == APPS - MAY_IMPORT


def test_only_assistant_tools_purge_and_ops_may_import_attachments():
    contract = _contract("only assistant, tools.purge and ops may import attachments")
    assert set(contract["source_modules"]) == APPS - IMPORTERS - {"config"}
    assert contract["ignore_imports"] == ["tools.purge -> attachments.services"]
