"""Phase 17 D2: a local sidecar's URL is plain http:// on loopback or the
sidecar's compose service name only (the Signal D5 rule); settings refuse
any other `WEB_SEARCH_URL` at boot."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.sidecar_url import SidecarUrlRefused, sidecar_base_url

BACKEND = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "value, expected",
    [
        ("http://searxng:8080", "http://searxng:8080"),
        ("http://searxng", "http://searxng:8080"),
        ("http://searxng:8080/", "http://searxng:8080"),
        ("http://SEARXNG:9000", "http://searxng:9000"),
        ("http://127.0.0.1:8888", "http://127.0.0.1:8888"),
        ("http://localhost", "http://localhost:8080"),
        ("http://[::1]:8080", "http://[::1]:8080"),
    ],
)
def test_allowed(value, expected):
    assert sidecar_base_url(value, service="searxng", default_port=8080) == expected


@pytest.mark.parametrize(
    "value, reason",
    [
        ("", "empty"),
        (None, "empty"),
        ("https://searxng:8080", "scheme"),
        ("ftp://searxng", "scheme"),
        ("http://signal-cli:8080", "host"),
        ("http://searx.example.org", "host"),
        ("http://10.0.0.2:8080", "host"),
        ("http://0.0.0.0:8080", "host"),
        ("http://user:pw@searxng:8080", "userinfo"),
        ("http://searxng:8080/search", "path"),
        ("http://searxng:8080?x=1", "path"),
        ("http://searxng:8080#f", "path"),
        ("http://searxng:99999", "malformed"),
    ],
)
def test_refused(value, reason):
    with pytest.raises(SidecarUrlRefused) as exc:
        sidecar_base_url(value, service="searxng", default_port=8080)
    assert str(exc.value) == reason


def _boot(**env):
    """Import the base settings in a fresh interpreter with `env` set."""
    environment = {**os.environ, "DJANGO_SECRET_KEY": "x" * 50, **env}
    return subprocess.run(  # noqa: S603 -- fixed argv, test-only
        [sys.executable, "-c", "import config.settings.base"],
        cwd=BACKEND,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    "env",
    [
        {"WEB_SEARCH_URL": "http://search.example.org"},
        {"WEB_SEARCH_URL": "https://searxng:8080"},
        {"WEB_SEARCH_PROVIDER": "brave"},
        {"WEB_SEARCH_PER_HOUR": "0"},
    ],
)
def test_settings_refuse_a_bad_web_search_config_at_boot(env):
    completed = _boot(**env)
    assert completed.returncode != 0
    assert "ImproperlyConfigured" in completed.stderr


def test_settings_accept_the_defaults():
    completed = _boot()
    assert completed.returncode == 0, completed.stderr[-500:]
