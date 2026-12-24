"""Phase 21 branch 1 (ADR-025 decisions 1-3): subflow steps -- the schema,
the workspace and call-graph checks, pinning and transitive drift, the
child run (its own context, shared budgets, the input/output contracts),
no approval inheritance, depth, error propagation and loop shape through
callees. The wait paths, cancel, the sweep, the API and D8 are in
`test_subflow_runtime.py`; preflight `flows_subflows` in
`ops/tests/test_preflight_subflows.py` (`flows` may not import `ops`)."""

import ast
import dataclasses
import inspect
import uuid
from datetime import timedelta

import pytest
from django.db import transaction
from django.utils import timezone

from approvals.models import ApprovalRequest
from approvals.services import approve_request, reject_request
from audit.models import AuditLog
from audit.unattended import DenialRecorder
from core import events
from core.channels import CHANNEL_FLOW, CHANNEL_WEB
from core.context import request_id_var
from core.unattended import UnattendedDenied, unattended_run
from flows import approval, engine, schema, services, subflows, triggers
from flows.event_kinds import RUN_FINISHED
from flows.models import Flow, FlowRun, FlowStepRun, FlowTriggerQueue, FlowVersion
from tools import registry
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

MANUAL = {"kind": "manual"}
SCHEDULE = {"kind": "schedule", "every_minutes": 60}
ERROR = {"kind": "error"}
NOTE = {"id": "n", "kind": "notify", "text": "bitti"}


# --- helpers ------------------------------------------------------------------


def definition(trigger, *steps):
    return {"schema": 1, "trigger": dict(trigger), "steps": list(steps or (NOTE,))}


def callee_trigger(inputs=(), output=""):
    return {"kind": "subflow", "inputs": list(inputs), "output": output}


def call(target, step_id="call", **mapping):
    flow_id = target if isinstance(target, str) else str(target.pk)
    return {"id": step_id, "kind": "subflow", "flow": flow_id, "input": mapping}


def create(owner, workspace, trigger, *steps, name="F"):
    return services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name=name,
        definition=definition(trigger, *steps),
    )


def new_version(owner, flow, trigger, *steps):
    return services.create_version(
        flow, actor=owner, channel=CHANNEL_WEB, definition=definition(trigger, *steps)
    )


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


def approved(owner, workspace, trigger, *steps, name="F"):
    return approve(owner, create(owner, workspace, trigger, *steps, name=name))


def problem_codes(exc):
    return {code for _, code in exc.problems}


def start(flow, trigger_kind="schedule", **kwargs):
    run = services.start_unattended_run(flow, trigger_kind=trigger_kind, **kwargs)
    run.refresh_from_db()
    return run


def child_of(run):
    return FlowRun.objects.get(parent_run=run)


def step_row(run, step_id="call"):
    return FlowStepRun.objects.get(run=run, step_id=step_id, path=step_id)


@pytest.fixture
def gated_tool():
    made = []

    def make(name, *, destination_fields=None):
        executed = []
        spec = registry.ToolSpec(
            name=name,
            gated=True,
            create_execution=lambda request: executed.append(request.payload) or "exec-1",
            dispatch=lambda execution_id: None,
            destination_fields=destination_fields,
        )
        registry.register_tool(spec)
        made.append(name)
        return executed

    yield make
    for name in made:
        registry.unregister_tool(name)


CARD = {"id": "card", "kind": "approval", "tool": "fake_send", "args": {"to": "ekip"}}


def decide(card, how, owner, capture):
    with capture(execute=True):
        if how == "approve":
            approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
        else:
            reject_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)


# --- schema -------------------------------------------------------------------


def validate(*steps, trigger=MANUAL, gated=()):
    return schema.validate_definition(
        definition(trigger, *steps), read_tools=[], gated_tools=list(gated)
    )


def codes_of(*steps, trigger=MANUAL, gated=()):
    with pytest.raises(schema.DefinitionError) as exc:
        validate(*steps, trigger=trigger, gated=gated)
    return {code for _, code in exc.value.problems}


def test_a_callee_trigger_and_a_caller_step_validate():
    target = str(uuid.uuid4())
    validate(
        {"id": "t", "kind": "transform", "set": {"x": "{{ input.who }}"}},
        trigger=callee_trigger(["who", "topic"], "t"),
    )
    validate(NOTE, trigger=callee_trigger())
    caller = validate(
        {"id": "t", "kind": "transform", "set": {"x": "1"}},
        call(target, who="{{ steps.t.x }}", topic="sabit"),
        {"id": "n", "kind": "notify", "text": "{{ steps.call.output }}"},
    )
    assert schema.subflow_callees(caller) == [target]
    assert "subflow" in schema.TRIGGER_KINDS and "subflow" in schema.STEP_KINDS


@pytest.mark.parametrize(
    ("steps", "code"),
    [
        (
            [{"id": "loop", "kind": "foreach", "items": "{{ input.xs }}", "steps": ["CALL"]}],
            "subflow_in_loop",
        ),
        ([{"id": "call", "kind": "subflow", "flow": "{{ input.flow }}"}], "templates_not_allowed"),
        ([{"id": "call", "kind": "subflow", "flow": "not-a-uuid"}], "subflow_invalid"),
        ([{"id": "call", "kind": "subflow", "flow": 42}], "subflow_invalid"),
        (["CALL_RETRY"], "retry_not_allowed"),
        (["CALL_TOOL"], "unknown_keys"),
        ([{"id": "call", "kind": "subflow", "flow": "UUID", "input": []}], "not_an_object"),
        (
            [{"id": "call", "kind": "subflow", "flow": "UUID", "input": {"Bad": 1}}],
            "bad_field_name",
        ),
    ],
)
def test_bad_caller_steps(steps, code):
    target = str(uuid.uuid4())
    good = call(target)
    expanded = []
    for step in steps:
        if step == "CALL_RETRY":
            step = {**good, "retry": {"attempts": 2, "backoff_seconds": 1}}
        elif step == "CALL_TOOL":
            step = {**good, "tool": "x"}
        elif isinstance(step, dict) and step.get("kind") == "foreach":
            step = {**step, "steps": [good]}
        elif isinstance(step, dict) and step.get("flow") == "UUID":
            step = {**step, "flow": target}
        expanded.append(step)
    assert code in codes_of(*expanded)


def test_too_many_subflow_steps(settings):
    settings.FLOWS_SUBFLOW_STEPS_MAX = 2
    target = str(uuid.uuid4())
    validate(call(target, "a"), call(target, "b"))
    assert "too_many_subflows" in codes_of(call(target, "a"), call(target, "b"), call(target, "c"))


@pytest.mark.parametrize(
    ("output", "code_expected"),
    [
        ("missing", True),
        ("inner", True),  # nested in a loop: not a top-level step
        ("card", True),  # an approval step
        ("t", False),
        ("", False),
    ],
)
def test_the_callee_output_must_be_a_top_level_non_approval_step(gated_tool, output, code_expected):
    gated_tool("fake_send")
    steps = [
        {"id": "t", "kind": "transform", "set": {"x": "1"}},
        {
            "id": "loop",
            "kind": "foreach",
            "items": "{{ input.xs }}",
            "steps": [{"id": "inner", "kind": "notify", "text": "x"}],
        },
        CARD,
    ]
    trigger = callee_trigger(["xs"], output)
    if code_expected:
        assert "subflow_output_invalid" in codes_of(*steps, trigger=trigger, gated=["fake_send"])
    else:
        validate(*steps, trigger=trigger, gated=["fake_send"])


@pytest.mark.parametrize(
    "trigger",
    [
        {"kind": "subflow", "inputs": ["a"], "output": "", "extra": 1},
        {"kind": "subflow", "inputs": ["a", "a"]},
        {"kind": "subflow", "inputs": ["input"]},
        {"kind": "subflow", "inputs": ["Bad"]},
        {"kind": "subflow", "inputs": [f"i{n}" for n in range(11)]},
        {"kind": "subflow", "inputs": "a"},
        {"kind": "subflow", "output": 3},
    ],
)
def test_bad_callee_triggers(trigger):
    assert codes_of(NOTE, trigger=trigger) & {
        "unknown_keys",
        "bad_inputs",
        "subflow_output_invalid",
    }


def test_structural_sets():
    assert "subflow" not in schema.RETRY_STEP_KINDS
    assert "subflow" not in engine.RETRY_STEP_KINDS
    assert "subflow" not in triggers.ERROR_SOURCE_TRIGGERS


# --- workspace and call graph ----------------------------------------------------


@pytest.fixture
def leaf(owner, workspace):
    """An approved callee with one declared input."""
    return approved(
        owner,
        workspace,
        callee_trigger(["who"], "t"),
        {"id": "t", "kind": "transform", "set": {"hi": "Merhaba {{ input.who }}"}},
        name="Selam",
    )


def test_a_callee_outside_the_workspace_is_invalid(owner, workspace, firm, member):
    firm_callee = approved(owner, firm, callee_trigger(), name="Firm")
    foreign_ws = Workspace.objects.get(owner=member)
    foreign = Flow.objects.create(workspace=foreign_ws, name="X", created_by=member)
    trashed = approved(owner, workspace, callee_trigger(), name="T")
    services.trash_flow(trashed, actor=owner, channel=CHANNEL_WEB)
    for target in (firm_callee.pk, foreign.pk, trashed.pk, uuid.uuid4()):
        with pytest.raises(services.FlowsError) as exc:
            create(owner, workspace, MANUAL, call(str(target)))
        assert problem_codes(exc.value) == {"subflow_invalid"}, target


def test_a_self_call_is_a_cycle_at_save(owner, workspace):
    flow = create(owner, workspace, callee_trigger(), name="Kendi")
    with pytest.raises(services.FlowsError) as exc:
        new_version(owner, flow, callee_trigger(), call(flow))
    assert problem_codes(exc.value) == {"subflow_cycle"}


def test_a_two_flow_cycle_is_refused_at_save(owner, workspace, leaf):
    caller = approved(owner, workspace, callee_trigger(["who"]), call(leaf, who="x"), name="A")
    with pytest.raises(services.FlowsError) as exc:
        new_version(owner, leaf, callee_trigger(["who"]), call(caller, who="y"))
    assert problem_codes(exc.value) == {"subflow_cycle"}


@pytest.mark.parametrize("first", ["a", "b"])
def test_a_two_flow_cycle_is_refused_at_approval_of_either_end(owner, workspace, first):
    a = approved(owner, workspace, callee_trigger(), name="A")
    b = approved(owner, workspace, callee_trigger(), name="B")
    # Each half saves: the other's approved version does not call back yet.
    a2 = new_version(owner, a, callee_trigger(), call(b))
    b2 = new_version(owner, b, callee_trigger(), call(a))
    order = [(a, a2), (b, b2)] if first == "a" else [(b, b2), (a, a2)]
    approve(owner, *order[0])
    preview = services.preview_version(order[1][1], actor=owner)
    assert {p["code"] for p in preview["problems"]} == {"subflow_cycle"}
    with pytest.raises(services.FlowsError) as exc:
        services.approve_version(
            order[1][1],
            actor=owner,
            channel=CHANNEL_WEB,
            sha256=order[1][1].sha256,
            allowlist_hash=preview["allowlist_hash"],
        )
    assert problem_codes(exc.value) == {"subflow_cycle"}


def test_a_four_link_chain_is_too_deep(owner, workspace):
    e = approved(owner, workspace, callee_trigger(), name="E")
    d = approved(owner, workspace, callee_trigger(), call(e), name="D")
    c = approved(owner, workspace, callee_trigger(), call(d), name="C")
    b = approved(owner, workspace, callee_trigger(), call(c), name="B")
    # Three links (A -> C -> D -> E) fit the cap ...
    create(owner, workspace, MANUAL, call(c), name="A3")
    # ... four (A -> B -> C -> D -> E) do not.
    with pytest.raises(services.FlowsError) as exc:
        create(owner, workspace, MANUAL, call(b), name="A4")
    assert problem_codes(exc.value) == {"subflow_too_deep"}
    # A callee that would lengthen an approved chain through it is refused
    # too (B -> C -> D -> E -> X).
    extra = approved(owner, workspace, callee_trigger(), name="X")
    with pytest.raises(services.FlowsError) as exc:
        new_version(owner, e, callee_trigger(), call(extra))
    assert problem_codes(exc.value) == {"subflow_too_deep"}


def test_not_callable_and_input_mismatch_block_approval_but_not_the_save(owner, workspace, leaf):
    draft_callee = create(owner, workspace, callee_trigger(["who"]), name="Taslak")
    caller = create(
        owner, workspace, MANUAL, call(draft_callee, "c1"), call(leaf, "c2", who="a", extra="b")
    )
    version = caller.versions.get()
    preview = services.preview_version(version, actor=owner)
    assert {(p["path"], p["code"]) for p in preview["problems"]} == {
        ("steps[0].flow", "subflow_not_callable"),
        ("steps[1].input", "subflow_input_mismatch"),
    }
    assert not preview["approvable"]
    with pytest.raises(services.FlowsError) as exc:
        services.approve_version(
            version,
            actor=owner,
            channel=CHANNEL_WEB,
            sha256=version.sha256,
            allowlist_hash=preview["allowlist_hash"],
        )
    assert problem_codes(exc.value) == {"subflow_not_callable", "subflow_input_mismatch"}
    # A disabled callee is not callable either.
    services.update_flow(leaf, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    other = create(owner, workspace, MANUAL, call(leaf, who="a"))
    preview = services.preview_version(other.versions.get(), actor=owner)
    assert {p["code"] for p in preview["problems"]} == {"subflow_not_callable"}


def test_the_review_shows_the_folded_callee_trees(owner, workspace, fake_reads, leaf):
    fake_reads("fake_r")
    middle = approved(
        owner,
        workspace,
        callee_trigger(["who"]),
        {"id": "r", "kind": "read", "tool": "fake_r", "args": {"q": "x"}},
        call(leaf, who="{{ input.who }}"),
        name="Orta",
    )
    caller = create(owner, workspace, MANUAL, call(middle, who="Ada"))
    preview = services.preview_version(caller.versions.get(), actor=owner)
    [tree] = preview["subflows"]
    assert (tree["flow_id"], tree["name"], tree["version"]) == (str(middle.pk), "Orta", 1)
    assert {e["effect"] for e in tree["allowlist"]} == {"read_tool", "subflow"}
    [nested] = tree["nested"]
    assert (nested["flow_id"], nested["name"], nested["nested"]) == (str(leaf.pk), "Selam", [])


# --- pinning and drift -------------------------------------------------------------


def pin_of(flow):
    version = flow.versions.get(status=FlowVersion.Status.APPROVED)
    return f"{version.sha256}:{approval.allowlist_hash(version.effect_allowlist)}"


def test_approving_a_caller_pins_the_callee(owner, workspace, leaf):
    caller = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"))
    stored = caller.versions.get(status="approved").effect_allowlist
    assert stored[-1] == {"effect": "subflow", "subject": str(leaf.pk), "fingerprint": pin_of(leaf)}
    pairs = approval.allowlist_effects(stored)
    assert ("subflow", str(leaf.pk)) in pairs
    # The callee's own effects are not in the caller's context.
    assert not any(effect == "flow_notify" for effect, _ in pairs)


def test_a_changed_callee_drifts_its_caller_and_an_identical_one_does_not(owner, workspace, leaf):
    caller = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"), NOTE)
    # The same definition re-approved: the pin is content-addressed.
    same = new_version(
        owner,
        leaf,
        callee_trigger(["who"], "t"),
        {"id": "t", "kind": "transform", "set": {"hi": "Merhaba {{ input.who }}"}},
    )
    approve(owner, leaf, same)
    assert start(caller).status == "succeeded"
    changed = new_version(
        owner,
        leaf,
        callee_trigger(["who"], "t"),
        {"id": "t", "kind": "transform", "set": {"hi": "Selam {{ input.who }}"}},
    )
    approve(owner, leaf, changed)
    run = start(caller)
    assert (run.status, run.error_code) == ("failed", "allowlist_drift")
    assert not FlowRun.objects.filter(parent_run=run).exists()


@pytest.fixture
def tree(owner, workspace, fake_reads):
    """root (schedule) -> child -> grandchild (reads `fake_g`)."""
    fake = fake_reads("fake_g")
    fake.result = registry.ReadResult(text="g", structured={"items": [1, 2]})
    grandchild = approved(
        owner,
        workspace,
        callee_trigger([], "g"),
        {"id": "g", "kind": "read", "tool": "fake_g", "args": {"q": "x"}},
        name="Torun",
    )
    child = approved(owner, workspace, callee_trigger([], "c"), call(grandchild, "c"), name="Çocuk")
    root = approved(
        owner,
        workspace,
        SCHEDULE,
        call(child, "c"),
        {"id": "n", "kind": "notify", "text": "{{ steps.c.output.output.data.items | length }}"},
        name="Kök",
    )
    return root, child, grandchild, fake


def test_a_three_level_tree_runs_end_to_end(tree):
    root, child, grandchild, _ = tree
    run = start(root)
    assert (run.status, run.error_code, run.messages) == ("succeeded", "", ["2"])
    child_run = child_of(run)
    grand_run = child_of(child_run)
    assert (child_run.trigger_depth, grand_run.trigger_depth) == (1, 2)
    assert grand_run.subflow["result"]["data"] == {"items": [1, 2]}


def test_a_read_tool_change_under_a_grandchild_drifts_the_root(tree):
    root, child, _, fake = tree
    registry.unregister_read_tool("fake_g")
    registry.register_read_tool(dataclasses.replace(fake.spec, scope_fields=frozenset({"q"})))
    run = start(root)
    assert (run.status, run.error_code) == ("failed", "allowlist_drift")
    stored = root.versions.get(status="approved").effect_allowlist
    chain = approval.drift_chain(stored, workspace_id=root.workspace_id)
    assert chain == [str(child.pk), str(tree[2].pk)]


def test_a_disabled_grandchild_drifts_nothing_and_fails_its_callers_step(owner, tree):
    root, child, grandchild, _ = tree
    services.update_flow(grandchild, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    stored = root.versions.get(status="approved").effect_allowlist
    assert approval.drifted(stored, workspace_id=root.workspace_id) is False
    run = start(root)
    child_run = child_of(run)
    assert (child_run.status, child_run.error_code) == ("failed", "subflow_unavailable")
    assert step_row(child_run, "c").error_code == "subflow_unavailable"
    assert not FlowRun.objects.filter(parent_run=child_run).exists()
    assert (run.status, run.error_code) == ("failed", "subflow_failed")
    assert step_row(run, "c").output["subflow_error_code"] == "subflow_unavailable"


def test_disabling_the_callee_fails_the_step_without_drift(owner, workspace, leaf):
    caller = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"))
    services.update_flow(leaf, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    run = start(caller)
    assert (run.status, run.error_code) == ("failed", "subflow_unavailable")
    assert not FlowRun.objects.filter(parent_run=run).exists()


def test_the_depth_cap_fails_closed_past_three_callee_levels(owner, workspace):
    """A pin found at depth 3 that still names further callees is drift
    (a tree the static checks would refuse, forged here directly)."""
    e = approved(owner, workspace, callee_trigger(), name="E")
    d = approved(owner, workspace, callee_trigger(), call(e), name="D")
    c = approved(owner, workspace, callee_trigger(), call(d), name="C")
    b = approved(owner, workspace, callee_trigger(), call(c), name="B")
    stored = [
        {"effect": "subflow", "subject": str(b.pk), "fingerprint": pin_of(b)},
    ]
    assert approval.drifted(stored, workspace_id=workspace.pk) is True
    assert approval.drifted(stored[:0], workspace_id=workspace.pk) is False
    one_less = [{"effect": "subflow", "subject": str(c.pk), "fingerprint": pin_of(c)}]
    assert approval.drifted(one_less, workspace_id=workspace.pk) is False


def test_a_pin_never_resolves_in_another_workspace(owner, workspace, firm, leaf):
    stored = [{"effect": "subflow", "subject": str(leaf.pk), "fingerprint": pin_of(leaf)}]
    assert approval.drifted(stored, workspace_id=workspace.pk) is False
    assert approval.drifted(stored, workspace_id=firm.pk) is True
    assert approval.callee_pin(str(leaf.pk), workspace_id=firm.pk) == ""


def test_a_callee_changed_between_review_and_approve_is_a_conflict(owner, workspace, leaf):
    caller = create(owner, workspace, SCHEDULE, call(leaf, who="Ada"))
    version = caller.versions.get()
    reviewed = services.preview_version(version, actor=owner)
    changed = new_version(
        owner,
        leaf,
        callee_trigger(["who"], "t"),
        {"id": "t", "kind": "transform", "set": {"hi": "Başka {{ input.who }}"}},
    )
    approve(owner, leaf, changed)
    assert (
        services.preview_version(version, actor=owner)["allowlist_hash"]
        != (reviewed["allowlist_hash"])
    )
    with pytest.raises(services.FlowsError) as exc:
        services.approve_version(
            version,
            actor=owner,
            channel=CHANNEL_WEB,
            sha256=version.sha256,
            allowlist_hash=reviewed["allowlist_hash"],
        )
    assert exc.value.code == "conflict"


# --- context ----------------------------------------------------------------------


def _parent_run(owner, flow):
    version = flow.versions.get(status="approved")
    return FlowRun.objects.create(
        workspace=flow.workspace,
        flow=flow,
        version=version,
        trigger_kind="schedule",
        requested_by=owner,
        status=FlowRun.Status.RUNNING,
        started_at=timezone.now(),
    )


def _budget():
    return {"executed": 1, "stored_bytes": 0, "retry_slept": 0.0, "deadline_at": ""}


def test_only_the_pinned_callee_may_start_inside_the_parents_context(owner, workspace, leaf):
    other = approved(owner, workspace, callee_trigger(), name="Başka")
    caller = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"))
    parent = _parent_run(owner, caller)
    stored = caller.versions.get(status="approved").effect_allowlist
    recorder = DenialRecorder(workspace=workspace, source="flows.run")
    state = {"steps": {}, "next": 1, "executed": 1, "position": 1, "messages": []}
    with unattended_run(
        f"flowrun:{parent.pk}",
        allowed_purposes=approval.allowed_purposes(stored),
        on_denied=recorder,
        allowed_effects=approval.allowlist_effects(stored),
    ):
        with pytest.raises(UnattendedDenied):
            subflows.start_child(parent, call(other), {}, budget=_budget(), parent_state=state)
        child = subflows.start_child(
            parent, call(leaf, who="Ada"), {"who": "Ada"}, budget=_budget(), parent_state=state
        )
    recorder.flush()
    assert child.flow_id == leaf.pk and child.parent_run_id == parent.pk
    denial = AuditLog.objects.get(action="proactive.unattended_denied")
    assert denial.metadata["effect"] == "subflow" and denial.metadata["source"] == "flows.run"
    assert FlowRun.objects.filter(parent_run=parent).count() == 1


def test_the_parents_context_never_allows_the_callees_reads(owner, workspace, fake_reads):
    fake = fake_reads("fake_k")
    callee = approved(
        owner,
        workspace,
        callee_trigger(),
        {"id": "r", "kind": "read", "tool": "fake_k", "args": {"q": "x"}},
    )
    caller = approved(owner, workspace, SCHEDULE, call(callee))
    stored = caller.versions.get(status="approved").effect_allowlist
    with unattended_run(
        "flowrun:test",
        allowed_purposes=approval.allowed_purposes(stored),
        on_denied=lambda denial: None,
        allowed_effects=approval.allowlist_effects(stored),
    ):
        with pytest.raises(UnattendedDenied):
            registry.run_read_tool(
                fake.spec, workspace=workspace, actor=owner, args={"q": "x"}, channel=CHANNEL_FLOW
            )
    assert fake.calls == []


# --- execution ----------------------------------------------------------------------


def test_the_parent_resumes_with_the_childs_output(owner, workspace, fake_reads):
    fake = fake_reads("fake_k")
    seen = []
    fake.on_call = lambda: seen.append(request_id_var.get())
    fake.result = registry.ReadResult(text="veri", structured={"n": 7})
    callee = approved(
        owner,
        workspace,
        callee_trigger(["who", "missing"], "r"),
        {"id": "r", "kind": "read", "tool": "fake_k", "args": {"q": "x"}},
        name="Okur",
    )
    caller = approved(
        owner,
        workspace,
        SCHEDULE,
        call(callee, who="Ada"),
        {"id": "n", "kind": "notify", "text": "{{ steps.call.output.data.n }}"},
    )
    run = start(caller)
    child = child_of(run)
    assert (run.status, run.messages) == ("succeeded", ["7"])
    assert step_row(run).output == {
        "run_id": str(child.pk),
        "status": "succeeded",
        "output": {"text": "veri", "data": {"n": 7}, "truncated": False},
        "output_truncated": False,
    }
    # The child's own context: its reads carry its own request id.
    assert seen == [f"flowrun:{child.pk}"]
    assert fake.calls[0]["channel"] == CHANNEL_FLOW
    # The input contract: declared names only; an omitted one is null.
    assert child.input == {"who": "Ada", "missing": None}
    assert (child.trigger_kind, child.trigger_depth, child.status) == ("subflow", 1, "succeeded")
    assert child.subflow["parent_step"] == "call"
    assert set(child.subflow) >= {"budget_in", "budget_out", "result", "result_truncated"}
    started = AuditLog.objects.get(action="flow.subflow_started")
    assert started.metadata == {
        "parent_run": str(run.pk),
        "child_run": str(child.pk),
        "flow": str(callee.pk),
        "depth": 1,
    }
    requested = AuditLog.objects.get(action="flow.run_requested", metadata__trigger="subflow")
    assert requested.metadata["parent_run"] == str(run.pk)
    finished = AuditLog.objects.get(action="flow.run_finished", resource_id=str(child.pk))
    assert finished.metadata["parent_run"] == str(run.pk)


def test_ids_cross_a_subflow_call_whole_in_both_directions(owner, workspace):
    """A uuid4 the shared scrubber reads as a phone number is still an id."""
    value = "0e6c2a4e-7c1d-4b5a-9f3e-5321234567ab"
    callee = approved(
        owner,
        workspace,
        callee_trigger(["id"], "t"),
        {"id": "t", "kind": "transform", "set": {"id": "{{ input.id }}"}},
    )
    root = approved(owner, workspace, SCHEDULE, call(callee, id=value), name="Kök")
    run = start(root)
    assert run.status == "succeeded", run.error_code
    child = child_of(run)
    assert child.input == {"id": value}
    assert child.subflow["result"] == {"id": value}
    assert step_row(run).output["output"] == {"id": value}


def test_an_oversize_result_returns_null_and_truncated(owner, workspace, settings):
    settings.FLOWS_SUBFLOW_OUTPUT_MAX_BYTES = 64
    callee = approved(
        owner,
        workspace,
        callee_trigger([], "t"),
        {"id": "t", "kind": "transform", "set": {"x": "y" * 200}},
    )
    caller = approved(owner, workspace, SCHEDULE, call(callee), NOTE)
    run = start(caller)
    assert run.status == "succeeded"
    output = step_row(run).output
    assert (output["output"], output["output_truncated"]) == (None, True)
    assert child_of(run).subflow["result_truncated"] is True


def test_an_oversize_input_fails_limit_exceeded(owner, workspace, leaf, settings):
    settings.FLOWS_SUBFLOW_INPUT_MAX_BYTES = 32
    caller = approved(owner, workspace, SCHEDULE, call(leaf, who="z" * 100))
    run = start(caller)
    assert (run.status, run.error_code) == ("failed", "limit_exceeded")
    assert not FlowRun.objects.filter(parent_run=run).exists()


def test_a_read_output_returns_as_derived_data(owner, workspace, fake_reads, gated_tool):
    """An `output` pointing at a read step is data like any step output: the
    caller's approval step cannot put it in a destination field."""
    gated_tool("fake_send", destination_fields=frozenset({"to"}))
    fake_reads("fake_k")
    callee = approved(
        owner,
        workspace,
        callee_trigger([], "r"),
        {"id": "r", "kind": "read", "tool": "fake_k", "args": {"q": "x"}},
    )
    caller = create(
        owner,
        workspace,
        SCHEDULE,
        call(callee),
        {
            "id": "card",
            "kind": "approval",
            "tool": "fake_send",
            "args": {"to": "{{ steps.call.output.text }}"},
        },
    )
    preview = services.preview_version(caller.versions.get(), actor=owner)
    assert {(p["path"], p["code"]) for p in preview["problems"]} == {
        ("steps[1].args.to", "unpinned_destination")
    }


def test_a_manual_draft_calls_an_approved_callee_unattended(owner, workspace, leaf):
    caller = create(
        owner,
        workspace,
        MANUAL,
        call(leaf, who="Ada"),
        {"id": "n", "kind": "notify", "text": "{{ steps.call.output.hi }}"},
    )
    run = services.request_run(caller, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    assert (run.status, run.messages) == ("succeeded", ["Merhaba Ada"])
    assert child_of(run).version == leaf.versions.get(status="approved")


# --- no approval inheritance ---------------------------------------------------------


@pytest.fixture
def card_tree(owner, workspace, gated_tool):
    """A schedule root with its own card, then a callee with its own card;
    the root has an approved error flow."""
    executed = gated_tool("fake_send")
    handler = approved(owner, workspace, ERROR, name="Hata")
    callee = approved(owner, workspace, callee_trigger([], ""), CARD, NOTE, name="Kartlı")
    root = approved(
        owner,
        workspace,
        SCHEDULE,
        {**CARD, "id": "own"},
        call(callee),
        {"id": "done", "kind": "notify", "text": "tamam"},
        name="Kök",
    )
    services.update_flow(
        root, actor=owner, channel=CHANNEL_WEB, fields={"error_flow": str(handler.pk)}
    )
    return root, callee, executed


@pytest.mark.parametrize("how", ["approve", "reject"])
def test_a_callee_makes_its_own_card(owner, card_tree, how, django_capture_on_commit_callbacks):
    root, callee, executed = card_tree
    run = start(root)
    assert run.status == "waiting"
    own = ApprovalRequest.objects.get(pk=run.waiting_request_id)
    decide(own, "approve", owner, django_capture_on_commit_callbacks)
    run.refresh_from_db()
    # Approving the root's own card decided nothing in the callee.
    assert run.status == "waiting" and run.waiting_request_id is None
    assert run.state["subflow_step"] == "call"
    child = child_of(run)
    assert child.status == "waiting"
    child_card = ApprovalRequest.objects.get(pk=child.waiting_request_id)
    assert child_card.pk != own.pk
    assert (child_card.origin, child_card.status) == ("flow", "pending")
    assert step_row(child, "card").request_id == child_card.pk
    assert len(executed) == 1
    decide(child_card, how, owner, django_capture_on_commit_callbacks)
    run.refresh_from_db()
    child.refresh_from_db()
    if how == "approve":
        assert (child.status, run.status, run.messages) == ("succeeded", "succeeded", ["tamam"])
        assert len(executed) == 2
    else:
        assert (child.status, child.error_code) == ("cancelled", "card_rejected")
        assert (run.status, run.error_code) == ("cancelled", "subflow_cancelled")
        assert step_row(run).error_code == "subflow_cancelled"
        assert not FlowTriggerQueue.objects.exists()


def test_start_child_and_resume_parent_never_approve_or_make_cards():
    source = inspect.getsource(subflows)
    called = {
        getattr(node.func, "attr", getattr(node.func, "id", ""))
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
    }
    assert not called & {"approve_version", "approve_request", "create_request", "reject_request"}


# --- budgets -----------------------------------------------------------------------


def test_the_executed_step_budget_is_shared_by_the_tree(owner, workspace, settings):
    settings.FLOWS_MAX_EXECUTED_STEPS = 5
    callee = approved(
        owner,
        workspace,
        callee_trigger(),
        *({"id": f"s{n}", "kind": "transform", "set": {"x": "1"}} for n in range(3)),
    )
    caller = approved(
        owner,
        workspace,
        SCHEDULE,
        {"id": "a", "kind": "transform", "set": {"x": "1"}},
        {"id": "b", "kind": "transform", "set": {"x": "1"}},
        call(callee),
    )
    run = start(caller)
    child = child_of(run)
    assert child.subflow["budget_in"]["executed"] == 3
    assert (child.status, child.error_code) == ("failed", "limit_exceeded")
    # Cumulative over the tree, not the child's own rows.
    assert child.step_count == 5 and child.steps.count() == 2
    assert (run.status, run.error_code) == ("failed", "subflow_failed")
    assert step_row(run).output["subflow_error_code"] == "limit_exceeded"


@pytest.fixture
def clock(monkeypatch):
    state = {"now": 1000.0, "slept": []}

    def sleep(seconds):
        state["slept"].append(seconds)
        state["now"] += seconds

    monkeypatch.setattr(engine, "_monotonic", lambda: state["now"])
    monkeypatch.setattr(engine, "_sleep", sleep)
    monkeypatch.setattr(engine, "_jitter", lambda low, high: 0.0)
    return state


def test_the_childs_first_segment_gets_the_parents_remaining_time(
    owner, workspace, fake_reads, clock, settings
):
    settings.FLOWS_RUN_TIMEOUT_S = 300
    slow = fake_reads("fake_slow")
    slow.on_call = lambda: clock.__setitem__("now", clock["now"] + 290)
    later = fake_reads("fake_later")
    later.on_call = lambda: clock.__setitem__("now", clock["now"] + 20)
    callee = approved(
        owner,
        workspace,
        callee_trigger(),
        {"id": "r", "kind": "read", "tool": "fake_later", "args": {"q": "x"}},
        NOTE,
    )
    caller = approved(
        owner,
        workspace,
        SCHEDULE,
        {"id": "r", "kind": "read", "tool": "fake_slow", "args": {"q": "x"}},
        call(callee),
    )
    run = start(caller)
    child = child_of(run)
    # 10 s were left in the parent's segment; the child's read took 20.
    assert (child.status, child.error_code) == ("failed", "timeout")
    assert step_row(run).output["subflow_error_code"] == "timeout"


def test_the_retry_sleep_budget_is_shared(owner, workspace, fake_reads, clock, settings):
    settings.FLOWS_RETRY_MAX_TOTAL_S = 40
    flaky = fake_reads("fake_flaky")
    calls = {"n": 0}

    def fail_once():
        calls["n"] += 1
        if calls["n"] == 1:
            raise registry.ReadToolError("timeout")

    flaky.on_call = fail_once
    down = fake_reads("fake_down")
    down.error = registry.ReadToolError("timeout")
    retry = {"attempts": 2, "backoff_seconds": 30}
    callee = approved(
        owner,
        workspace,
        callee_trigger(),
        {"id": "r", "kind": "read", "tool": "fake_down", "args": {"q": "x"}, "retry": retry},
    )
    caller = approved(
        owner,
        workspace,
        SCHEDULE,
        {"id": "r", "kind": "read", "tool": "fake_flaky", "args": {"q": "x"}, "retry": retry},
        call(callee),
    )
    run = start(caller)
    child = child_of(run)
    assert child.subflow["budget_in"]["retry_slept"] == 30
    # 30 + 30 > 40: the child's read is not retried.
    assert len(down.calls) == 1 and clock["slept"] == [5.0] * 6
    assert (child.status, child.error_code) == ("failed", "read_unavailable")


# --- depth ---------------------------------------------------------------------------


def test_depth_is_shared_with_event_links(owner, workspace, leaf, fake_reads):
    probe = fake_reads("fake_probe")
    seen = []
    probe.on_call = lambda: seen.append(
        (triggers.current_run_depth.get(), events.capture_context())
    )
    callee = approved(
        owner,
        workspace,
        callee_trigger(),
        {"id": "r", "kind": "read", "tool": "fake_probe", "args": {"q": "x"}},
    )
    caller = approved(
        owner,
        workspace,
        {"kind": "event", "event": "nodes.came_online", "subject": "", "condition": ""},
        call(callee),
    )
    run = start(caller, trigger_kind="event", trigger_depth=1)
    assert run.status == "succeeded"
    # An event emitted inside the depth-2 child carries depth 2 (-> 3).
    assert [(depth, context.get("flows_depth")) for depth, context in seen] == [(2, "2")]
    run = start(caller, trigger_kind="event", trigger_depth=2)
    assert run.status == "succeeded" and child_of(run).trigger_depth == 3
    run = start(caller, trigger_kind="event", trigger_depth=3)
    assert (run.status, run.error_code) == ("failed", "subflow_too_deep")


# --- errors -----------------------------------------------------------------------------


def test_a_failing_grandchild_fires_the_roots_error_flow_once(owner, workspace, tree):
    root, child, grandchild, fake = tree
    fake.error = RuntimeError("DETAIL")
    handler = approved(owner, workspace, ERROR, name="Hata")
    services.update_flow(
        root, actor=owner, channel=CHANNEL_WEB, fields={"error_flow": str(handler.pk)}
    )
    for flow in (child, grandchild):
        services.update_flow(
            flow, actor=owner, channel=CHANNEL_WEB, fields={"error_flow": str(handler.pk)}
        )
    watcher = approved(
        owner,
        workspace,
        {"kind": "event", "event": RUN_FINISHED, "subject": str(child.pk), "condition": ""},
        name="İzleyici",
    )
    run = start(root)
    child_run = child_of(run)
    grand_run = child_of(child_run)
    assert (grand_run.status, grand_run.error_code) == ("failed", "read_failed")
    assert (child_run.status, child_run.error_code) == ("failed", "subflow_failed")
    assert (run.status, run.error_code) == ("failed", "subflow_failed")
    assert step_row(child_run, "c").output["subflow_error_code"] == "read_failed"
    root_step = step_row(run, "c").output
    assert (root_step["error_code"], root_step["subflow_error_code"]) == (
        "subflow_failed",
        "read_failed",
    )
    row = FlowTriggerQueue.objects.get()
    assert (row.kind, row.flow_id) == ("error", handler.pk)
    assert row.input["failed"]["run_id"] == str(run.pk)
    assert row.input["failed"]["subflow_error_code"] == "read_failed"
    assert row.input["failed"]["step_id"] == "c"
    assert not FlowTriggerQueue.objects.filter(flow=watcher).exists()


# --- loop shape and self_card through callees ------------------------------------------


EXPIRED_WATCH = {
    "kind": "event",
    "event": triggers.APPROVALS_DECIDED,
    "subject": "",
    "condition": "decision=expired",
}


def test_loop_shape_follows_the_call_graph(owner, workspace, gated_tool):
    gated_tool("fake_send")
    carded = approved(owner, workspace, callee_trigger(), CARD, name="Kartlı")
    with pytest.raises(services.FlowsError) as exc:
        create(owner, workspace, EXPIRED_WATCH, call(carded), name="C")
    assert problem_codes(exc.value) == {"loop_shape"}
    # Saved while the callee made no card, refused at approval once it does.
    plain = approved(owner, workspace, callee_trigger(), NOTE, name="Düz")
    caller = create(owner, workspace, EXPIRED_WATCH, call(plain), name="C2")
    approve(owner, plain, new_version(owner, plain, callee_trigger(), CARD))
    preview = services.preview_version(caller.versions.get(), actor=owner)
    assert {p["code"] for p in preview["problems"]} == {"loop_shape"}


def test_a_callee_gaining_a_card_drifts_the_caller_and_re_approval_is_refused(
    owner, workspace, gated_tool
):
    gated_tool("fake_send")
    plain = approved(owner, workspace, callee_trigger(), NOTE, name="Düz")
    caller = approved(owner, workspace, EXPIRED_WATCH, call(plain), name="C")
    approve(owner, plain, new_version(owner, plain, callee_trigger(), CARD))
    stored = caller.versions.get(status="approved").effect_allowlist
    assert approval.drifted(stored, workspace_id=workspace.pk) is True
    run = start(caller, trigger_kind="event")
    assert (run.status, run.error_code) == ("failed", "allowlist_drift")
    # Re-approval needs a new version, and the shape refuses it.
    with pytest.raises(services.FlowsError) as exc:
        new_version(owner, caller, EXPIRED_WATCH, call(plain))
    assert problem_codes(exc.value) == {"loop_shape"}


def test_a_grandchilds_expired_card_is_dropped_self_card(owner, workspace):
    watcher = approved(owner, workspace, EXPIRED_WATCH, NOTE, name="İzleyen")
    other = create(owner, workspace, MANUAL, name="Diğer")

    def run_of(flow, parent=None):
        return FlowRun.objects.create(
            workspace=workspace,
            flow=flow,
            version=flow.versions.order_by("-number").first(),
            trigger_kind="subflow" if parent else "event",
            requested_by=owner,
            parent_run=parent,
        )

    root = run_of(watcher)
    child = run_of(other, root)
    grand = run_of(other, child)
    request_id = uuid.uuid4()
    FlowStepRun.objects.create(
        run=grand,
        step_id="card",
        path="card",
        kind="approval",
        position=0,
        status="succeeded",
        request_id=request_id,
    )
    FlowTriggerQueue.objects.create(
        workspace=workspace,
        flow=watcher,
        source_key="event:x",
        input=triggers._event_input(
            triggers.APPROVALS_DECIDED, str(request_id), {"decision": "expired"}, timezone.now(), 0
        ),
    )
    assert triggers.drain() == 0
    assert FlowTriggerQueue.objects.get().drop_code == "self_card"


# --- the run-time graph backstop --------------------------------------------------------


def test_start_child_refuses_an_ancestor_and_the_depth(owner, workspace, leaf):
    caller = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"))
    parent = _parent_run(owner, caller)
    state = {"steps": {}, "next": 1, "executed": 1, "position": 1, "messages": []}
    with pytest.raises(subflows.SubflowRefused) as exc:
        subflows.start_child(parent, call(caller), {}, budget=_budget(), parent_state=state)
    assert exc.value.code == "subflow_cycle"
    FlowRun.objects.filter(pk=parent.pk).update(trigger_depth=3)
    parent.refresh_from_db()
    with pytest.raises(subflows.SubflowRefused) as exc:
        subflows.start_child(parent, call(leaf), {}, budget=_budget(), parent_state=state)
    assert exc.value.code == "subflow_too_deep"


def test_start_child_counts_against_the_daily_cap(owner, workspace, leaf, settings):
    caller = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"))
    settings.FLOWS_RUNS_PER_DAY = 1
    run = start(caller)
    assert (run.status, run.error_code) == ("failed", "subflow_throttled")


def test_start_child_refuses_a_callee_of_another_workspace_called_directly(owner, workspace, firm):
    firm_callee = approved(owner, firm, callee_trigger(), name="Firm")
    caller = create(owner, workspace, MANUAL, NOTE)
    parent = FlowRun.objects.create(
        workspace=workspace,
        flow=caller,
        version=caller.versions.get(),
        trigger_kind="manual",
        requested_by=owner,
        status=FlowRun.Status.RUNNING,
    )
    state = {"steps": {}, "next": 1, "executed": 1, "position": 1, "messages": []}
    with pytest.raises(subflows.SubflowRefused) as exc:
        subflows.start_child(parent, call(firm_callee), {}, budget=_budget(), parent_state=state)
    assert exc.value.code == "subflow_unavailable"
    assert not FlowRun.objects.filter(parent_run=parent).exists()


def test_a_parent_cancelled_while_its_child_is_made_writes_no_child(owner, workspace, leaf):
    caller = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"))
    parent = _parent_run(owner, caller)
    FlowRun.objects.filter(pk=parent.pk).update(status=FlowRun.Status.CANCELLED)
    state = {"steps": {}, "next": 1, "executed": 1, "position": 1, "messages": []}
    with pytest.raises(subflows.ParentGone):
        subflows.start_child(parent, call(leaf), {}, budget=_budget(), parent_state=state)
    assert not FlowRun.objects.filter(parent_run=parent).exists()
    assert not AuditLog.objects.filter(action="flow.subflow_started").exists()


def test_start_unattended_run_refuses_the_subflow_trigger(owner, workspace, leaf):
    with pytest.raises(services.FlowsError) as exc:
        services.start_unattended_run(leaf, trigger_kind="subflow")
    assert exc.value.code == "trigger_changed"
    for kind in ("schedule", "event", "webhook"):
        with pytest.raises(services.FlowsError):
            services.start_unattended_run(leaf, trigger_kind=kind)
    assert not FlowRun.objects.exists()
    leaf.refresh_from_db()
    assert (leaf.trigger_kind, leaf.next_run_at) == ("subflow", None)


def test_a_subflow_child_enqueues_no_trigger_rows(owner, workspace, leaf):
    approved(
        owner,
        workspace,
        {"kind": "event", "event": RUN_FINISHED, "subject": "", "condition": ""},
        name="Herkesi izler",
    )
    caller = create(owner, workspace, MANUAL, call(leaf, who="Ada"))
    run = services.request_run(caller, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    assert run.status == "succeeded"
    # One row: the root's run_finished, none for the child.
    rows = list(FlowTriggerQueue.objects.values_list("source_key", flat=True))
    assert rows == [f"run:{run.pk}"]


def test_the_childs_terminal_write_merges_into_subflow(owner, workspace, leaf):
    caller = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"))
    run = start(caller)
    child = child_of(run)
    assert child.subflow["parent_step"] == "call"
    assert child.subflow["budget_in"]["executed"] == 1
    assert child.subflow["budget_out"]["executed"] == 2
    assert child.subflow["result"] == {"hi": "Merhaba Ada"}
    with transaction.atomic():
        FlowRun.objects.filter(pk=child.pk).update(
            subflow=subflows.merge_subflow({"extra": 1, "result": None})
        )
    child.refresh_from_db()
    assert child.subflow["parent_step"] == "call" and child.subflow["extra"] == 1
    assert child.subflow["result"] is None and "budget_in" in child.subflow


def test_the_child_runs_from_its_callees_approved_version_with_a_fresh_owner(
    owner, workspace, leaf
):
    caller = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"))
    run = start(caller)
    child = child_of(run)
    assert child.requested_by == workspace.owner
    assert child.workspace_id == run.workspace_id
    assert timezone.now() - child.created_at < timedelta(minutes=1)
