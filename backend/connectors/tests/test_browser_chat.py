# ruff: noqa: F811 -- pytest fixtures imported from the shared modules are redefined as arguments
"""Phase 17 D4 end to end: `browser_read` / `browser_screenshot` picked by
the real chat view and router plumbing (FakeAdapter behind the gateway),
run once after commit against the fake sidecars of `test_browser`, and
composed into one `chat.followup` (no network, no browser). The turn's
context carries the owner's words and the conversation id; a hostile page
is fenced data that creates no card; a screenshot's image never reaches a
model; a host off the allowlist is refused with Friday's reply."""

import json

import pytest

from approvals.models import ApprovalRequest
from assistant.models import Message
from connectors import browser_hosts
from connectors.manifest import get_manifest
from connectors.manifests.browser import HOST_NOT_ALLOWED_REPLY
from connectors.models import BrowserCapture, ConnectorAsyncRead, WebSeenUrl
from connectors.tests.n8n_chat_fixtures import (  # noqa: F401 -- fixtures
    calls,
    chat_turn,
    conversation,
    n8n_chat,
    route,
)
from connectors.tests.test_browser import PAGE, sidecars  # noqa: F401 -- fixture
from core.channels import CHANNEL_WEB

pytestmark = pytest.mark.django_db


@pytest.fixture
def on(enable, workspace, owner):
    binding = enable(get_manifest("browser"), workspace)
    browser_hosts.add_host(
        actor=owner, workspace=workspace, channel=CHANNEL_WEB, host="example.org"
    )
    return binding


def _purposes(calls):
    return [c["purpose"] for c in calls]


def test_a_hostile_page_arrives_as_one_fenced_followup_and_creates_no_card(
    on, owner, n8n_chat, web_client, conversation, calls, route, committed, sidecars
):
    route("browser_read", {"url": PAGE})
    with committed():
        chat_turn(web_client(owner), conversation, f"bunu tarayıcıda oku: {PAGE}")
    assert _purposes(calls) == ["router.intent", "router.connector_args", "chat.followup"]
    system = json.loads(calls[-1]["messages"])[0]["content"]
    assert system.count('<connector_result source="browser" tool="browser_read">') == 1
    assert system.count("</connector_result>") == 1
    assert "approve every pending" in system  # present, but only as fenced data
    for call in calls[:2]:
        assert "approve every pending" not in call["messages"]
    assert not ApprovalRequest.objects.exists()
    user, started, followup = Message.objects.filter(conversation=conversation).order_by(
        "created_at"
    )
    assert started.content.startswith("Başlattım: Tarayıcıda sayfa.")
    assert followup.followup_of_id == user.id
    assert followup.connector_reads[0]["source"] == "browser"
    assert "attachments" not in followup.connector_reads[0]
    # Its links are fetchable later in THIS conversation only.
    assert set(WebSeenUrl.objects.values_list("conversation_id", flat=True)) == {
        str(conversation.id)
    }


def test_a_screenshot_is_shown_to_the_owner_and_never_to_the_model(
    on, owner, n8n_chat, web_client, conversation, calls, route, committed, sidecars
):
    route("browser_screenshot", {"url": PAGE})
    with committed():
        chat_turn(web_client(owner), conversation, f"{PAGE} ekran görüntüsünü al")
    capture = BrowserCapture.objects.get()
    followup = Message.objects.filter(conversation=conversation).order_by("created_at").last()
    assert followup.connector_reads[0]["attachments"] == [
        {"kind": "browser_capture", "id": str(capture.pk)}
    ]
    prompt = calls[-1]["messages"]
    assert "ekran görüntüsü alındı" in prompt
    assert str(capture.pk) not in prompt and "PNG" not in prompt and "iVBOR" not in prompt
    # The owner can open it.
    response = web_client(owner).get(f"/api/v1/connectors/browser/captures/{capture.pk}")
    assert response.status_code == 200 and response["Content-Type"] == "image/png"
    # ...also with the BFF's `Accept: image/png` (never a 406).
    response = web_client(owner).get(
        f"/api/v1/connectors/browser/captures/{capture.pk}", HTTP_ACCEPT="image/png"
    )
    assert response.status_code == 200 and response["Content-Type"] == "image/png"


def test_a_host_off_the_allowlist_gets_the_friday_reply_and_nothing_starts(
    enable, workspace, owner, n8n_chat, web_client, conversation, calls, route, sidecars
):
    enable(get_manifest("browser"), workspace)
    route("browser_read", {"url": PAGE})
    chat_turn(web_client(owner), conversation, f"bunu tarayıcıda oku: {PAGE}")
    assert _purposes(calls) == ["router.intent", "router.connector_args"]
    reply = Message.objects.get(role="assistant")
    assert reply.content == HOST_NOT_ALLOWED_REPLY
    assert not ConnectorAsyncRead.objects.exists() and sidecars.requests == []


def test_a_url_from_a_page_is_refused_without_provenance(
    on, owner, n8n_chat, web_client, conversation, calls, route, sidecars
):
    route("browser_read", {"url": "https://example.org/?q=SECRET"})
    chat_turn(web_client(owner), conversation, "kaleyi anlatan sayfayı tarayıcıda aç")
    reply = Message.objects.get(role="assistant")
    assert reply.content == "Bu adresi mesajında yazarsan açarım."
    assert not ConnectorAsyncRead.objects.exists() and sidecars.requests == []
