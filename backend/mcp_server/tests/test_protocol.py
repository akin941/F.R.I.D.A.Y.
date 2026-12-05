"""Protocol conformance of Friday's MCP endpoint against the MCP spec shape
(Streamable HTTP, JSON-RPC 2.0): initialize, notifications, ping,
tools/list, tools/call, and every error path (Phase 17 D9)."""

import json

import pytest

from mcp_server.protocol import LATEST_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS
from mcp_server.tests.conftest import URL, bearer, body, call, rpc
from tasks.models import Task

pytestmark = pytest.mark.django_db

FIRM_TOOLS = {
    "tasks_list",
    "notices_list",
    "approvals_list",
    "propose_task",
    "propose_approval",
}


# --- lifecycle -----------------------------------------------------------------


@pytest.mark.parametrize("version", SUPPORTED_PROTOCOL_VERSIONS)
def test_initialize_echoes_a_supported_version(mcp_token, version):
    response = rpc(
        mcp_token,
        "initialize",
        {
            "protocolVersion": version,
            "capabilities": {},
            "clientInfo": {"name": "claude-code", "version": "2"},
        },
    )
    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    data = body(response)
    assert data["jsonrpc"] == "2.0" and data["id"] == 1
    result = data["result"]
    assert result["protocolVersion"] == version
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["serverInfo"]["name"] == "friday"
    assert "never approve" in result["instructions"] or "never" in result["instructions"]
    # No resources, prompts, logging or sampling capability is offered.
    assert set(result["capabilities"]) == {"tools"}


def test_initialize_answers_the_latest_version_for_an_unknown_one(mcp_token):
    data = body(rpc(mcp_token, "initialize", {"protocolVersion": "1999-01-01"}))
    assert data["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION


def test_a_notification_is_accepted_with_no_body(mcp_token):
    response = rpc(mcp_token, "notifications/initialized", request_id=None)
    assert response.status_code == 202
    assert response.content == b""


def test_a_client_response_is_accepted(mcp_token):
    response = bearer(mcp_token).post(
        URL,
        data=json.dumps({"jsonrpc": "2.0", "id": 7, "result": {}}),
        content_type="application/json",
    )
    assert response.status_code == 202


def test_ping(mcp_token):
    data = body(rpc(mcp_token, "ping", request_id="abc"))
    assert data == {"jsonrpc": "2.0", "id": "abc", "result": {}}


# --- tools/list ----------------------------------------------------------------


def test_tools_list_firm_scope(mcp_token):
    data = body(rpc(mcp_token, "tools/list"))
    tools = data["result"]["tools"]
    assert {tool["name"] for tool in tools} == FIRM_TOOLS
    for tool in tools:
        assert isinstance(tool["description"], str) and tool["description"]
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert isinstance(schema["properties"], dict)
        assert tool["annotations"]["destructiveHint"] is False


def test_tools_list_personal_scope_adds_the_personal_reads(personal_token):
    tools = body(rpc(personal_token, "tools/list"))["result"]["tools"]
    assert {tool["name"] for tool in tools} == FIRM_TOOLS | {"memory_search", "session_search"}


def test_no_tool_decides_runs_deletes_or_sends(personal_token):
    names = {tool["name"] for tool in body(rpc(personal_token, "tools/list"))["result"]["tools"]}
    for forbidden in ("approve", "decide", "reject", "delete", "send", "run", "settings"):
        assert not any(forbidden in name for name in names)


# --- tools/call ----------------------------------------------------------------


def test_tools_call_returns_text_content(mcp_token, owner, personal):
    Task.objects.create(workspace=personal, title="Ship the MCP server", created_by=owner)
    response = call(mcp_token, "tasks_list")
    assert response.status_code == 200
    result = body(response)["result"]
    assert result["isError"] is False
    assert result["content"][0]["type"] == "text"
    assert "Ship the MCP server" in result["content"][0]["text"]


# --- errors --------------------------------------------------------------------


def test_unknown_method(mcp_token):
    data = body(rpc(mcp_token, "resources/list"))
    assert data["error"]["code"] == -32601
    assert data["id"] == 1


@pytest.mark.parametrize("method", ["prompts/list", "sampling/createMessage", "logging/setLevel"])
def test_unoffered_features_are_method_not_found(mcp_token, method):
    assert body(rpc(mcp_token, method))["error"]["code"] == -32601


def test_unknown_tool_is_invalid_params(mcp_token):
    data = body(call(mcp_token, "approve_request", {"id": "x"}))
    assert data["error"]["code"] == -32602


@pytest.mark.parametrize(
    "arguments",
    [
        {"limit": "5"},
        {"limit": 0},
        {"limit": 1000},
        {"limit": True},
        {"surprise": 1},
        [],
    ],
)
def test_bad_arguments_are_invalid_params(mcp_token, arguments):
    data = body(call(mcp_token, "tasks_list", arguments))
    assert data["error"]["code"] == -32602


def test_missing_required_argument(mcp_token):
    data = body(call(mcp_token, "propose_task", {"notes": "no title"}))
    assert data["error"]["code"] == -32602


def test_missing_tool_name(mcp_token):
    data = body(rpc(mcp_token, "tools/call", {"arguments": {}}))
    assert data["error"]["code"] == -32602


def test_parse_error(mcp_token):
    response = bearer(mcp_token).post(URL, data="{not json", content_type="application/json")
    assert response.status_code == 400
    assert body(response)["error"]["code"] == -32700
    assert body(response)["id"] is None


@pytest.mark.parametrize(
    "message",
    [
        {"jsonrpc": "1.0", "id": 1, "method": "ping"},
        {"id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "id": True, "method": "ping"},
        {"jsonrpc": "2.0", "id": None, "method": "ping"},
        {"jsonrpc": "2.0", "id": 1, "method": 5},
        {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": [1]},
        "ping",
    ],
)
def test_invalid_request(mcp_token, message):
    response = bearer(mcp_token).post(
        URL, data=json.dumps(message), content_type="application/json"
    )
    assert response.status_code == 400
    assert body(response)["error"]["code"] == -32600


def test_batches_are_refused(mcp_token):
    batch = [{"jsonrpc": "2.0", "id": 1, "method": "ping"}]
    response = bearer(mcp_token).post(URL, data=json.dumps(batch), content_type="application/json")
    assert response.status_code == 400
    assert body(response)["error"]["code"] == -32600


def test_wrong_content_type(mcp_token):
    response = bearer(mcp_token).post(URL, data="ping", content_type="text/plain")
    assert response.status_code == 415


def test_oversized_body(mcp_token):
    big = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"x": "a" * 300000}})
    response = bearer(mcp_token).post(URL, data=big, content_type="application/json")
    assert response.status_code == 413
    assert json.loads(response.content) == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": "Request too large"},
    }


def test_an_oversized_declared_length_is_refused_before_the_body_is_read(
    mcp_token, settings, monkeypatch
):
    """The 256 KB cap is checked against `Content-Length` first: the body
    is never read, and a body beyond Django's own upload cap still gets
    the JSON-RPC 413 (not Django's plain 400)."""
    from django.core.handlers.wsgi import WSGIRequest

    settings.DATA_UPLOAD_MAX_MEMORY_SIZE = 300_000

    def never(self):
        raise AssertionError("the body must not be read")

    big = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"x": "a" * 400_000}})
    monkeypatch.setattr(WSGIRequest, "body", property(never))
    response = bearer(mcp_token).post(URL, data=big, content_type="application/json")
    assert response.status_code == 413
    assert json.loads(response.content)["error"]["code"] == -32600


@pytest.mark.parametrize("value", ["", "abc", "\u00b2", "\u0661\u0662", " 12x", "-5"])
def test_a_malformed_declared_length_counts_as_zero(value):
    """Non-ASCII digits (`²`, Arabic-Indic) pass `str.isdigit` but not
    `int`; a malformed length must never raise (it reads as 0)."""
    from django.test import RequestFactory

    from mcp_server.views import _declared_length

    request = RequestFactory().post(URL)
    request.META["CONTENT_LENGTH"] = value
    assert _declared_length(request) == 0


def test_get_has_no_sse_stream(mcp_token):
    assert bearer(mcp_token).get(URL).status_code == 405


def test_delete_is_not_allowed(mcp_token):
    assert bearer(mcp_token).delete(URL).status_code == 405


def test_unsupported_protocol_version_header(mcp_token):
    response = rpc(mcp_token, "ping", HTTP_MCP_PROTOCOL_VERSION="2020-01-01")
    assert response.status_code == 400


def test_supported_protocol_version_header(mcp_token):
    response = rpc(mcp_token, "ping", HTTP_MCP_PROTOCOL_VERSION=LATEST_PROTOCOL_VERSION)
    assert response.status_code == 200


# --- loopback / browser guards -------------------------------------------------


def test_disabled_endpoint_is_404(settings, mcp_token):
    settings.MCP_SERVER_ENABLED = False
    assert rpc(mcp_token, "ping").status_code == 404


def test_disabled_endpoint_still_refuses_other_credentials_first(settings, mint):
    # Every other credential keeps its 401/403 here, as on every route.
    settings.MCP_SERVER_ENABLED = False
    assert rpc(None, "ping").status_code == 401
    assert rpc(mint(kind="cli").data["token"], "ping").status_code == 403


def test_a_request_with_an_origin_header_is_refused(mcp_token):
    response = rpc(mcp_token, "ping", HTTP_ORIGIN="http://localhost:3001")
    assert response.status_code == 403
    assert "Access-Control-Allow-Origin" not in response


def test_no_cors_headers_on_a_preflight(mcp_token):
    response = bearer(mcp_token).options(
        URL,
        HTTP_ORIGIN="http://localhost:3001",
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
    )
    assert "Access-Control-Allow-Origin" not in response
    assert "Access-Control-Allow-Headers" not in response


def test_cors_still_applies_elsewhere():
    from django.conf import settings
    from django.test import Client

    origin = settings.CORS_ALLOWED_ORIGINS[0]
    response = Client().options(
        "/api/v1/auth/me", HTTP_ORIGIN=origin, HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET"
    )
    assert response.get("Access-Control-Allow-Origin") == origin


def test_a_foreign_host_is_refused(mcp_token):
    response = rpc(mcp_token, "ping", HTTP_HOST="evil.example")
    assert response.status_code == 400


def test_the_route_is_exactly_one_path():
    from django.urls import resolve

    assert resolve("/api/v1/mcp").url_name == "mcp-endpoint"
