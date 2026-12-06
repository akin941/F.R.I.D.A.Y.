"""Phase 15 closeout e2e (across `connectors` and `flows`, so it lives in
`ops`): an approved flow reads the owner's Todoist tasks unattended with
the vault token, and proposes a Notion page card that is sent only after
the owner approves it. A keyed connector without its credential fails the
run closed. Against `httpx.MockTransport` and a fake resolver only."""

import json
import socket

import httpx
import pytest
from cryptography.fernet import Fernet

from accounts.services import register_user
from approvals.models import ApprovalRequest
from approvals.services import approve_request
from audit.models import AuditLog
from connectors import credentials
from connectors.bridges import http as bridge_http
from connectors.services import set_binding_enabled
from core.channels import CHANNEL_FLOW, CHANNEL_WEB
from flows import services as flow_services
from flows.models import FlowRun
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db
TOKEN = "todoist-token-0123456789abcdef"
NOTION_SECRET = "ntn_secret_0123456789abcdefABCDEF"
PAGE = "1a2b3c4d5e6f40718293a4b5c6d7e8f9"
# A flow writes the dashed UUID form: the flow scrubber treats 32 bare hex
# characters as a possible secret and redacts them (fail closed).
PAGE_DASHED = "1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9"


@pytest.fixture(autouse=True)
def key(settings):
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = ""
    settings.CONNECTOR_HTTP_PER_MINUTE = 100


@pytest.fixture
def owner(db):
    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner)


@pytest.fixture
def committed(django_capture_on_commit_callbacks):
    def _committed():
        return django_capture_on_commit_callbacks(execute=True)

    return _committed


@pytest.fixture
def net(monkeypatch):
    state = {"requests": []}

    def handler(request):
        state["requests"].append(request)
        if request.headers["host"] == "api.todoist.com":
            body = {
                "results": [
                    {"id": "1", "content": "Faturayı öde", "priority": 4, "due": None},
                ],
                "next_cursor": None,
            }
        else:
            body = {"object": "page", "id": "new", "url": "https://www.notion.so/new"}
        return httpx.Response(
            200,
            stream=httpx.ByteStream(json.dumps(body).encode()),
            headers={"content-type": "application/json"},
        )

    monkeypatch.setattr(bridge_http, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(
        bridge_http,
        "_resolver",
        lambda host, port, type=None: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    return state


def _enable(owner, workspace, committed, name):
    with committed():
        set_binding_enabled(
            workspace=workspace, actor=owner, connector=name, enabled=True, channel=CHANNEL_WEB
        )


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


def _approved_flow(owner, workspace, steps):
    flow = flow_services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="Sabah",
        definition={
            "schema": 1,
            "trigger": {"kind": "schedule", "every_minutes": 60},
            "steps": steps,
        },
    )
    version = flow.versions.get()
    preview = flow_services.preview_version(version)
    assert preview["problems"] == [], preview["problems"]
    flow_services.approve_version(
        version,
        actor=owner,
        channel=CHANNEL_WEB,
        sha256=preview["sha256"],
        allowlist_hash=preview["allowlist_hash"],
    )
    flow.refresh_from_db()
    return flow


STEPS = [
    {"id": "tasks", "kind": "read", "tool": "todoist_tasks", "args": {"query": "today"}},
    {
        "id": "note",
        "kind": "approval",
        "tool": "notion_create_page",
        "args": {"parent_page_id": PAGE_DASHED, "title": "Bugün", "text": "Günün görevleri"},
    },
]


def test_a_flow_reads_todoist_with_the_vault_token_and_proposes_a_notion_page(
    net, owner, workspace, committed
):
    for name in ("todoist", "notion"):
        _enable(owner, workspace, committed, name)
    _token(owner, workspace, "todoist", TOKEN)
    _token(owner, workspace, "notion", NOTION_SECRET)
    flow = _approved_flow(owner, workspace, STEPS)
    with committed():
        assert flow_services.run_due_schedules(now=flow.next_run_at) == 1
    run = FlowRun.objects.get(flow=flow)
    assert run.status == "waiting", run.error_code
    (read,) = net["requests"]
    assert read.headers["host"] == "api.todoist.com"
    assert read.headers["authorization"] == f"Bearer {TOKEN}"
    log = AuditLog.objects.filter(action="connector.read").latest("created_at")
    assert log.metadata["channel"] == CHANNEL_FLOW and log.metadata["outcome"] == "ok"
    card = ApprovalRequest.objects.get(pk=run.waiting_request_id)
    with committed():
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    sent = net["requests"][1]
    assert sent.headers["host"] == "api.notion.com"
    assert sent.headers["authorization"] == f"Bearer {NOTION_SECRET}"
    assert json.loads(sent.read())["parent"] == {"page_id": PAGE}
    run.refresh_from_db()
    assert run.status == "succeeded", run.error_code
    for row in AuditLog.objects.all():
        dumped = json.dumps(row.metadata, default=str)
        assert TOKEN not in dumped and NOTION_SECRET not in dumped


def test_a_bare_hex_page_id_in_a_flow_is_redacted_and_the_card_refused(
    net, owner, workspace, committed
):
    _enable(owner, workspace, committed, "notion")
    _token(owner, workspace, "notion", NOTION_SECRET)
    step = {**STEPS[1], "args": {**STEPS[1]["args"], "parent_page_id": PAGE}}
    flow = _approved_flow(owner, workspace, [step])
    with committed():
        flow_services.run_due_schedules(now=flow.next_run_at)
    run = FlowRun.objects.get(flow=flow)
    assert (run.status, run.error_code) == ("failed", "card_refused")
    assert net["requests"] == []


def test_a_keyed_read_without_its_credential_fails_the_run_closed(net, owner, workspace, committed):
    _enable(owner, workspace, committed, "todoist")
    flow = _approved_flow(owner, workspace, STEPS[:1])
    with committed():
        flow_services.run_due_schedules(now=flow.next_run_at)
    run = FlowRun.objects.get(flow=flow)
    assert (run.status, run.error_code) == ("failed", "read_refused")
    (read,) = AuditLog.objects.filter(action="connector.read")
    assert read.metadata["outcome"] == "not_configured"
    assert net["requests"] == []
