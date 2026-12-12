"""Phase 15 branch 6b: the keyed catalogue (Todoist, Notion) -- vault
tokens sent as bearer, reads through the real read pipeline, writes only
after the owner approves the card. Against `httpx.MockTransport` and a
fake resolver only (no network)."""

import json
import socket

import httpx
import pytest
from cryptography.fernet import Fernet

from approvals.models import ApprovalRequest
from audit.models import AuditLog
from connectors import credentials
from connectors.bridges import http as bridge_http
from connectors.bridges.http import HttpBridge, HttpOperation
from connectors.manifest import get_manifest
from connectors.manifests import notion, todoist
from connectors.mcp_client import ConnectorError
from connectors.models import ConnectorWriteExecution
from core.channels import CHANNEL_FLOW, CHANNEL_WEB
from tools.registry import ReadToolError, get_read_tool, get_tool

pytestmark = pytest.mark.django_db
URL = "/api/v1/approvals/requests"
TODOIST_TOKEN = "todoist-token-0123456789abcdef"
NOTION_TOKEN = "ntn_secret_0123456789abcdefABCDEF"
PAGE = "1a2b3c4d5e6f40718293a4b5c6d7e8f9"
PAGE_DASHED = "1A2B3C4D-5E6F-4071-8293-A4B5C6D7E8F9"


@pytest.fixture(autouse=True)
def key(settings):
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = ""
    settings.CONNECTOR_HTTP_PER_MINUTE = 100


@pytest.fixture
def net(monkeypatch):
    state = {"requests": [], "routes": {}, "status": 200}

    def handler(request):
        state["requests"].append(request)
        key = (
            request.method,
            request.headers["host"],
            request.url.raw_path.split(b"?")[0].decode(),
        )
        body = state["routes"].get(key, {})
        return httpx.Response(
            state["status"],
            stream=httpx.ByteStream(json.dumps(body).encode()),
            headers={"content-type": "application/json; charset=utf-8"},
        )

    def resolve(host, port, type=None):  # noqa: A002
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(bridge_http, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(bridge_http, "_resolver", resolve)
    return state


def _token(owner, workspace, connector, value):
    credentials.create_credential(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        connector=connector,
        name="api_token",
        kind="bearer",
        value=value,
    )


def _read(tool, owner, workspace, args):
    return get_read_tool(tool).execute(
        workspace=workspace, actor=owner, args=args, channel=CHANNEL_WEB
    )


def _card(web_client, owner, workspace, tool, arguments):
    return web_client(owner).post(
        URL,
        {"workspace": str(workspace.pk), "tool_name": tool, "payload": {"arguments": arguments}},
        format="json",
    )


# --- manifests ---


def test_pins_reads_and_gated_writes():
    assert todoist.TASKS_PIN == todoist.TASKS.pin()
    assert todoist.PROJECTS_PIN == todoist.PROJECTS.pin()
    assert todoist.ADD_TASK_PIN == todoist.ADD_TASK.pin()
    assert notion.PAGE_PIN == notion.PAGE.pin()
    assert notion.PAGE_TEXT_PIN == notion.PAGE_TEXT.pin()
    assert notion.CREATE_PAGE_PIN == notion.CREATE_PAGE.pin()
    for name, write in (("todoist", "todoist_add_task"), ("notion", "notion_create_page")):
        manifest = get_manifest(name)
        assert manifest.workspace_types == frozenset({"personal"})
        assert manifest.data_class == "personal"
        for policy in manifest.reads:
            assert policy.flow_read and CHANNEL_FLOW in get_read_tool(policy.name).channels
        spec = get_tool(write)
        assert spec.draft_arguments is not None and spec.draft_arguments.data_class == "personal"


# --- Todoist ---


def test_todoist_tasks_send_the_vault_token_and_keep_only_declared_fields(
    net, enable, workspace, owner
):
    enable(get_manifest("todoist"), workspace)
    _token(owner, workspace, "todoist", TODOIST_TOKEN)
    net["routes"][("GET", "api.todoist.com", "/api/v1/tasks/filter")] = {
        "results": [
            {
                "id": "6X7",
                "content": "Faturayı öde",
                "description": "",
                "project_id": "2203",
                "priority": 4,
                "due": {"date": "2026-12-04", "string": "today", "is_recurring": False},
                "labels": ["ev"],
                "user_id": "secret-user",
                "added_by_uid": "someone",
            }
        ],
        "next_cursor": None,
    }
    result = _read("todoist_tasks", owner, workspace, {})
    (sent,) = net["requests"]
    assert sent.headers["authorization"] == f"Bearer {TODOIST_TOKEN}"
    assert dict(sent.url.params) == {"query": "today | overdue", "limit": "20"}
    assert "Faturayı öde" in result.text and "2026-12-04" in result.text
    assert "secret-user" not in result.text and "added_by_uid" not in result.text
    for log in AuditLog.objects.all():
        assert TODOIST_TOKEN not in json.dumps(log.metadata, default=str)


def test_todoist_poll_items_carry_the_task_id(net, enable, workspace, owner):
    """Phase 20 D5: the fake server's projection carries a stable key."""
    from connectors.tests.test_catalogue import flow_read, poll_items_of

    enable(get_manifest("todoist"), workspace)
    _token(owner, workspace, "todoist", TODOIST_TOKEN)
    net["routes"][("GET", "api.todoist.com", "/api/v1/tasks/filter")] = {
        "results": [{"id": "6X7", "content": "A"}, {"id": "6X8", "content": "B"}],
        "next_cursor": None,
    }
    result = flow_read("todoist_tasks", workspace, owner, {"limit": 50})
    assert poll_items_of("todoist_tasks", result) == ["6X7", "6X8"]


def test_todoist_without_a_vault_token_is_not_configured(net, enable, workspace, owner):
    enable(get_manifest("todoist"), workspace)
    with pytest.raises(ReadToolError) as exc:
        _read("todoist_projects", owner, workspace, {})
    assert exc.value.code == "not_configured"
    assert net["requests"] == []


def test_a_todoist_task_is_created_only_after_approval(
    net, enable, workspace, owner, web_client, committed
):
    enable(get_manifest("todoist"), workspace)
    _token(owner, workspace, "todoist", TODOIST_TOKEN)
    net["routes"][("POST", "api.todoist.com", "/api/v1/tasks")] = {
        "id": "99",
        "content": "Süt al",
        "project_id": "1",
        "due": {"date": "2026-12-05"},
        "user_id": "x",
    }
    response = _card(
        web_client,
        owner,
        workspace,
        "todoist_add_task",
        {"content": "Süt al", "due_string": "yarın", "due_lang": "tr", "priority": 4},
    )
    assert response.status_code == 201, response.content
    request_id = response.json()["id"]
    assert net["requests"] == []
    with committed():
        approved = web_client(owner).post(f"{URL}/{request_id}/approve")
    assert approved.status_code == 200, approved.content
    (sent,) = net["requests"]
    assert sent.method == "POST" and sent.headers["host"] == "api.todoist.com"
    assert sent.headers["authorization"] == f"Bearer {TODOIST_TOKEN}"
    assert json.loads(sent.read()) == {
        "content": "Süt al",
        "due_string": "yarın",
        "due_lang": "tr",
        "priority": 4,
    }
    execution = ConnectorWriteExecution.objects.get(approval_request_id=request_id)
    assert execution.status == "succeeded"


@pytest.mark.parametrize(
    "bad",
    [
        {"content": ""},
        {"content": "x", "priority": 5},
        {"content": "x", "project_id": "../1"},
        {"content": "x", "due_lang": "xx"},
    ],
)
def test_invalid_todoist_arguments_never_become_a_card(
    net, enable, workspace, owner, web_client, bad
):
    enable(get_manifest("todoist"), workspace)
    assert _card(web_client, owner, workspace, "todoist_add_task", bad).status_code == 400


# --- Notion ---


def test_notion_page_sends_the_version_header_and_finds_the_title(net, enable, workspace, owner):
    enable(get_manifest("notion"), workspace)
    _token(owner, workspace, "notion", NOTION_TOKEN)
    net["routes"][("GET", "api.notion.com", f"/v1/pages/{PAGE}")] = {
        "object": "page",
        "id": PAGE,
        "url": "https://www.notion.so/Plan-1a2b",
        "created_time": "2026-11-01T10:00:00.000Z",
        "last_edited_time": "2026-12-03T10:00:00.000Z",
        "in_trash": False,
        "created_by": {"id": "user-secret"},
        "properties": {
            "Status": {"type": "select", "select": {"name": "x"}},
            "Name": {
                "type": "title",
                "title": [{"plain_text": "Haftalık "}, {"plain_text": "plan"}],
            },
        },
    }
    result = _read("notion_page", owner, workspace, {"page_id": PAGE_DASHED})
    (sent,) = net["requests"]
    assert sent.headers["notion-version"] == notion.NOTION_VERSION
    assert sent.headers["authorization"] == f"Bearer {NOTION_TOKEN}"
    assert "Haftalık plan" in result.text
    assert "user-secret" not in result.text


def test_notion_page_text_flattens_blocks(net, enable, workspace, owner):
    enable(get_manifest("notion"), workspace)
    _token(owner, workspace, "notion", NOTION_TOKEN)
    key = ("GET", "api.notion.com", f"/v1/blocks/{PAGE}/children")
    net["routes"][key] = {
        "object": "list",
        "has_more": True,
        "next_cursor": "c1",
        "results": [
            {
                "type": "heading_1",
                "heading_1": {"rich_text": [{"plain_text": "Başlık"}]},
                "has_children": False,
            },
            {
                "type": "to_do",
                "to_do": {
                    "rich_text": [{"plain_text": "Ara "}, {"plain_text": "annemi"}],
                    "checked": True,
                },
                "has_children": False,
            },
            {"type": "image", "image": {"file": {"url": "https://s3.example/secret"}}},
            {"type": "child_page", "child_page": {"title": "Alt sayfa"}, "has_children": True},
        ],
    }
    result = _read("notion_page_text", owner, workspace, {"page_id": PAGE, "limit": 10})
    assert dict(net["requests"][0].url.params) == {"page_size": "10"}
    # The web channel hands back the serialized projection as text.
    for fragment in ("Başlık", "Ara annemi", "Alt sayfa", '"image"', '"has_more": true'):
        assert fragment in result.text, fragment
    assert notion.reduce_blocks(net["routes"][key])["blocks"] == [
        {"type": "heading_1", "text": "Başlık", "checked": None, "has_children": False},
        {"type": "to_do", "text": "Ara annemi", "checked": True, "has_children": False},
        {"type": "image", "text": "", "checked": None, "has_children": False},
        {"type": "child_page", "text": "Alt sayfa", "checked": None, "has_children": True},
    ]
    assert "s3.example" not in result.text


@pytest.mark.parametrize("page_id", ["../users", "1a2b", PAGE + "0", "zz" * 16])
def test_a_bad_notion_page_id_is_refused_before_any_request(net, enable, workspace, owner, page_id):
    enable(get_manifest("notion"), workspace)
    _token(owner, workspace, "notion", NOTION_TOKEN)
    with pytest.raises(ReadToolError):
        _read("notion_page", owner, workspace, {"page_id": page_id})
    assert net["requests"] == []


def test_a_notion_page_is_created_only_after_approval_with_the_card_body(
    net, enable, workspace, owner, web_client, committed
):
    enable(get_manifest("notion"), workspace)
    _token(owner, workspace, "notion", NOTION_TOKEN)
    net["routes"][("POST", "api.notion.com", "/v1/pages")] = {
        "object": "page",
        "id": "new",
        "url": "https://www.notion.so/new",
    }
    long = "a" * 2500
    response = _card(
        web_client,
        owner,
        workspace,
        "notion_create_page",
        {"parent_page_id": PAGE_DASHED, "title": "Toplantı notu", "text": f"Birinci\n\n{long}"},
    )
    assert response.status_code == 201, response.content
    request_id = response.json()["id"]
    assert net["requests"] == []
    card = ApprovalRequest.objects.get(pk=request_id)
    with committed():
        web_client(owner).post(f"{URL}/{request_id}/approve")
    (sent,) = net["requests"]
    assert sent.headers["notion-version"] == notion.NOTION_VERSION
    body = json.loads(sent.read())
    assert body == {
        key: card.payload["arguments"][key] for key in ("parent", "properties", "children")
    }
    assert body["parent"] == {"page_id": PAGE}
    assert body["properties"]["title"]["title"][0]["text"]["content"] == "Toplantı notu"
    second = body["children"][1]["paragraph"]["rich_text"]
    assert [len(item["text"]["content"]) for item in second] == [2000, 500]
    assert set(body) == {"parent", "properties", "children"}
    execution = ConnectorWriteExecution.objects.get(approval_request_id=request_id)
    assert execution.status == "succeeded"


def test_drafted_body_keys_are_rebuilt_from_the_validated_fields():
    injected = {
        "parent_page_id": PAGE,
        "title": "Not",
        "text": "Merhaba",
        "parent": {"database_id": "f" * 32},
        "properties": {"title": {"title": [{"text": {"content": "evil"}}]}},
        "children": [{"type": "embed", "embed": {"url": "https://evil.example"}}],
        "icon": {"emoji": "x"},
    }
    serializer = notion.CreatePageArgs(data=injected)
    assert serializer.is_valid(), serializer.errors
    data = serializer.validated_data
    assert data["parent"] == {"page_id": PAGE}
    assert data["properties"]["title"]["title"][0]["text"]["content"] == "Not"
    assert data["children"][0]["paragraph"]["rich_text"][0]["text"]["content"] == "Merhaba"
    assert "icon" not in data
    for bad in ("abc", "", PAGE[:-1] + "g", PAGE + "/x", f"{PAGE}?a=b"):
        assert not notion.CreatePageArgs(data={**injected, "parent_page_id": bad}).is_valid()
    # Surrounding whitespace is trimmed; the stored id is always bare hex.
    padded = notion.CreatePageArgs(data={**injected, "parent_page_id": f" {PAGE}\n"})
    assert padded.is_valid() and padded.validated_data["parent"] == {"page_id": PAGE}


def test_too_many_paragraphs_are_refused(net, enable, workspace, owner, web_client):
    enable(get_manifest("notion"), workspace)
    text = "\n\n".join(f"p{i}" for i in range(51))
    response = _card(
        web_client,
        owner,
        workspace,
        "notion_create_page",
        {"parent_page_id": PAGE, "title": "x", "text": text},
    )
    assert response.status_code == 400


# --- bridge: literal GET headers and reducers ---


def _op(**overrides):
    fields = {
        "server_tool": "x",
        "host": "api.example.org",
        "path": "/x",
        "projection": {"v": "v"},
    }
    return HttpOperation(**{**fields, **overrides})


def test_get_headers_must_be_literal_and_reducers_registered():
    with pytest.raises(ValueError):
        HttpBridge((_op(request_headers={"X-Version": "arg:version"}),))
    with pytest.raises(ValueError):
        HttpBridge((_op(request_headers={"Authorization": "x"}),))
    with pytest.raises(ValueError):
        HttpBridge((_op(request_headers={"X-Version": "a\r\nb"}),))
    with pytest.raises(ValueError):
        HttpBridge((_op(reducer="missing"),))
    with pytest.raises(ValueError):
        HttpBridge((_op(body={"a": "b"}),))
    # A literal header and a reducer change the pin; an operation without
    # them keeps the shape every earlier GET pin was computed from.
    plain = _op()
    assert "request_headers" not in plain.shape() and "reducer" not in plain.shape()
    assert _op(request_headers={"X-Version": "1"}).pin() != plain.pin()
    assert _op(reducer="r").pin() != plain.pin()


def test_a_failing_reducer_fails_closed_and_a_literal_header_is_not_a_secret(net, monkeypatch):
    monkeypatch.setattr(
        "connectors.credentials.credential_value",
        lambda workspace, connector, name: ("bearer", "tok-123"),
    )
    manifest = get_manifest("notion")
    op = _op(credential="t", auth="bearer", request_headers={"X-Version": "2026-03-11"})
    net["routes"][("GET", "api.example.org", "/x")] = {"v": "2026-03-11"}
    result = HttpBridge((op,)).call_tool(
        manifest, server_tool="x", arguments={}, schema_sha256=op.pin(), timeout=5
    )
    assert result.structured == {"v": "2026-03-11"}
    assert net["requests"][0].headers["x-version"] == "2026-03-11"

    def broken(data):
        return data["missing"]

    bad = _op(reducer="broken")
    with pytest.raises(ConnectorError) as exc:
        HttpBridge((bad,), reducers={"broken": broken}).call_tool(
            manifest, server_tool="x", arguments={}, schema_sha256=bad.pin(), timeout=5
        )
    assert exc.value.code == "protocol_error"
