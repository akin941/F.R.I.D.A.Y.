"""Phase 7 D1/D8: the pack is installed under the test settings, linted and
tested; the module-pack import contracts exist as the brief states them
(`lint-imports` enforces them); every error code a pack exception emits is
in `core.error_codes.MODULE_PACK_ERROR_CODES` (branch 1's five at least);
the three purposes are tiered; the pack's preflight check is registered."""

import tomllib
from pathlib import Path

from django.apps import apps
from django.conf import settings

from apps.modules.workshop import builder, finish, references, services
from core.error_codes import ERROR_CODES, GENERIC_ERROR_CODES, MODULE_PACK_ERROR_CODES
from ops.extensions import registered_preflight

PYPROJECT = Path(__file__).resolve().parents[4] / "pyproject.toml"
KERNEL = [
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
    "media",
    "attachments",
    "journey",
]
BRANCH_1_CODES = {
    "workshop_invalid_output",
    "workshop_no_change",
    "workshop_stale_base",
    "workshop_version_limit",
    "workshop_busy",
}


# Phase 7b D14: branch 3's codes (references.py and builder.py).
BRANCH_3_CODES = {
    "workshop_reference_invalid",
    "workshop_reference_too_large",
    "workshop_reference_daily_cap",
    "workshop_reference_storage_full",
    "workshop_vision_unavailable",
}
# Phase 7b D14: branch 5's codes (finish.py).
BRANCH_5_CODES = {"workshop_finish_pending", "workshop_finish_unavailable"}


def _config():
    return tomllib.loads(PYPROJECT.read_text())


def _contracts():
    return _config()["tool"]["importlinter"]["contracts"]


def test_installed_linted_and_tested():
    config = apps.get_app_config("workshop")
    assert config.name == "apps.modules.workshop"
    assert settings.WORKSHOP_ENABLED is True
    toml = _config()
    assert "apps" in toml["tool"]["importlinter"]["root_packages"]
    assert "apps" in toml["tool"]["pytest"]["ini_options"]["testpaths"]
    assert set(KERNEL) | {"config", "mcp", "apps"} == set(
        toml["tool"]["importlinter"]["root_packages"]
    )


def test_kernel_apps_must_not_import_module_packs():
    [contract] = [c for c in _contracts() if c["forbidden_modules"] == ["apps.modules"]]
    assert contract["type"] == "forbidden"
    assert sorted(contract["source_modules"]) == sorted(KERNEL)
    assert "ignore_imports" not in contract


def test_packs_must_not_import_config_and_ai_core_forbids_apps():
    [contract] = [c for c in _contracts() if c["source_modules"] == ["apps.modules"]]
    assert contract["forbidden_modules"] == ["config"] and "ignore_imports" not in contract
    [ai_core] = [c for c in _contracts() if c["name"] == "ai_core must not import business apps"]
    assert "apps" in ai_core["forbidden_modules"]
    # One pack: no independence contract yet (written with the second pack).
    assert not [c for c in _contracts() if c["type"] == "independence" and "apps" in str(c)]


def _subclasses(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from _subclasses(sub)


def test_every_pack_error_code_is_registered():
    emitted = {cls.code for cls in [services.WorkshopError, *_subclasses(services.WorkshopError)]}
    pack_codes = {code for code in emitted if code.startswith("workshop_")}
    assert pack_codes <= MODULE_PACK_ERROR_CODES
    assert BRANCH_1_CODES <= pack_codes
    assert BRANCH_3_CODES <= pack_codes
    assert BRANCH_5_CODES <= pack_codes
    assert {
        references.WorkshopReferenceInvalid,
        builder.WorkshopVisionUnavailable,
        finish.WorkshopFinishPending,
        finish.WorkshopFinishUnavailable,
    } <= set(_subclasses(services.WorkshopError))
    assert emitted - pack_codes <= GENERIC_ERROR_CODES
    assert MODULE_PACK_ERROR_CODES <= ERROR_CODES
    # The owner check's own codes, used as instance codes, are generic.
    assert {"channel_forbidden", "owner_required", "permission_denied"} <= GENERIC_ERROR_CODES


def test_purposes_are_tiered():
    tiers = settings.AI_PURPOSE_TIERS
    assert tiers["workshop.classify"] == "cheap"
    assert tiers["workshop.change"] == "mid"
    assert tiers["workshop.build"] == "strong"
    assert tiers["workshop.build_from_image"] == "strong"


def test_the_preflight_check_is_registered():
    assert "workshop_pack" in dict(registered_preflight())
