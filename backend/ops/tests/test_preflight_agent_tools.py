"""Phase 17 D10: the `agent_tools` preflight rows -- `session_search_index`
(D6: the GIN index exists and the search's own WHERE clause is planned over
it) and `web_search` (D2: with a `web` binding on, the SearXNG sidecar
answers a fixed probe; tests use the seam or a fake SearXNG only)."""

import pytest

from assistant import search
from ops import preflight
from ops.preflight import FAIL, PASS, WARN

pytestmark = pytest.mark.django_db


def test_the_agent_tools_group_is_registered():
    assert ("agent_tools", preflight.check_agent_tools) in preflight.CHECKS


def test_the_group_has_its_rows():
    assert [row.name for row in preflight.check_agent_tools()] == [
        "session_search_index",
        "web_search",
        "browser_sidecar",
        "browser_egress",
        "code_sandbox",
        "mcp_tokens",
    ]


def test_passes_when_the_index_exists_and_is_used():
    row = preflight._check_session_search_index()
    assert row.name == "session_search_index"
    assert row.status == PASS, row.detail
    assert search.INDEX_NAME in row.detail


def test_fails_when_the_index_is_missing(monkeypatch):
    monkeypatch.setattr(search, "index_exists", lambda: False)
    row = preflight._check_session_search_index()
    assert row.status == FAIL
    assert "missing" in row.detail


def test_fails_when_the_plan_does_not_use_it(monkeypatch):
    monkeypatch.setattr(search, "plan_uses_index", lambda: False)
    row = preflight._check_session_search_index()
    assert row.status == FAIL
    assert "does not use it" in row.detail


def test_a_crash_becomes_a_fail_row(monkeypatch):
    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(search, "index_exists", boom)
    row = preflight.check_agent_tools()[0]
    assert row.status == FAIL
    assert "crashed" in row.detail


# --- web_search (Phase 17 D2) ---


@pytest.fixture
def web_binding(db):
    from accounts.services import register_user
    from connectors.models import ConnectorBinding
    from workspaces.models import Workspace

    owner = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    workspace = Workspace.objects.get(owner=owner)
    return ConnectorBinding.objects.create(workspace=workspace, connector="web", enabled=True)


@pytest.fixture
def no_probe(monkeypatch):
    def refuse(*, timeout):
        raise AssertionError("the probe must not run")

    monkeypatch.setattr(preflight, "web_search_probe", refuse)


def test_web_search_passes_not_enabled_without_a_binding(no_probe):
    row = preflight._check_web_search()
    assert row.name == "web_search"
    assert row.status == PASS
    assert "not enabled" in row.detail


def test_a_disabled_binding_counts_as_not_enabled(web_binding, no_probe):
    web_binding.enabled = False
    web_binding.save()
    assert preflight._check_web_search().status == PASS


def test_web_search_passes_when_the_sidecar_answers(web_binding, monkeypatch):
    seen = {}

    def probe(*, timeout):
        seen["timeout"] = timeout
        return 4

    monkeypatch.setattr(preflight, "web_search_probe", probe)
    row = preflight._check_web_search()
    assert row.status == PASS, row.detail
    assert "4 result(s)" in row.detail
    assert seen["timeout"] == preflight._timeout()


def test_web_search_warns_on_an_empty_answer(web_binding, monkeypatch):
    monkeypatch.setattr(preflight, "web_search_probe", lambda *, timeout: 0)
    row = preflight._check_web_search()
    assert row.status == WARN
    assert "no usable result" in row.detail


def test_web_search_fails_with_the_closed_code(web_binding, monkeypatch):
    from connectors.mcp_client import ConnectorError

    def probe(*, timeout):
        raise ConnectorError("transport_error")

    monkeypatch.setattr(preflight, "web_search_probe", probe)
    row = preflight._check_web_search()
    assert row.status == FAIL
    assert "transport_error" in row.detail
    assert "--profile search" in row.detail


def test_web_search_fails_on_a_refused_url(web_binding, no_probe, settings):
    settings.WEB_SEARCH_URL = "http://search.example.org"
    row = preflight._check_web_search()
    assert row.status == FAIL
    assert "WEB_SEARCH_URL refused" in row.detail
    assert "example.org" not in row.detail


def test_web_search_fails_on_a_pin_mismatch(web_binding, no_probe, monkeypatch):
    from connectors.bridges import web_search

    monkeypatch.setitem(web_search.SHAPE, "max_results", 50)
    row = preflight._check_web_search()
    assert row.status == FAIL
    assert "pin" in row.detail


def test_the_real_probe_against_a_fake_searxng(web_binding, monkeypatch):
    import json

    import httpx

    from connectors.bridges import web_search

    requests = []

    def handler(request):
        requests.append(request)
        body = {"results": [{"url": "https://example.org/", "title": "t", "content": "c"}]}
        return httpx.Response(
            200,
            stream=httpx.ByteStream(json.dumps(body).encode()),
            headers={"content-type": "application/json"},
        )

    monkeypatch.setattr(web_search, "_transport", httpx.MockTransport(handler))
    row = preflight._check_web_search()
    assert row.status == PASS, row.detail
    (request,) = requests
    assert request.url.host == "searxng"
    assert dict(request.url.params)["q"] == web_search.PROBE_QUERY


# --- browser_sidecar / browser_egress (Phase 17 D4) ---

GOOD_REPORT = {"health": "ok", "egress": {"private": "refused", "not_allowlisted": "refused"}}


@pytest.fixture
def browser_binding(db):
    from accounts.services import register_user
    from connectors.models import ConnectorBinding
    from workspaces.models import Workspace

    owner = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    workspace = Workspace.objects.get(owner=owner)
    ConnectorBinding.objects.create(workspace=workspace, connector="browser", enabled=True)
    return owner, workspace


def _allow(binding, host="example.org"):
    from connectors.models import BrowserAllowedHost

    owner, workspace = binding
    BrowserAllowedHost.objects.create(workspace=workspace, host=host, created_by=owner)


def _report(monkeypatch, report=None, exc=None):
    calls = []

    def probe(*, timeout):
        calls.append(timeout)
        if exc is not None:
            raise exc
        return report

    monkeypatch.setattr(preflight, "browser_probe_report", probe)
    return calls


def _rows():
    rows = preflight.check_agent_tools()
    return {row.name: row for row in rows}


def test_browser_rows_pass_not_enabled_without_a_binding(db, monkeypatch):
    calls = _report(monkeypatch, exc=AssertionError("the probe must not run"))
    rows = _rows()
    for name in ("browser_sidecar", "browser_egress"):
        assert rows[name].status == PASS and "not enabled" in rows[name].detail
    assert calls == []


def test_browser_rows_pass_and_ask_the_worker_once(browser_binding, monkeypatch):
    _allow(browser_binding)
    calls = _report(monkeypatch, GOOD_REPORT)
    rows = _rows()
    assert rows["browser_sidecar"].status == PASS, rows["browser_sidecar"].detail
    assert "1 allowed host(s)" in rows["browser_sidecar"].detail
    assert rows["browser_egress"].status == PASS, rows["browser_egress"].detail
    assert len(calls) == 1


def test_an_empty_allowlist_warns(browser_binding, monkeypatch):
    _report(monkeypatch, GOOD_REPORT)
    row = _rows()["browser_sidecar"]
    assert row.status == WARN and "allowlist is empty" in row.detail


@pytest.mark.parametrize(
    "health, text",
    [("unreachable", "--profile browser"), ("not_configured", "make secrets")],
)
def test_an_unhealthy_sidecar_fails(browser_binding, monkeypatch, health, text):
    _allow(browser_binding)
    _report(monkeypatch, {**GOOD_REPORT, "health": health})
    row = _rows()["browser_sidecar"]
    assert row.status == FAIL and text in row.detail


@pytest.mark.parametrize(
    "egress",
    [
        {"private": "status_200", "not_allowlisted": "refused"},
        {"private": "refused", "not_allowlisted": "status_200"},
        {"private": "unreachable", "not_allowlisted": "unreachable"},
        # Refused, but not by the resolved-address filter: proves nothing.
        {"private": "refused_dns_failed", "not_allowlisted": "refused"},
        {"private": "refused", "not_allowlisted": "refused_bad_host"},
        {},
    ],
)
def test_an_egress_proxy_that_lets_anything_through_fails(browser_binding, monkeypatch, egress):
    _allow(browser_binding)
    _report(monkeypatch, {"health": "ok", "egress": egress})
    row = _rows()["browser_egress"]
    assert row.status == FAIL


def test_no_worker_answer_fails_both_rows(browser_binding, monkeypatch):
    _report(monkeypatch, exc=TimeoutError())
    rows = _rows()
    for name in ("browser_sidecar", "browser_egress"):
        assert rows[name].status == FAIL and "TimeoutError" in rows[name].detail


def test_a_browser_pin_mismatch_fails(browser_binding, monkeypatch):
    from connectors.bridges import browser

    _report(monkeypatch, GOOD_REPORT)
    monkeypatch.setitem(browser.SHAPES["render"], "deadline_seconds", 120)
    row = _rows()["browser_sidecar"]
    assert row.status == FAIL and "pin" in row.detail


# --- code_sandbox (Phase 17 D8) ---


def _blocked_probes():
    from sandbox.docker.code_runner import SELFCHECK_PROBES

    return {name: "blocked" for name in SELFCHECK_PROBES}


GOOD_SANDBOX = {
    "health": "ok",
    "probes": None,  # filled per test
    "runner": {"root": True, "caps": "setuid_setgid_only", "no_new_privs": True},
}


@pytest.fixture
def sandbox_on(settings):
    settings.CODE_RUNNER_TOKEN = "r" * 40
    settings.CODE_RUNNER_URL = "http://code-runner:8080"


def _sandbox(monkeypatch, report=None, exc=None):
    calls = []

    def probe(*, timeout):
        calls.append(timeout)
        if exc is not None:
            raise exc
        return report

    monkeypatch.setattr(preflight, "code_sandbox_report", probe)
    return calls


def test_code_sandbox_passes_not_enabled_without_a_token(settings, monkeypatch):
    settings.CODE_RUNNER_TOKEN = ""
    calls = _sandbox(monkeypatch, exc=AssertionError("the probe must not run"))
    row = _rows()["code_sandbox"]
    assert row.status == PASS and "not enabled" in row.detail
    assert calls == []


def test_code_sandbox_passes_when_every_probe_is_blocked(sandbox_on, monkeypatch):
    _sandbox(monkeypatch, {**GOOD_SANDBOX, "probes": _blocked_probes()})
    row = _rows()["code_sandbox"]
    assert row.status == PASS, row.detail
    assert "blocked" in row.detail


def test_code_sandbox_fails_on_any_open_probe(sandbox_on, monkeypatch):
    probes = {**_blocked_probes(), "dns_public": "open", "runner_environ": "unknown"}
    _sandbox(monkeypatch, {**GOOD_SANDBOX, "probes": probes})
    row = _rows()["code_sandbox"]
    assert row.status == FAIL
    assert "dns_public" in row.detail and "runner_environ" in row.detail


@pytest.mark.parametrize(
    "runner",
    [
        {"root": False, "caps": "setuid_setgid_only", "no_new_privs": True},
        {"root": True, "caps": "other", "no_new_privs": True},
        {"root": True, "caps": "setuid_setgid_only", "no_new_privs": False},
        {},
    ],
)
def test_code_sandbox_fails_on_a_wider_runner(sandbox_on, monkeypatch, runner):
    _sandbox(monkeypatch, {"health": "ok", "probes": _blocked_probes(), "runner": runner})
    assert _rows()["code_sandbox"].status == FAIL


def test_code_sandbox_warns_when_the_profile_is_down(sandbox_on, monkeypatch):
    _sandbox(monkeypatch, {"health": "unreachable"})
    row = _rows()["code_sandbox"]
    assert row.status == WARN and "--profile sandbox" in row.detail


@pytest.mark.parametrize("health", ["unauthorized", "unhealthy", "selfcheck_busy"])
def test_code_sandbox_fails_when_the_runner_misanswers(sandbox_on, monkeypatch, health):
    _sandbox(monkeypatch, {"health": health})
    row = _rows()["code_sandbox"]
    assert row.status == FAIL and health in row.detail


def test_code_sandbox_fails_without_a_worker_answer(sandbox_on, monkeypatch):
    _sandbox(monkeypatch, exc=TimeoutError())
    row = _rows()["code_sandbox"]
    assert row.status == FAIL and "TimeoutError" in row.detail


def test_the_worker_task_reports_through_the_runner_client(sandbox_on, monkeypatch):
    from sandbox import runner, tasks

    monkeypatch.setattr(runner, "health", lambda **k: "unreachable")
    assert tasks.code_sandbox_preflight() == {"health": "unreachable"}


def test_code_sandbox_fails_when_the_runner_cannot_empty_its_jobs_root(sandbox_on, monkeypatch):
    _sandbox(monkeypatch, {"health": "selfcheck_jobs_not_clean"})
    row = _rows()["code_sandbox"]
    assert row.status == FAIL and "/jobs" in row.detail and "restart" in row.detail
