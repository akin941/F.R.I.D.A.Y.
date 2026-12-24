"""Phase 7 D9 (ADR-026 decision 3): the Workshop drill, static backend half.

An AST scan of every non-test module of the pack (later branches' modules
included, without editing this file) fails on any execution or templating
sink: a call of a bare `eval`/`exec`/`compile`/`__import__`/`breakpoint`;
an attribute call or reference such as `builtins.eval`, `os.system`,
`os.popen`, `os.exec*`, `os.spawn*`, `yaml.load`, `yaml.unsafe_load`; an
import of `builtins`, `importlib`, `pickle`, `marshal`, `shelve`,
`subprocess`, `django.template`, `django.utils.safestring`,
`django.utils.html`, `code`, `codeop`, `runpy`. A self-test proves each rule
fires on a snippet. The drill files themselves are excluded by exact path
(they live under `tests/`, which the scan skips)."""

import ast
from pathlib import Path

import pytest

PACK = Path(__file__).resolve().parents[1]

BARE_CALLS = {"eval", "exec", "compile", "__import__", "breakpoint"}
ATTRIBUTES = {
    ("builtins", "eval"),
    ("builtins", "exec"),
    ("builtins", "compile"),
    ("builtins", "__import__"),
    ("os", "system"),
    ("os", "popen"),
    ("yaml", "load"),
    ("yaml", "unsafe_load"),
}
ATTRIBUTE_PREFIXES = {("os", "exec"), ("os", "spawn")}
IMPORTS = {
    "builtins",
    "importlib",
    "pickle",
    "marshal",
    "shelve",
    "subprocess",
    "django.template",
    "django.utils.safestring",
    "django.utils.html",
    "code",
    "codeop",
    "runpy",
}


def _forbidden_module(name):
    return any(name == banned or name.startswith(banned + ".") for banned in IMPORTS)


def scan(source, filename="<snippet>"):
    """Every sink in `source` as `"<line>: <what>"`."""
    found = []
    for node in ast.walk(ast.parse(source, filename=filename)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in BARE_CALLS:
                found.append(f"{node.lineno}: call {node.func.id}")
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            pair = (node.value.id, node.attr)
            if pair in ATTRIBUTES or any(
                node.value.id == base and node.attr.startswith(prefix)
                for base, prefix in ATTRIBUTE_PREFIXES
            ):
                found.append(f"{node.lineno}: {pair[0]}.{pair[1]}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if _forbidden_module(alias.name):
                    found.append(f"{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if _forbidden_module(node.module):
                found.append(f"{node.lineno}: from {node.module}")
            else:
                for alias in node.names:
                    if _forbidden_module(f"{node.module}.{alias.name}"):
                        found.append(f"{node.lineno}: from {node.module} import {alias.name}")
    return found


def pack_modules():
    for path in sorted(PACK.rglob("*.py")):
        rel = path.relative_to(PACK)
        if rel.parts[0] == "tests" or "__pycache__" in rel.parts:
            continue
        yield rel, path


def test_the_scan_covers_the_pack():
    names = {str(rel) for rel, _ in pack_modules()}
    assert {"spec.py", "services.py", "views.py", "models.py", "preflight.py"} <= names
    assert not any(name.startswith("tests") for name in names)


def test_no_execution_or_templating_sink_in_the_pack():
    problems = {}
    for rel, path in pack_modules():
        found = scan(path.read_text(encoding="utf-8"), filename=str(rel))
        if found:
            problems[str(rel)] = found
    assert problems == {}


@pytest.mark.parametrize(
    "snippet",
    [
        "eval('1')",
        "exec('x = 1')",
        "compile('1', 'f', 'eval')",
        "__import__('os')",
        "breakpoint()",
        "import builtins\nbuiltins.eval('1')",
        "builtins.exec",
        "builtins.compile('1', 'f', 'eval')",
        "builtins.__import__('os')",
        "os.system('id')",
        "os.popen('id')",
        "os.execv('/bin/sh', [])",
        "os.execlp('sh', 'sh')",
        "os.spawnl(0, '/bin/sh')",
        "yaml.load(text)",
        "yaml.unsafe_load(text)",
        "import builtins",
        "import importlib",
        "from importlib import import_module",
        "import pickle",
        "import marshal",
        "import shelve",
        "import subprocess",
        "from subprocess import run",
        "from django.template import Template",
        "import django.template.loader",
        "from django.utils.safestring import mark_safe",
        "from django.utils import safestring",
        "from django.utils.html import format_html",
        "from django.utils import html",
        "import code",
        "import codeop",
        "import runpy",
    ],
)
def test_the_scanner_fires_on_each_rule(snippet):
    assert scan(snippet), snippet


@pytest.mark.parametrize(
    "snippet",
    [
        "re.compile('x')",
        "json.loads(text)",
        "self.compile()",
        "import json",
        "from django.utils import timezone",
        "import codecs",
        "os.path.join('a', 'b')",
    ],
)
def test_the_scanner_allows_ordinary_code(snippet):
    assert scan(snippet) == [], snippet
