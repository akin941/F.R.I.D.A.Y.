"""Shared fixtures for Friday's MCP endpoint (Phase 17 D9). Tokens are
minted through the real web mint endpoint; the MCP client is a plain
bearer `APIClient` (no web session anywhere on the MCP path)."""

import json

import pytest
from rest_framework.test import APIClient

from accounts.services import register_user
from core.channels import CHANNEL_WEB
from workspaces.models import Workspace, WorkspaceMember
from workspaces.services import create_firm_workspace

PASSWORD = "Str0ngDevPass!42"
URL = "/api/v1/mcp"


@pytest.fixture(autouse=True)
def _mcp_on(settings):
    settings.MCP_SERVER_ENABLED = True
    settings.MCP_RATE = "1000/min"


@pytest.fixture(autouse=True)
def _no_gateway(monkeypatch):
    """No MCP tool may make an LLM or embedding call (brief D9): any
    gateway call on this suite's paths fails the test."""
    from ai_core.gateway import InferenceGateway

    def refuse(*args, **kwargs):
        raise AssertionError("the MCP path must never call the inference gateway")

    for name in ("embed", "complete", "stream"):
        if hasattr(InferenceGateway, name):
            monkeypatch.setattr(InferenceGateway, name, refuse)


def _user(email):
    return register_user(email=email, password=PASSWORD, name=email.split("@")[0])


@pytest.fixture
def owner(db):
    user = _user("owner@test.dev")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def personal(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


@pytest.fixture
def firm(owner):
    return create_firm_workspace(actor=owner, name="Acme", channel=CHANNEL_WEB)


@pytest.fixture
def member(firm):
    user = _user("member@test.dev")
    WorkspaceMember.objects.create(workspace=firm, user=user, role=WorkspaceMember.Role.MEMBER)
    return user


@pytest.fixture
def mint(web_client, owner, personal):
    """`mint(kind="mcp", scopes=[...], user=..., workspace=...)` -> the
    mint response (raw token in `data["token"]` on 201)."""

    def make(*, kind="mcp", user=None, workspace=None, **extra):
        user = user or owner
        workspace = workspace or personal
        return web_client(user).post(
            "/api/v1/auth/tokens",
            {"workspace": str(workspace.id), "name": f"{kind} token", "kind": kind, **extra},
            format="json",
        )

    return make


@pytest.fixture
def mcp_token(mint):
    response = mint()
    assert response.status_code == 201, response.data
    return response.data["token"]


@pytest.fixture
def personal_token(mint):
    response = mint(scopes=["firm", "personal"])
    assert response.status_code == 201, response.data
    return response.data["token"]


def bearer(raw):
    client = APIClient()
    if raw is not None:
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    return client


def rpc(raw, method, params=None, *, request_id=1, **headers):
    message = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        message["id"] = request_id
    if params is not None:
        message["params"] = params
    return bearer(raw).post(
        URL, data=json.dumps(message), content_type="application/json", **headers
    )


def call(raw, tool, arguments=None, **headers):
    params = {"name": tool}
    if arguments is not None:
        params["arguments"] = arguments
    return rpc(raw, "tools/call", params, **headers)


def body(response):
    return json.loads(response.content)


def result_text(response):
    data = body(response)
    assert "result" in data, data
    return data["result"]["content"][0]["text"]


def result_json(response):
    """The JSON inside the `<friday_data>` fence."""
    text = result_text(response)
    start = text.index("\n", text.index("<friday_data")) + 1
    end = text.rindex("\n</friday_data>")
    return json.loads(text[start:end])
