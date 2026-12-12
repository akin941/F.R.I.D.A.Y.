"""Phase 21 D10 (ADR-025 decisions 2-3): preflight `flows_subflows` --
PASS without subflows and with resolving pins; FAIL on transitive drift
(naming the root and the deepest drifted flow), a call tree that is now a
`loop_shape`, or a cyclic static graph; WARN on a callee turned off at any
depth (not drift) and on a lost resume. Details carry flow id prefixes and
closed codes only, never a flow name."""

import dataclasses
from datetime import timedelta

import pytest
from django.utils import timezone

from accounts.services import register_user
from core.channels import CHANNEL_WEB
from flows import services
from flows.models import Flow, FlowRun, FlowVersion
from flows.schema import definition_sha256
from ops import preflight
from ops.preflight import FAIL, PASS, WARN
from tools import registry
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

SECRET = "Gizli akış"
NOTE = {"id": "n", "kind": "notify", "text": "x"}


@pytest.fixture
def owner():
    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def personal(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


class _Args:
    pass


@pytest.fixture
def fake_read():
    spec = registry.ReadToolSpec(
        name="fake_pre",
        description="fake",
        argument_serializer=_Args,
        data_class=registry.DATA_CLASS_FIRM,
        channels=frozenset({"web", "flow"}),
        execute=lambda **kw: registry.ReadResult(text="ok", structured={}),
        is_available=lambda workspace, context=None: True,
        source="fake",
    )
    registry.register_read_tool(spec)
    yield spec
    registry.unregister_read_tool("fake_pre")


@pytest.fixture
def gated_tool():
    spec = registry.ToolSpec(
        name="fake_send",
        gated=True,
        create_execution=lambda request: "exec-1",
        dispatch=lambda execution_id: None,
    )
    registry.register_tool(spec)
    yield
    registry.unregister_tool("fake_send")


def _row():
    return {r.name: r for r in preflight.check_flows()}["flows_subflows"]


def callee(inputs=(), output=""):
    return {"kind": "subflow", "inputs": list(inputs), "output": output}


def call(target, step_id="call"):
    return {"id": step_id, "kind": "subflow", "flow": str(target.pk), "input": {}}


def approved(owner, workspace, trigger, *steps):
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name=SECRET,
        definition={"schema": 1, "trigger": trigger, "steps": list(steps or (NOTE,))},
    )
    return approve(owner, flow)


def approve(owner, flow, version=None):
    version = version or flow.versions.order_by("-number").first()
    preview = services.preview_version(version, actor=owner)
    assert preview["approvable"], preview["problems"]
    services.approve_version(
        version,
        actor=owner,
        channel=CHANNEL_WEB,
        sha256=version.sha256,
        allowlist_hash=preview["allowlist_hash"],
    )
    flow.refresh_from_db()
    return flow


@pytest.fixture
def tree(owner, personal, fake_read):
    grandchild = approved(
        owner,
        personal,
        callee(),
        {"id": "r", "kind": "read", "tool": "fake_pre", "args": {"q": "x"}},
    )
    child = approved(owner, personal, callee(), call(grandchild))
    root = approved(owner, personal, {"kind": "schedule", "every_minutes": 60}, call(child))
    return root, child, grandchild


def test_no_subflow_passes(owner, personal):
    approved(owner, personal, {"kind": "manual"})
    row = _row()
    assert (row.status, row.detail) == (PASS, "no subflow")


def test_a_resolving_tree_passes(tree):
    row = _row()
    assert row.status == PASS, row.detail
    assert SECRET not in row.detail


def test_a_read_tool_change_under_a_grandchild_fails_naming_root_and_grandchild(tree, fake_read):
    root, _, grandchild = tree
    registry.unregister_read_tool("fake_pre")
    registry.register_read_tool(dataclasses.replace(fake_read, scope_fields=frozenset({"q"})))
    row = _row()
    assert row.status == FAIL
    assert f"flow:{str(root.pk)[:8]}" in row.detail
    assert f"deepest: flow:{str(grandchild.pk)[:8]}" in row.detail
    assert SECRET not in row.detail


def test_a_re_approved_callee_fails_its_callers(owner, tree):
    root, child, grandchild = tree
    changed = services.create_version(
        grandchild,
        actor=owner,
        channel=CHANNEL_WEB,
        definition={"schema": 1, "trigger": callee(), "steps": [NOTE]},
    )
    approve(owner, grandchild, changed)
    row = _row()
    assert row.status == FAIL
    assert f"deepest: flow:{str(grandchild.pk)[:8]}" in row.detail


def test_a_disabled_grandchild_only_warns(owner, tree):
    root, _, grandchild = tree
    services.update_flow(grandchild, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    row = _row()
    assert row.status == WARN, row.detail
    assert f"flow:{str(grandchild.pk)[:8]}" in row.detail and "subflow_unavailable" in row.detail


def test_a_call_tree_that_is_now_a_loop_shape_fails(owner, personal, gated_tool):
    """A caller saved and approved before the loop-shape rule followed the
    call graph (forged here: an approved version row written directly)."""
    carded = approved(
        owner,
        personal,
        callee(),
        {"id": "card", "kind": "approval", "tool": "fake_send", "args": {"to": "x"}},
    )
    definition = {
        "schema": 1,
        "trigger": {
            "kind": "event",
            "event": "approvals.decided",
            "subject": "",
            "condition": "decision=expired",
        },
        "steps": [call(carded)],
    }
    flow = Flow.objects.create(workspace=personal, name=SECRET, created_by=owner)
    from flows import approval

    FlowVersion.objects.create(
        flow=flow,
        number=1,
        definition=definition,
        sha256=definition_sha256(definition),
        status=FlowVersion.Status.APPROVED,
        created_by=owner,
        effect_allowlist=approval.effect_allowlist(definition, workspace_id=personal.pk),
    )
    row = _row()
    assert row.status == FAIL and "loop_shape" in row.detail


def test_a_cyclic_static_graph_fails(owner, personal):
    """Two approved versions that call each other (forged: the approvals
    refuse it) fail closed -- as drift, since neither pin can hold."""
    a = Flow.objects.create(workspace=personal, name=SECRET, created_by=owner)
    b = Flow.objects.create(workspace=personal, name=SECRET, created_by=owner)
    for me, other in ((a, b), (b, a)):
        definition = {"schema": 1, "trigger": callee(), "steps": [call(other)]}
        FlowVersion.objects.create(
            flow=me,
            number=1,
            definition=definition,
            sha256=definition_sha256(definition),
            status=FlowVersion.Status.APPROVED,
            created_by=owner,
            effect_allowlist=[{"effect": "subflow", "subject": str(other.pk), "fingerprint": ""}],
        )
    row = _row()
    assert row.status == FAIL


def test_a_lost_resume_warns(owner, personal):
    leaf = approved(owner, personal, callee())
    caller = approved(owner, personal, {"kind": "schedule", "every_minutes": 60}, call(leaf))
    old = timezone.now() - timedelta(minutes=10)
    parent = FlowRun.objects.create(
        workspace=personal,
        flow=caller,
        version=caller.versions.get(status="approved"),
        trigger_kind="schedule",
        requested_by=owner,
        status=FlowRun.Status.WAITING,
    )
    child = FlowRun.objects.create(
        workspace=personal,
        flow=leaf,
        version=leaf.versions.get(status="approved"),
        trigger_kind="subflow",
        requested_by=owner,
        status=FlowRun.Status.SUCCEEDED,
        finished_at=old,
        parent_run=parent,
    )
    FlowRun.objects.filter(pk=parent.pk).update(
        state={"subflow_step": "call", "child_run": str(child.pk), "next": 1}
    )
    row = _row()
    assert row.status == WARN and f"run:{str(parent.pk)[:8]}" in row.detail
    FlowRun.objects.filter(pk=child.pk).update(finished_at=timezone.now())
    assert _row().status == PASS
