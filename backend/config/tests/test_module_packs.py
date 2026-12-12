"""Phase 7 D1 (ADR-026 decisions 1-2): the composition root wires a module
pack only while its app is in INSTALLED_APPS -- URLs and beat entries
follow the app, never the flag -- and names it only as strings. Runs under
both `config.settings.test` (pack installed) and
`config.settings.test_kernel_only` (pack filtered out, `backend/apps`
removed in CI), asserting the matching half."""

import ast
from pathlib import Path

from django.conf import settings
from django.urls import Resolver404, resolve

from config.celery import build_beat_schedule

CONFIG = Path(__file__).resolve().parents[1]
PACK = "apps.modules.workshop"


def _installed():
    return PACK in settings.INSTALLED_APPS


def test_urls_follow_the_installed_app():
    if _installed():
        assert resolve("/api/v1/workshop/status").url_name == "workshop-status"
    else:
        try:
            resolve("/api/v1/workshop/status")
        except Resolver404:
            pass
        else:  # pragma: no cover - the failure branch
            raise AssertionError("workshop URLs mounted without the app")


def test_beat_entries_follow_the_installed_app():
    tasks = {entry["task"] for entry in build_beat_schedule(runner_mode=False).values()}
    runner = {entry["task"] for entry in build_beat_schedule(runner_mode=True).values()}
    assert ("workshop.tasks.retention" in tasks) == _installed()
    assert "workshop.tasks.retention" not in runner


def test_the_flag_and_the_app_agree():
    assert settings.WORKSHOP_ENABLED == _installed()
    assert settings.AI_PURPOSE_TIERS["workshop.build"] == "strong"  # tiered either way


def test_the_composition_root_never_imports_a_pack():
    for path in CONFIG.rglob("*.py"):
        if "tests" in path.relative_to(CONFIG).parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("apps"), path
            elif isinstance(node, ast.Import):
                assert not any(alias.name.startswith("apps") for alias in node.names), path
