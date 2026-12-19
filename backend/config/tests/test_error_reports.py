"""ADR-028 decision 9, install-wide: no integration of the error tracker puts
content into a report. Runs the real `sentry_sdk.init` in a child process
(`sentry_probe.py`; the SDK patches Django, Celery, httpx and subprocess for
the life of a process) with an in-memory transport; nothing is sent."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core import error_reports

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROBE = Path(__file__).with_name("sentry_probe.py")
CASES = {
    "argv",
    "asyncio_task",
    "celery_args",
    "database_detail",
    "headers",
    "http_call",
    "json_body",
    "log_arguments",
    "log_breadcrumb",
    "query_string",
    "subprocess",
    "transaction",
}


def probe(mode):
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings.test",
        "SENTRY_DSN": "https://key@sentry.invalid/1",
        "PYTHONPATH": str(BACKEND_DIR),
    }
    result = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, str(PROBE), mode],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    cases = json.loads(result.stdout.strip().splitlines()[-1])
    assert set(cases) == CASES
    assert {name: case["events"] for name, case in cases.items()} == dict.fromkeys(CASES, 1)
    return {name for name, case in cases.items() if case["leaks"]}


def test_no_integration_reports_content():
    assert probe("real") == set()


def test_the_probe_finds_every_leak_with_the_hooks_off():
    assert probe("control") == CASES


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("plain words", "plain words"),
        ("first\nsecond", "first"),
        ("", ""),
        (None, ""),
        ("for url 'https://u:p@api.x.org/bot1:AB/send?q=a'", "for url 'https://api.x.org'"),
        ("GET /journey?q=a HTTP/1.1", "GET /journey?[Filtered] HTTP/1.1"),
        ("redis://:pw@redis:6379/0 refused", "redis://redis refused"),
        ("x" * 400, "x" * error_reports.MAX_TEXT),
    ],
)
def test_clean_text(text, kept):
    assert error_reports.clean_text(text) == kept
