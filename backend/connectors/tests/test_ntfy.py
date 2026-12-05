"""Phase 15 branch 6: ntfy -- a publish is an approval card; nothing is
sent until the owner approves it over the web; then exactly one POST.
Against `httpx.MockTransport` and a fake resolver only."""

import json
import socket

import httpx
import pytest

from approvals.models import ApprovalRequest
from connectors.bridges import http as bridge_http
from connectors.manifest import get_manifest
from connectors.manifests import ntfy
from connectors.models import ConnectorWriteExecution

pytestmark = pytest.mark.django_db
URL = "/api/v1/approvals/requests"
ARGS = {"topic": "friday-ab12cd34ef", "message": "Çamaşır bitti", "title": "Ev", "priority": "4"}


@pytest.fixture
def net(monkeypatch, settings):
    settings.CONNECTOR_HTTP_PER_MINUTE = 100
    state = {"requests": []}

    def handler(request):
        state["requests"].append(request)
        return httpx.Response(
            200,
            stream=httpx.ByteStream(json.dumps({"id": "abc", "time": 1, "topic": "x"}).encode()),
            headers={"content-type": "application/json"},
        )

    monkeypatch.setattr(bridge_http, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(
        bridge_http,
        "_resolver",
        lambda host, port, type=None: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("159.203.148.75", 443))
        ],
    )
    return state


def _request(web_client, owner, workspace, arguments=ARGS):
    return web_client(owner).post(
        URL,
        {
            "workspace": str(workspace.pk),
            "tool_name": "ntfy_publish",
            "payload": {"arguments": arguments},
        },
        format="json",
    )


def test_the_pin_matches_and_the_only_tool_is_a_gated_write():
    assert ntfy.PUBLISH_PIN == ntfy.PUBLISH.pin()
    manifest = get_manifest("ntfy")
    assert [p.kind for p in manifest.tools] == ["write"] and manifest.reads == ()


def test_nothing_is_sent_until_the_owner_approves_then_exactly_once(
    net, enable, workspace, owner, web_client, committed
):
    enable(get_manifest("ntfy"), workspace)
    response = _request(web_client, owner, workspace)
    assert response.status_code == 201, response.content
    request_id = response.json()["id"]
    assert net["requests"] == []
    card = ApprovalRequest.objects.get(pk=request_id)
    assert card.status == "pending"
    with committed():
        approved = web_client(owner).post(f"{URL}/{request_id}/approve")
    assert approved.status_code == 200, approved.content
    (sent,) = net["requests"]
    assert sent.method == "POST" and sent.headers["host"] == "ntfy.sh"
    assert json.loads(sent.read()) == {
        "topic": "friday-ab12cd34ef",
        "message": "Çamaşır bitti",
        "title": "Ev",
        "priority": 4,
    }
    execution = ConnectorWriteExecution.objects.get(approval_request_id=request_id)
    assert execution.status == "succeeded"
    # Approving again sends nothing more.
    with committed():
        web_client(owner).post(f"{URL}/{request_id}/approve")
    assert len(net["requests"]) == 1


@pytest.mark.parametrize(
    "bad",
    [
        {**ARGS, "topic": "short"},
        {**ARGS, "topic": "has space here"},
        {**ARGS, "message": ""},
        {**ARGS, "priority": "9"},
    ],
)
def test_invalid_arguments_never_become_a_card(net, enable, workspace, owner, web_client, bad):
    enable(get_manifest("ntfy"), workspace)
    response = _request(web_client, owner, workspace, bad)
    assert response.status_code == 400
    assert net["requests"] == []


def test_unknown_argument_keys_are_dropped_not_sent(net, enable, workspace, owner, web_client):
    enable(get_manifest("ntfy"), workspace)
    response = _request(web_client, owner, workspace, {**ARGS, "url": "https://evil.example"})
    assert response.status_code == 201
    card = ApprovalRequest.objects.get(pk=response.json()["id"])
    assert "url" not in card.payload["arguments"]


def test_the_card_payload_matches_what_is_sent_and_the_topic_stays_out_of_audits(
    net, enable, workspace, owner, web_client, committed
):
    from audit.models import AuditLog
    from connectors.writes import describe_write_request

    enable(get_manifest("ntfy"), workspace)
    request_id = _request(
        web_client, owner, workspace, {"topic": ARGS["topic"], "message": "Selam", "title": ""}
    ).json()["id"]
    card = ApprovalRequest.objects.get(pk=request_id)
    assert card.payload["arguments"] == {
        "topic": ARGS["topic"],
        "message": "Selam",
        "title": "",
        "priority": 3,
    }
    described = describe_write_request(card)
    assert json.loads(described["arguments_json"]) == card.payload["arguments"]
    with committed():
        web_client(owner).post(f"{URL}/{request_id}/approve")
    assert json.loads(net["requests"][0].read()) == {
        "topic": ARGS["topic"],
        "message": "Selam",
        "priority": 3,
    }
    for log in AuditLog.objects.all():
        assert ARGS["topic"] not in json.dumps(log.metadata, default=str)


@pytest.mark.parametrize(("status", "expected"), [(400, "failed"), (502, "unknown_outcome")])
def test_server_refusals_and_failures(
    monkeypatch, net, enable, workspace, owner, web_client, committed, status, expected
):
    monkeypatch.setattr(
        bridge_http,
        "_transport",
        httpx.MockTransport(lambda r: httpx.Response(status, stream=httpx.ByteStream(b""))),
    )
    enable(get_manifest("ntfy"), workspace)
    request_id = _request(web_client, owner, workspace).json()["id"]
    with committed():
        web_client(owner).post(f"{URL}/{request_id}/approve")
    execution = ConnectorWriteExecution.objects.get(approval_request_id=request_id)
    assert execution.status == expected


def test_a_message_over_4000_bytes_is_refused(net, enable, workspace, owner, web_client):
    enable(get_manifest("ntfy"), workspace)
    response = _request(web_client, owner, workspace, {**ARGS, "message": "ğ" * 2500})
    assert response.status_code == 400


def test_the_gate_drafts_arguments():
    from tools.registry import get_tool

    spec = get_tool("ntfy_publish")
    assert spec.draft_arguments is not None and spec.draft_arguments.data_class == "personal"
