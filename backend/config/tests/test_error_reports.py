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
    "bytes_literal",
    "celery_args",
    "database_detail",
    "django_uuid",
    "headers",
    "http_call",
    "int_literal",
    "isoformat",
    "json_body",
    "key_error",
    "log_arguments",
    "log_breadcrumb",
    "log_message",
    "missing_path",
    "permission_path",
    "postgres_uuid",
    "query_breadcrumb",
    "query_string",
    "quoted_lines",
    "redis_breadcrumb",
    "redis_span",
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


F = error_reports.FILTERED


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("plain words (code 12)", "plain words (code 12)"),
        ("first\nsecond", "first"),
        ("", ""),
        (None, ""),
        ("x" * 400, "x" * error_reports.MAX_TEXT),
        ("GET /journey?q=a HTTP/1.1", f"GET /journey?{F} HTTP/1.1"),
        ("redis://:pw@redis:6379/0 refused", "redis://redis refused"),
        ("for https://u:p@api.x.org/bot1:AB/send?q=a", "for https://api.x.org"),
        (
            "invalid literal for int() with base 10: 'a b'",
            f"invalid literal for int() with base 10: {F}",
        ),
        ("column 'a' of \"b\" is bad", f"column {F} of {F} is bad"),
        ("“a” is not a valid UUID.", f"{F} is not a valid UUID."),
        ("‘a’ or `b` or «c» or „d“ end", f"{F} or {F} or {F} or {F} end"),
        ("[Errno 13] Permission denied: '/a/b'", f"[Errno 13] Permission denied: {F}"),
        ("can't read b'a' and don't", f"can't read {F} and don't"),
        (r"got 'it\'s a' here", f"got {F} here"),
        ("got 'it's a' here", f"got {F} here"),
        ("got 'a", f"got {F}"),  # cut by the end of the line
        ('got "say "a" b" here', f"got {F}"),  # quotes in the value: all the rest
        ('got a" here', f"got a{F}"),
        ("got {'age': 42} and [1, [2]] here", f"got {F} and {F} here"),
        ("got <Task a=<b> c> here", f"got {F} here"),
        ("got {'a': 1, ...", f"got {F}"),
        ("a 'b " + "c " * 5000 + "' d", f"a {F}"),  # a quote past the cut
        ("1 < 2 and 3 <= 4", "1 < 2 and 3 <= 4"),
    ],
)
def test_clean_text(text, kept):
    assert error_reports.clean_text(text) == kept


def test_a_key_error_keeps_nothing_of_its_message():
    values = [{"type": name, "value": "42"} for name in ("KeyError", "MultiValueDictKeyError")]
    event = error_reports.before_send({"exception": {"values": values}})
    assert [error["value"] for error in event["exception"]["values"]] == [F, F]


def test_only_spans_named_by_code_keep_their_description():
    def cleaned(operation, description, **data):
        span = {"op": operation, "description": description, "data": data, "tags": {"k": "v"}}
        [span] = error_reports.before_send_transaction({"spans": [span]})["spans"]
        assert "tags" not in span
        return span["description"], span["data"]

    assert cleaned("db", "SELECT 1", **{"db.user": "u"}) == ("SELECT 1", {})
    assert cleaned("db.redis", "GET 'user:a'", key="user:a") == ("db.redis", {})
    assert cleaned("gen_ai.chat", "chat a") == ("gen_ai.chat", {})
    assert cleaned("", "a") == ("", {})
    assert cleaned("subprocess", "/usr/bin/git log a", cwd="/a") == ("git", {})
    assert cleaned("http.client", "GET https://x.org/a?q=b", url="https://x.org/a", q="b") == (
        "GET https://x.org",
        {"url": "https://x.org"},
    )


def test_breadcrumbs_keep_no_data():
    def cleaned(category, message):
        crumb = {"category": category, "message": message, "data": {"a": "b"}}
        crumb = error_reports.before_breadcrumb(crumb)
        return crumb["message"], crumb["data"]

    assert cleaned("query", 'SELECT "a" FROM "b"') == ('SELECT "a" FROM "b"', {})
    assert cleaned("redis", "GET user:a") == ("GET", {})
    assert cleaned("some.logger", "bad 'a'") == (f"bad {F}", {})
