"""Phase 14 closeout e2e, over the owner's HTTP API: the assistant drafts
a flow, the owner saves it, reviews it, approves it by the hashes shown,
and the beat runs it unattended -- a notify-only flow to the end, and a
card flow that waits for the owner's decision and then finishes. No
unattended denial is recorded and nothing outside the allowlist runs."""

import json

import pytest

from approvals.models import ApprovalRequest
from approvals.services import approve_request
from audit.models import AuditLog
from audit.unattended import DENIAL_ACTION
from core.channels import CHANNEL_WEB
from flows import services
from flows.models import FlowRun
from tools import registry

pytestmark = pytest.mark.django_db
BASE = "/api/v1/flows"

DRAFT = {
    "name": "Saatlik hatırlatma",
    "definition": {
        "schema": 1,
        "trigger": {"kind": "schedule", "every_minutes": 60},
        "steps": [
            {"id": "t", "kind": "transform", "set": {"body": "Su iç"}},
            {
                "id": "card",
                "kind": "approval",
                "tool": "fake_e2e_send",
                "args": {"to": "ben", "body": "{{ steps.t.body }}"},
            },
            {"id": "done", "kind": "notify", "text": "karar: {{ steps.card.decision }}"},
        ],
    },
}


class _Result:
    text = json.dumps(DRAFT)


@pytest.fixture
def send_tool():
    executed = []
    registry.register_tool(
        registry.ToolSpec(
            name="fake_e2e_send",
            gated=True,
            create_execution=lambda request: executed.append(request.payload) or "exec-1",
            dispatch=lambda execution_id: None,
            destination_fields=frozenset({"to"}),
        )
    )
    yield executed
    registry.unregister_tool("fake_e2e_send")


def test_draft_save_review_approve_and_the_beat_runs_it(
    owner, workspace, web_client, monkeypatch, send_tool, django_capture_on_commit_callbacks
):
    monkeypatch.setattr(
        "ai_core.gateway.InferenceGateway.complete", lambda self, purpose, messages, **kw: _Result()
    )
    client = web_client(owner)
    draft = client.post(
        f"{BASE}/draft?workspace={workspace.pk}",
        {"request": "Her saat bana su içmeyi hatırlat"},
        format="json",
    ).json()
    assert draft["problems"] == []

    created = client.post(
        f"{BASE}?workspace={workspace.pk}",
        {"name": draft["name"], "definition": draft["definition"]},
        format="json",
    )
    assert created.status_code == 201, created.content
    flow_id = created.json()["id"]
    version_id = created.json()["latest_version"]["id"]
    # A draft never runs on its own.
    assert services.run_due_schedules() == 0

    review = client.get(f"{BASE}/{flow_id}/versions/{version_id}/review").json()["review"]
    assert review["approvable"], review["problems"]
    effects = {(e["effect"], e["subject"]) for e in review["allowlist"]}
    assert effects == {("approval_request", "fake_e2e_send"), ("flow_notify", "run")}
    approved = client.post(
        f"{BASE}/{flow_id}/versions/{version_id}/approve",
        {"sha256": review["sha256"], "allowlist_hash": review["allowlist_hash"]},
        format="json",
    )
    assert approved.status_code == 200, approved.content

    detail = client.get(f"{BASE}/{flow_id}").json()
    assert detail["approved_version"]["trigger"] == {"kind": "schedule", "every_minutes": 60}
    from django.utils.dateparse import parse_datetime

    assert services.run_due_schedules(now=parse_datetime(detail["next_run_at"])) == 1
    run = FlowRun.objects.get(flow_id=flow_id)
    assert (run.trigger_kind, run.status) == ("schedule", "waiting")
    card = ApprovalRequest.objects.get(pk=run.waiting_request_id)
    assert (card.origin, card.payload) == ("flow", {"to": "ben", "body": "Su iç"})
    assert send_tool == []

    with django_capture_on_commit_callbacks(execute=True):
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    run_detail = client.get(f"{BASE}/runs/{run.pk}").json()
    assert run_detail["status"] == "succeeded", run_detail["error_code"]
    assert run_detail["messages"] == ["karar: approved"]
    assert send_tool == [{"to": "ben", "body": "Su iç"}]
    assert not AuditLog.objects.filter(action=DENIAL_ACTION).exists()
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {"flow.draft_requested", "flow.created", "flow.run_finished"} <= actions
