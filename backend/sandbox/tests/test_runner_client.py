"""Phase 17 D8: the worker's client of the `code-runner` sidecar
(`sandbox.runner`) against the fake runner: configuration refusals, the
bearer, closed error codes, re-capped output and the preflight report's
closed values."""

import httpx
import pytest

from sandbox import runner
from sandbox.docker import code_runner as rules
from sandbox.tests.conftest import RUNNER_TOKEN

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "url",
    [
        "https://code-runner:8080",
        "http://evil.example:8080",
        "http://user:pw@code-runner:8080",
        "http://code-runner:8080/path",
        "",
    ],
)
def test_a_url_other_than_loopback_or_the_service_is_refused(settings, fake_runner, url):
    settings.CODE_RUNNER_URL = url
    assert not runner.configured()
    with pytest.raises(runner.RunnerError) as exc:
        runner.run(language="python", code="print(1)", input_json="")
    assert exc.value.code == "not_configured" and not exc.value.sent
    assert fake_runner.requests == []


def test_the_settings_rule_refuses_a_foreign_runner_url():
    """`config/settings/base.py` runs this same check at boot
    (ImproperlyConfigured)."""
    from core.sidecar_url import SidecarUrlRefused, sidecar_base_url

    with pytest.raises(SidecarUrlRefused):
        sidecar_base_url("http://evil.example:8080", service="code-runner", default_port=8080)
    assert (
        sidecar_base_url("http://code-runner", service="code-runner", default_port=8080)
        == "http://code-runner:8080"
    )


@pytest.mark.parametrize("token", ["", "short"])
def test_a_missing_or_short_token_is_not_configured(settings, fake_runner, token):
    settings.CODE_RUNNER_TOKEN = token
    assert not runner.configured()
    assert runner.health() == "not_configured"
    assert fake_runner.requests == []


def test_loopback_is_accepted(settings):
    settings.CODE_RUNNER_URL = "http://127.0.0.1:9999"
    assert runner.endpoint() == "http://127.0.0.1:9999"


def test_a_run_sends_the_bearer_and_returns_the_capped_result(fake_runner):
    result = runner.run(language="python", code="print(42)", input_json="")
    assert result == runner.RunResult(
        outcome="done",
        exit_code=0,
        stdout="42\n",
        stderr="",
        stdout_truncated=False,
        stderr_truncated=False,
        duration_ms=31,
    )
    (call,) = fake_runner.runs()
    assert call["auth"] == f"Bearer {RUNNER_TOKEN}"
    assert call["body"] == {"language": "python", "code": "print(42)", "input_json": ""}


def test_cap_output():
    text, cut = runner.cap_output("x" * (rules.MAX_OUTPUT_BYTES + 5))
    assert cut and len(text) == rules.MAX_OUTPUT_BYTES
    assert runner.cap_output(None) == ("", False)
    assert runner.cap_output("a\x00") == ("a�", False)


def test_health(fake_runner, settings):
    assert runner.health() == "ok"
    fake_runner.health_status = 401
    assert runner.health() == "unauthorized"
    fake_runner.health_status = 500
    assert runner.health() == "unhealthy"
    fake_runner.error = httpx.ConnectError("down")
    assert runner.health() == "unreachable"


def test_the_selfcheck_report_keeps_closed_values_only(fake_runner):
    fake_runner.selfcheck = {
        "probes": {
            **{name: "blocked" for name in rules.SELFCHECK_PROBES},
            "dns_public": "OPEN <script>",
            "extra": "open",
        },
        "outcome": "done",
        "runner": {"uid": 0, "caps": "setuid_setgid_only", "no_new_privs": True, "x": 1},
    }
    report = runner.selfcheck_report()
    assert report["health"] == "ok"
    assert set(report["probes"]) == set(rules.SELFCHECK_PROBES)
    assert report["probes"]["dns_public"] == "unknown"
    assert report["runner"] == {"root": True, "caps": "setuid_setgid_only", "no_new_privs": True}
    fake_runner.error = httpx.ConnectError("down")
    assert runner.selfcheck_report() == {"health": "unreachable"}
