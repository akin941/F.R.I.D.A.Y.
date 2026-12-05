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
