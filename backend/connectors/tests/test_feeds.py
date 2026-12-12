"""Phase 15 D4: the owner's feeds -- URLs set only by the owner over the
web, fetched through the SSRF guard (cross-host https redirects re-checked),
parsed with defusedxml, reduced; against `httpx.MockTransport` and a fake
resolver only."""

import socket
from datetime import timedelta

import httpx
import pytest
from django.utils import timezone

from audit.models import AuditLog
from connectors import feeds
from connectors.bridges import feeds as feeds_bridge
from connectors.bridges import http as bridge_http
from connectors.manifest import get_manifest
from connectors.manifests import feeds as feeds_manifest
from connectors.models import Feed
from connectors.tasks import purge_expired_trashed_feeds_task
from core.channels import CHANNEL_WEB
from tools.registry import ReadToolError, get_read_tool

pytestmark = pytest.mark.django_db
BASE = "/api/v1/connectors/feeds"

RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>Blog</title>
<item><title>First &amp; best</title><link>https://blog.example.org/1</link>
<pubDate>Thu, 04 Dec 2026 10:00:00 GMT</pubDate>
<description>&lt;p&gt;Hello &lt;b&gt;world&lt;/b&gt;&lt;/p&gt;</description></item>
<item><title>Second</title><link>javascript:alert(1)</link></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>A</title>
<entry><title>Atom one</title><link rel="alternate" href="https://a.example.org/x"/>
<updated>2026-12-04T10:00:00Z</updated><summary>Plain</summary></entry></feed>"""

BOMB = b"""<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]>
<rss><channel><item><title>&lol2;</title></item></channel></rss>"""


def resolver(mapping):
    def resolve(host, port, type=None):  # noqa: A002
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (mapping.get(host, "93.184.216.34"), 443))
        ]

    return resolve


@pytest.fixture
def net(monkeypatch, settings):
    settings.CONNECTOR_HTTP_PER_MINUTE = 100
    state = {"requests": [], "responses": {}, "dns": {}}

    def handler(request):
        state["requests"].append(request)
        key = (request.headers["host"], request.url.raw_path.decode())
        status, headers, body = state["responses"][key]
        return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body))

    monkeypatch.setattr(bridge_http, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(bridge_http, "_resolver", lambda *a, **k: resolver(state["dns"])(*a, **k))
    monkeypatch.setattr(feeds.http_guard, "resolve_public", _fake_resolve(state))
    return state


def _fake_resolve(state):
    real = bridge_http.http_guard.resolve_public

    def resolve(host, **kwargs):
        kwargs["resolver"] = resolver(state["dns"])
        return real(host, **kwargs)

    return resolve


@pytest.fixture
def feed(net, owner, workspace, enable):
    enable(get_manifest("feeds"), workspace)
    return feeds.add_feed(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="blog",
        url="https://blog.example.org/feed.xml",
    )


def read(owner, workspace, **args):
    return get_read_tool("feed_items").execute(
        workspace=workspace, actor=owner, args={"feed": "blog", **args}, channel=CHANNEL_WEB
    )


def test_the_pin_is_the_declared_shape_and_the_read_names_a_feed():
    assert feeds_manifest.ITEMS_PIN == feeds_bridge.shape_pin()
    assert set(feeds_manifest.FeedItemsArgs().fields) == {"feed", "limit"}


def test_rss_is_reduced_and_unsafe_links_dropped(net, feed, owner, workspace):
    net["responses"][("blog.example.org", "/feed.xml")] = (
        200,
        {"content-type": "application/rss+xml"},
        RSS,
    )
    result = read(owner, workspace)
    assert "First & best" in result.text and "Hello world" in result.text
    assert "<b>" not in result.text and "javascript:" not in result.text
    log = AuditLog.objects.filter(action="connector.read").latest("created_at")
    assert log.metadata["outcome"] == "ok" and "blog.example.org" not in str(log.metadata)


def test_feed_poll_items_are_keyed_by_their_safe_link(net, feed, owner, workspace):
    """Phase 20 D5: over the flow channel (a poll's context) the reduced
    result lists `items` keyed by `link`; an unsafe link is dropped to ""
    (the poll skips an item it cannot identify)."""
    from connectors.tests.test_catalogue import flow_read, poll_items_of

    net["responses"][("blog.example.org", "/feed.xml")] = (
        200,
        {"content-type": "application/rss+xml"},
        RSS,
    )
    result = flow_read("feed_items", workspace, owner, {"feed": "blog", "limit": 20})
    assert poll_items_of("feed_items", result) == ["https://blog.example.org/1", ""]


def test_atom_and_a_cross_host_redirect(net, feed, owner, workspace):
    net["responses"][("blog.example.org", "/feed.xml")] = (
        301,
        {"location": "https://cdn.example.net/atom"},
        b"",
    )
    net["responses"][("cdn.example.net", "/atom")] = (
        200,
        {"content-type": "application/atom+xml"},
        ATOM,
    )
    result = read(owner, workspace)
    assert "Atom one" in result.text and "https://a.example.org/x" in result.text


def test_a_redirect_to_a_private_host_or_http_fails_closed(net, feed, owner, workspace):
    net["dns"]["internal.example.net"] = "10.0.0.7"
    for location in ("https://internal.example.net/x", "http://cdn.example.net/x"):
        net["responses"][("blog.example.org", "/feed.xml")] = (301, {"location": location}, b"")
        with pytest.raises(ReadToolError):
            read(owner, workspace)
    assert all(r.headers["host"] != "internal.example.net" for r in net["requests"])


def test_entity_bombs_and_non_xml_are_refused(net, feed, owner, workspace):
    for ctype, body in (("application/rss+xml", BOMB), ("text/html", b"<html></html>")):
        net["responses"][("blog.example.org", "/feed.xml")] = (200, {"content-type": ctype}, body)
        with pytest.raises(ReadToolError):
            read(owner, workspace)


def test_an_unknown_or_trashed_feed_is_target_missing(net, feed, owner, workspace):
    with pytest.raises(ReadToolError) as exc:
        get_read_tool("feed_items").execute(
            workspace=workspace, actor=owner, args={"feed": "other"}, channel=CHANNEL_WEB
        )
    assert exc.value.code == "target_missing"
    feeds.trash_feed(actor=owner, channel=CHANNEL_WEB, feed_id=feed.pk)
    with pytest.raises(ReadToolError):
        read(owner, workspace)


@pytest.mark.parametrize(
    "url",
    [
        "http://blog.example.org/feed",
        "https://user:pw@blog.example.org/feed",
        "https://blog.example.org:8443/feed",
        "https://127.0.0.1/feed",
        "https://localhost/feed",
        "https://internal.example.net/feed",
        "ftp://x.example.org/",
        "https://[abc/",
        "https://\u212a.example.org/feed",
    ],
)
def test_bad_urls_are_refused_on_save(net, owner, workspace, url):
    net["dns"]["internal.example.net"] = "192.168.1.2"
    with pytest.raises(feeds.FeedError):
        feeds.add_feed(actor=owner, workspace=workspace, channel=CHANNEL_WEB, name="x", url=url)
    assert not Feed.all_objects.exists()


def test_api_round_trip_trash_restore_and_retention(net, owner, workspace, web_client, settings):
    client = web_client(owner)
    created = client.post(
        f"{BASE}?workspace={workspace.pk}",
        {"name": "news", "url": "https://news.example.org/rss"},
        format="json",
    )
    assert created.status_code == 201, created.content
    feed_id = created.json()["id"]
    assert [
        f["name"] for f in client.get(f"{BASE}?workspace={workspace.pk}").json()["results"]
    ] == ["news"]
    assert client.delete(f"{BASE}/{feed_id}").status_code == 204
    trashed = client.get(f"{BASE}?workspace={workspace.pk}&trashed=1").json()["results"]
    assert [f["id"] for f in trashed] == [feed_id]
    assert client.post(f"{BASE}/{feed_id}/restore").status_code == 200
    client.delete(f"{BASE}/{feed_id}")
    Feed.all_objects.filter(pk=feed_id).update(
        deleted_at=timezone.now() - timedelta(days=settings.TRASH_RETENTION_DAYS + 1)
    )
    assert purge_expired_trashed_feeds_task() == 1
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {
        "connector.feed_added",
        "connector.feed_trashed",
        "connector.feed_restored",
        "connector.feed_purged",
    } <= actions


def test_owner_web_personal_only(net, owner, workspace, firm, web_client):
    from accounts.services import register_user

    member = register_user(email="member@test.dev", password="Str0ngDevPass!42", name="M")
    response = web_client(member).post(
        f"{BASE}?workspace={workspace.pk}",
        {"name": "x", "url": "https://a.example.org/"},
        format="json",
    )
    assert response.status_code == 404
    response = web_client(owner).post(
        f"{BASE}?workspace={firm.pk}", {"name": "x", "url": "https://a.example.org/"}, format="json"
    )
    assert response.status_code == 404
    assert not Feed.all_objects.exists()
