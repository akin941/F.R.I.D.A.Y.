"""Phase 7b D2/D4: the voice route's static drill. A pack route handler
runs inside the chat turn, synchronously, and the kernel cannot interrupt
it, so `voice_route.py` may do pure computation plus a few indexed queries
only. An AST scan fails on any import of a network, model, task or
build-run module -- `ai_core.gateway` (or `ai_core` itself, which re-exports
nothing safe to call here), `httpx`, `requests`, `urllib`, `http`,
`socket`, `celery`, the pack's `tasks` -- on importing the pack's `builder`
other than by the two names the prefill needs (`clean_instruction`,
`WorkshopPromptTooLong`), and on any attribute call that dispatches or runs
work (`delay`, `apply_async`, `run_call`, `request_call`, `dispatch`). A
self-test proves each rule fires on a snippet."""

import ast
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1] / "voice_route.py"

BANNED_MODULES = (
    "ai_core",
    "httpx",
    "requests",
    "urllib",
    "urllib3",
    "http",
    "socket",
    "celery",
    "apps.modules.workshop.tasks",
)
BUILDER = "apps.modules.workshop.builder"
BUILDER_NAMES = frozenset({"clean_instruction", "WorkshopPromptTooLong"})
BANNED_ATTRIBUTES = frozenset({"delay", "apply_async", "run_call", "request_call", "dispatch"})


def _banned(name):
    return any(name == banned or name.startswith(banned + ".") for banned in BANNED_MODULES)


def scan(source):
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _banned(alias.name) or alias.name == BUILDER:
                    found.append(f"{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                found.append(f"{node.lineno}: relative import")
            elif _banned(module):
                found.append(f"{node.lineno}: from {module}")
            elif module == BUILDER:
                extra = {alias.name for alias in node.names} - BUILDER_NAMES
                if extra:
                    found.append(f"{node.lineno}: from builder import {sorted(extra)}")
            elif module == "apps.modules.workshop":
                for alias in node.names:
                    if alias.name in ("tasks", "builder"):
                        found.append(f"{node.lineno}: from {module} import {alias.name}")
        elif isinstance(node, ast.Attribute) and node.attr in BANNED_ATTRIBUTES:
            found.append(f"{node.lineno}: .{node.attr}")
        elif isinstance(node, ast.Name) and node.id in BANNED_ATTRIBUTES:
            found.append(f"{node.lineno}: {node.id}")
    return found


def test_the_voice_route_does_no_network_model_or_task_work():
    assert scan(MODULE.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    "snippet",
    [
        "from ai_core.gateway import InferenceGateway",
        "import ai_core.gateway",
        "from ai_core import gateway",
        "import httpx",
        "import requests",
        "from urllib.request import urlopen",
        "import socket",
        "from celery import shared_task",
        "from apps.modules.workshop.tasks import run_call",
        "from apps.modules.workshop import tasks",
        "from apps.modules.workshop import builder",
        "import apps.modules.workshop.builder",
        "from apps.modules.workshop.builder import request_call",
        "from apps.modules.workshop.builder import clean_instruction, dispatch",
        "from . import tasks",
        "task.delay(1)",
        "task.apply_async()",
        "builder.run_call(x)",
    ],
)
def test_the_scanner_fires_on_each_rule(snippet):
    assert scan(snippet), snippet


@pytest.mark.parametrize(
    "snippet",
    [
        "from apps.modules.workshop.builder import WorkshopPromptTooLong, clean_instruction",
        "from apps.modules.workshop import drafts",
        "from assistant.wake_routes import RouteResult",
        "import uuid",
        "import re",
    ],
)
def test_the_scanner_allows_the_route_s_own_imports(snippet):
    assert scan(snippet) == [], snippet
