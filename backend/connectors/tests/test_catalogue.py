"""Phase 15 D4: the keyless catalogue (weather, Hacker News, Wikipedia)
through the real read pipeline -- against `httpx.MockTransport` and a fake
resolver only (no network)."""

import json
import socket

import httpx
import pytest

from audit.models import AuditLog
from connectors.bridges import http as bridge_http
from connectors.manifest import get_manifest
from connectors.manifests import hacker_news, weather, wikipedia
from core.channels import CHANNEL_FLOW, CHANNEL_WEB
from tools.registry import get_read_tool

pytestmark = pytest.mark.django_db
PUBLIC = "93.184.216.34"


@pytest.fixture
def net(monkeypatch, settings):
    settings.CONNECTOR_HTTP_PER_MINUTE = 100
    state = {"requests": [], "routes": {}}

    def handler(request):
        state["requests"].append(request)
        key = (request.headers["host"], request.url.raw_path.split(b"?")[0].decode())
        body = state["routes"][key]
        return httpx.Response(
            200,
            stream=httpx.ByteStream(json.dumps(body).encode()),
            headers={"content-type": "application/json; charset=utf-8"},
        )

    def resolve(host, port, type=None):  # noqa: A002
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443))]

    monkeypatch.setattr(bridge_http, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(bridge_http, "_resolver", resolve)
    return state


def test_pins_are_the_declared_shapes_and_reads_are_flow_reads():
    assert weather.FORECAST_PIN == weather.FORECAST.pin()
    assert weather.PLACE_SEARCH_PIN == weather.PLACE_SEARCH.pin()
    assert hacker_news.FRONT_PAGE_PIN == hacker_news.FRONT_PAGE.pin()
    assert hacker_news.SEARCH_PIN == hacker_news.SEARCH.pin()
    assert wikipedia.SUMMARY_PIN == wikipedia.SUMMARY.pin()
    for name in ("weather", "hacker_news", "wikipedia"):
        manifest = get_manifest(name)
        assert manifest.workspace_types == frozenset({"personal"})
        for policy in manifest.tools:
            assert policy.flow_read and CHANNEL_FLOW in get_read_tool(policy.name).channels


def test_weather_rounds_coordinates_and_carries_the_attribution(net, enable, workspace, owner):
    enable(get_manifest("weather"), workspace)
    net["routes"][("api.open-meteo.com", "/v1/forecast")] = {
        "timezone": "Europe/Istanbul",
        "current": {"time": "2026-12-04T10:00", "temperature_2m": 9.5, "weather_code": 3},
        "daily": {"time": ["2026-12-04"], "temperature_2m_max": [12.1], "secret": [1]},
        "elevation": 40,
    }
    result = get_read_tool("weather_forecast").execute(
        workspace=workspace,
        actor=owner,
        args={"latitude": 41.012345, "longitude": 28.976543, "days": 1},
        channel=CHANNEL_WEB,
    )
    params = dict(net["requests"][0].url.params)
    assert (params["latitude"], params["longitude"]) == ("41.01", "28.98")
    assert "Open-Meteo.com (CC BY 4.0)" in result.text
    assert "elevation" not in result.text and "secret" not in result.text
    log = AuditLog.objects.filter(action="connector.read").latest("created_at")
    assert log.metadata["outcome"] == "ok"
    assert "41.01" not in json.dumps(log.metadata)


def test_hacker_news_front_page(net, enable, workspace, owner):
    enable(get_manifest("hacker_news"), workspace)
    net["routes"][("hn.algolia.com", "/api/v1/search")] = {
        "hits": [
            {
                "title": "Show HN",
                "url": "https://x.example",
                "points": 10,
                "objectID": "1",
                "_highlightResult": {},
            }
        ]
    }
    result = get_read_tool("hn_front_page").execute(
        workspace=workspace, actor=owner, args={"limit": 5}, channel=CHANNEL_WEB
    )
    assert dict(net["requests"][0].url.params) == {"tags": "front_page", "hitsPerPage": "5"}
    assert "Show HN" in result.text and "_highlightResult" not in result.text


def flow_read(name, workspace, owner, args):
    """One read over the `flow` channel inside a context allowing exactly
    its two pairs -- what a Phase 20 D5 poll does."""
    from core.unattended import unattended_run

    with unattended_run(
        f"flowpoll:{name}",
        allowed_purposes=frozenset(),
        on_denied=lambda denial: None,
        allowed_effects=frozenset({("read_tool", name), ("connector_read", name)}),
    ):
        return get_read_tool(name).execute(
            workspace=workspace, actor=owner, args=args, channel=CHANNEL_FLOW
        )


def poll_items_of(name, result):
    """The declared list and keys of a pollable read's reduced result."""
    declared = get_read_tool(name).poll_items
    data = result.structured
    for part in declared.list_path.split("."):
        data = data[part]
    return [item[declared.key] for item in data]


@pytest.mark.parametrize("tool", ["hn_front_page", "hn_search"])
def test_hacker_news_poll_items_carry_the_story_id(net, enable, workspace, owner, tool):
    """Phase 20 D5: the fake server's projection carries a stable key."""
    enable(get_manifest("hacker_news"), workspace)
    net["routes"][("hn.algolia.com", "/api/v1/search")] = {
        "hits": [
            {"title": "A", "url": "https://x.example/a", "objectID": "101"},
            {"title": "B", "url": "https://x.example/b", "objectID": "102"},
        ]
    }
    args = {"limit": 30} if tool == "hn_front_page" else {"query": "rust", "limit": 30}
    result = flow_read(tool, workspace, owner, args)
    assert poll_items_of(tool, result) == ["101", "102"]


def test_wikipedia_language_host_and_title_segment(net, enable, workspace, owner):
    enable(get_manifest("wikipedia"), workspace)
    net["routes"][("tr.wikipedia.org", "/api/rest_v1/page/summary/Ankara_Kalesi")] = {
        "title": "Ankara Kalesi",
        "extract": "Ankara'da bir kale.",
        "content_urls": {"desktop": {"page": "https://tr.wikipedia.org/wiki/Ankara_Kalesi"}},
        "thumbnail": {"source": "x"},
    }
    result = get_read_tool("wikipedia_summary").execute(
        workspace=workspace, actor=owner, args={"title": "Ankara Kalesi"}, channel=CHANNEL_WEB
    )
    assert net["requests"][0].headers["host"] == "tr.wikipedia.org"
    assert "Ankara'da bir kale." in result.text and "CC BY-SA" in result.text
    assert "thumbnail" not in result.text
    for bad in ({"title": "../x"}, {"title": "a/b"}, {"title": "x", "lang": "ru"}):
        with pytest.raises(Exception):  # noqa: B017 -- the read refuses (invalid_arguments)
            get_read_tool("wikipedia_summary").execute(
                workspace=workspace, actor=owner, args=bad, channel=CHANNEL_WEB
            )


def test_a_firm_workspace_cannot_bind_the_catalogue(firm):
    for name in ("weather", "hacker_news", "wikipedia"):
        assert firm.type not in get_manifest(name).workspace_types


def test_place_search_without_results_and_hn_search(net, enable, workspace, owner):
    enable(get_manifest("weather"), workspace)
    enable(get_manifest("hacker_news"), workspace)
    net["routes"][("geocoding-api.open-meteo.com", "/v1/search")] = {"generationtime_ms": 1}
    result = get_read_tool("weather_place_search").execute(
        workspace=workspace, actor=owner, args={"name": "Yokköy"}, channel=CHANNEL_WEB
    )
    assert '"places": []' in result.text and "GeoNames" in result.text
    net["routes"][("hn.algolia.com", "/api/v1/search")] = {"hits": [{"title": "Rust"}]}
    get_read_tool("hn_search").execute(
        workspace=workspace, actor=owner, args={"query": "rust lang"}, channel=CHANNEL_WEB
    )
    params = dict(net["requests"][-1].url.params)
    assert params == {"query": "rust lang", "tags": "story", "hitsPerPage": "10"}


def test_wikipedia_follows_the_canonical_redirect_and_cache_keeps_attribution(
    monkeypatch, enable, workspace, owner, settings
):
    settings.CONNECTOR_HTTP_PER_MINUTE = 100
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.raw_path.endswith(b"/rust"):
            return httpx.Response(302, headers={"location": "Rust_(language)"})
        body = {"title": "Rust (language)", "extract": "A language."}
        return httpx.Response(
            200,
            stream=httpx.ByteStream(json.dumps(body).encode()),
            headers={"content-type": 'application/json; charset=utf-8; profile="x"'},
        )

    monkeypatch.setattr(bridge_http, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(
        bridge_http,
        "_resolver",
        lambda host, port, type=None: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443))],
    )
    enable(get_manifest("wikipedia"), workspace)
    tool = get_read_tool("wikipedia_summary")
    for _ in range(2):
        result = tool.execute(
            workspace=workspace,
            actor=owner,
            args={"title": "rust", "lang": "en"},
            channel=CHANNEL_WEB,
        )
        assert "A language." in result.text and "CC BY-SA" in result.text
    assert len(seen) == 2  # the second call came from the cache
    assert seen[1].headers["host"] == "en.wikipedia.org"


def test_only_the_flow_channel_gets_the_structure(net, enable, workspace, owner):
    from connectors.reads import perform_read
    from core.unattended import unattended_run

    enable(get_manifest("hacker_news"), workspace)
    net["routes"][("hn.algolia.com", "/api/v1/search")] = {"hits": [{"title": "A"}]}
    manifest = get_manifest("hacker_news")
    policy = manifest.get_tool("hn_front_page")
    web = perform_read(
        manifest, policy, workspace=workspace, actor=owner, args={}, channel=CHANNEL_WEB
    )
    assert web.structured is None
    effects = frozenset({("read_tool", "hn_front_page"), ("connector_read", "hn_front_page")})
    with unattended_run(
        "flowrun:t", allowed_purposes=frozenset(), on_denied=lambda d: None, allowed_effects=effects
    ):
        flow = perform_read(
            manifest, policy, workspace=workspace, actor=owner, args={}, channel=CHANNEL_FLOW
        )
    assert flow.structured["stories"][0]["title"] == "A"
