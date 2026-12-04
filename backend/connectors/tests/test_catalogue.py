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
