"""Phase 14 branch 2c (ADR-019 decisions 3-4): the approval step proposes a
card, the run waits, the owner's decision resumes it; destination pinning,
card caps, cancel revokes the card."""

import pytest

from approvals.models import ApprovalRequest
from approvals.services import approve_request, reject_request, revoke_request
from core.channels import CHANNEL_WEB
from flows import services
from flows.models import FlowRun, FlowStepRun
from tools import registry

pytestmark = pytest.mark.django_db


@pytest.fixture
def gated_tool():
    made = []

    def make(name, *, destination_fields=None, proposable=True):
        executed = []
        spec = registry.ToolSpec(
            name=name,
            gated=True,
            create_execution=lambda request: executed.append(request.payload) or "exec-1",
            dispatch=lambda execution_id: None,
            destination_fields=destination_fields,
            proposable=proposable,
        )
        registry.register_tool(spec)
        made.append(name)
        return executed

    yield make
    for name in made:
        registry.unregister_tool(name)


def definition(*steps):
    return {"schema": 1, "trigger": {"kind": "manual"}, "steps": list(steps)}


CARD_FLOW = (
    {"id": "t", "kind": "transform", "set": {"body": "Merhaba {{ input.who }}"}},
    {
        "id": "card",
        "kind": "approval",
        "tool": "fake_send",
        "args": {"to": "ekip", "body": "{{ steps.t.body }}"},
    },
    {"id": "done", "kind": "notify", "text": "karar: {{ steps.card.decision }}"},
)


def manual_run(owner, workspace, *steps, run_input=None):
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="C",
        definition=definition(*steps),
    )
    run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB, run_input=run_input)
    run.refresh_from_db()
    return flow, run


def card_of(run):
    return ApprovalRequest.objects.get(pk=run.waiting_request_id)


def test_the_run_waits_for_the_card_and_resumes_on_approval(
    owner, workspace, gated_tool, django_capture_on_commit_callbacks
):
    executed = gated_tool("fake_send")
    _, run = manual_run(owner, workspace, *CARD_FLOW, run_input={"who": "Ada"})
    assert run.status == FlowRun.Status.WAITING
    card = card_of(run)
    assert (card.origin, card.requested_channel, card.status) == ("flow", "system", "pending")
    assert card.payload == {"to": "ekip", "body": "Merhaba Ada"}
    assert run.messages == []
    with django_capture_on_commit_callbacks(execute=True):
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    assert run.status == FlowRun.Status.SUCCEEDED, run.error_code
    assert run.messages == ["karar: approved"]
    assert executed == [{"to": "ekip", "body": "Merhaba Ada"}]
    assert run.waiting_request_id is None and run.state == {}
    step = FlowStepRun.objects.get(run=run, step_id="card")
    assert step.output == {"request_id": str(card.pk), "decision": "approved"}


@pytest.mark.parametrize("how", ["reject", "revoke"])
def test_a_declined_or_withdrawn_card_ends_the_run(
    owner, workspace, gated_tool, django_capture_on_commit_callbacks, how
):
    gated_tool("fake_send")
    _, run = manual_run(owner, workspace, *CARD_FLOW, run_input={"who": "Ada"})
    card = card_of(run)
    with django_capture_on_commit_callbacks(execute=True):
        if how == "reject":
            reject_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
        else:
            revoke_request(approval_request=card, actor=None)
    run.refresh_from_db()
    expected = "card_rejected" if how == "reject" else "card_expired"
    assert (run.status, run.error_code) == (FlowRun.Status.CANCELLED, expected)
    assert run.messages == []


def test_a_duplicate_decision_delivery_is_a_no_op(
    owner, workspace, gated_tool, django_capture_on_commit_callbacks
):
    from flows.tasks import resume_run

    gated_tool("fake_send")
    _, run = manual_run(owner, workspace, *CARD_FLOW, run_input={"who": "Ada"})
    card = card_of(run)
    with django_capture_on_commit_callbacks(execute=True):
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    resume_run(str(card.pk), "rejected")
    run.refresh_from_db()
    assert run.status == FlowRun.Status.SUCCEEDED and run.messages == ["karar: approved"]


def test_the_pending_card_cap(owner, workspace, gated_tool, settings):
    gated_tool("fake_send")
    settings.FLOWS_MAX_PENDING_CARDS = 1
    _, first = manual_run(owner, workspace, *CARD_FLOW, run_input={"who": "A"})
    assert first.status == FlowRun.Status.WAITING
    _, second = manual_run(owner, workspace, *CARD_FLOW, run_input={"who": "B"})
    assert (second.status, second.error_code) == (FlowRun.Status.FAILED, "card_limit")
    assert ApprovalRequest.objects.filter(origin="flow").count() == 1


def test_cancelling_a_waiting_run_withdraws_its_card(owner, workspace, gated_tool, web_client):
    gated_tool("fake_send")
    _, run = manual_run(owner, workspace, *CARD_FLOW, run_input={"who": "A"})
    card = card_of(run)
    response = web_client(owner).post(f"/api/v1/flows/runs/{run.pk}/cancel")
    assert response.status_code == 200, response.content
    card.refresh_from_db()
    run.refresh_from_db()
    assert card.status == "expired" and run.status == "cancelled" and run.finished_at


@pytest.mark.parametrize(
    ("step", "code"),
    [
        ({"id": "c", "kind": "approval", "tool": "no_such_tool"}, "unknown_tool"),
        ({"id": "c", "kind": "approval", "tool": "fake_person_only"}, "unknown_tool"),
        (
            {
                "id": "l",
                "kind": "foreach",
                "items": "{{ input.xs }}",
                "steps": [{"id": "c", "kind": "approval", "tool": "fake_send"}],
            },
            "approval_in_loop",
        ),
    ],
)
def test_approval_step_validation(owner, workspace, gated_tool, step, code):
    gated_tool("fake_send")
    gated_tool("fake_person_only", proposable=False)
    with pytest.raises(services.FlowsError) as exc:
        services.create_flow(
            actor=owner,
            workspace=workspace,
            channel=CHANNEL_WEB,
            name="V",
            definition=definition(step),
        )
    assert code in {c for _, c in exc.value.problems}


@pytest.mark.parametrize(
    ("destination_fields", "approvable"),
    [(None, False), (frozenset({"to"}), True), (frozenset({"to", "body"}), False)],
)
def test_destination_fields_must_be_pinned(
    owner, workspace, gated_tool, destination_fields, approvable
):
    gated_tool("fake_send", destination_fields=destination_fields)
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="D",
        definition=definition(*CARD_FLOW),
    )
    preview = services.preview_version(flow.versions.get())
    assert preview["approvable"] is approvable
    if not approvable:
        assert {"path": "steps[1].args.body", "code": "unpinned_destination"} in preview["problems"]
    assert {"effect": "approval_request", "subject": "fake_send", "fingerprint": ""} in (
        preview["allowlist"]
    )


def test_an_unattended_run_proposes_only_its_allowlisted_card_and_resumes(
    owner, workspace, gated_tool, django_capture_on_commit_callbacks
):
    executed = gated_tool("fake_send", destination_fields=frozenset({"to"}))
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="U",
        definition=definition(*CARD_FLOW),
    )
    version = flow.versions.get()
    preview = services.preview_version(version)
    services.approve_version(
        version,
        actor=owner,
        channel=CHANNEL_WEB,
        sha256=version.sha256,
        allowlist_hash=preview["allowlist_hash"],
    )
    run = services.start_unattended_run(flow, trigger_kind="schedule", run_input={"who": "Bo"})
    run.refresh_from_db()
    assert run.status == FlowRun.Status.WAITING, run.error_code
    card = card_of(run)
    with django_capture_on_commit_callbacks(execute=True):
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    assert run.status == FlowRun.Status.SUCCEEDED, run.error_code
    assert executed == [{"to": "ekip", "body": "Merhaba Bo"}]
