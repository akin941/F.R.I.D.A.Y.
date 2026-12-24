"""Phase 20 D2 (ADR-024 decision 1): step retries -- reads and model calls
only, closed retryable codes, bounded backoff, one row per attempt, and
never a write, a card or an approval step."""

import ast
import inspect
import textwrap
from importlib import import_module

import pytest
from django.apps import apps as django_apps

from ai_core.adapters import fake as fake_adapter
from ai_core.adapters.base import AdapterError
from ai_core.exceptions import BudgetExceeded, GatewayError
from ai_core.models import ModelProvider, ModelUsage, PromptTemplate
from approvals.models import ApprovalRequest
from approvals.services import approve_request
from audit.models import AuditLog
from core.channels import CHANNEL_WEB
from flows import engine, schema, services
from flows.models import FlowRun, FlowStepRun
from tools import registry

pytestmark = pytest.mark.django_db


# --- fixtures -----------------------------------------------------------


@pytest.fixture
def clock(monkeypatch):
    """The engine's injectable clock: `sleep` advances a fake monotonic
    time and records each slice; jitter is 0 unless a test sets it."""
    state = {"now": 1000.0, "slept": [], "on_sleep": None, "jitter": 0.0}

    def sleep(seconds):
        state["slept"].append(seconds)
        state["now"] += seconds
        if state["on_sleep"]:
            state["on_sleep"]()

    monkeypatch.setattr(engine, "_monotonic", lambda: state["now"])
    monkeypatch.setattr(engine, "_sleep", sleep)
    monkeypatch.setattr(engine, "_jitter", lambda low, high: state["jitter"])
    return state


def fail_first(fake, times, error):
    """The fake read raises `error` on its first `times` calls, then
    returns its result."""
    seen = {"n": 0}

    def on_call():
        seen["n"] += 1
        if seen["n"] <= times:
            raise error

    fake.on_call = on_call


def definition(*steps, trigger=None):
    return {"schema": 1, "trigger": trigger or {"kind": "manual"}, "steps": list(steps)}


def run_flow(owner, workspace, *steps):
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="R",
        definition=definition(*steps),
    )
    run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    return run


def read(step_id="a", tool="fake_flaky", retry=None, **extra):
    step = {"id": step_id, "kind": "read", "tool": tool, "args": {"q": "x"}, **extra}
    if retry is not None:
        step["retry"] = retry
    return step


def rows(run, path=None):
    found = run.steps.order_by("position")
    if path is not None:
        found = found.filter(path=path)
    return [(row.attempt, row.status, row.error_code) for row in found]


# --- schema -------------------------------------------------------------


def problems_of(*steps):
    with pytest.raises(schema.DefinitionError) as info:
        schema.validate_definition(
            definition(*steps), read_tools=["fake_flaky"], gated_tools=["fake_send"]
        )
    return info.value.problems


@pytest.mark.parametrize(
    "step",
    [
        read(retry={"attempts": 2, "backoff_seconds": 1}),
        read(retry={"attempts": 3, "backoff_seconds": 30}),
        {
            "id": "s",
            "kind": "llm",
            "instruction": "Özetle.",
            "retry": {"attempts": 3, "backoff_seconds": 5},
        },
    ],
)
def test_retry_is_valid_on_read_and_llm(step):
    clean = schema.validate_definition(definition(step), read_tools=["fake_flaky"])
    assert clean["steps"][0]["retry"] == step["retry"]


RETRY = {"attempts": 2, "backoff_seconds": 1}


@pytest.mark.parametrize(
    "step",
    [
        {"id": "c", "kind": "approval", "tool": "fake_send", "args": {}, "retry": RETRY},
        {"id": "n", "kind": "notify", "text": "x", "retry": RETRY},
        {"id": "t", "kind": "transform", "set": {"a": 1}, "retry": RETRY},
        {
            "id": "f",
            "kind": "foreach",
            "items": "{{ input.xs }}",
            "steps": [{"id": "n", "kind": "notify", "text": "x"}],
            "retry": RETRY,
        },
    ],
)
def test_retry_on_any_other_kind_is_refused(step):
    path = "steps[0].retry"
    assert (path, "retry_not_allowed") in problems_of(step)
    assert ("steps[0]", "unknown_keys") not in problems_of(step)


@pytest.mark.parametrize(
    ("retry", "expected"),
    [
        ({"attempts": 1, "backoff_seconds": 1}, ("steps[0].retry.attempts", "out_of_range")),
        ({"attempts": 4, "backoff_seconds": 1}, ("steps[0].retry.attempts", "out_of_range")),
        ({"attempts": True, "backoff_seconds": 1}, ("steps[0].retry.attempts", "out_of_range")),
        ({"attempts": 2, "backoff_seconds": 0}, ("steps[0].retry.backoff_seconds", "out_of_range")),
        (
            {"attempts": 2, "backoff_seconds": 31},
            ("steps[0].retry.backoff_seconds", "out_of_range"),
        ),
        (
            {"attempts": 2, "backoff_seconds": 1.5},
            ("steps[0].retry.backoff_seconds", "out_of_range"),
        ),
        ({"backoff_seconds": 1}, ("steps[0].retry.attempts", "required")),
        ({"attempts": 2}, ("steps[0].retry.backoff_seconds", "required")),
        ({"attempts": 2, "backoff_seconds": 1, "on": "write"}, ("steps[0].retry", "unknown_keys")),
        ("twice", ("steps[0].retry", "not_an_object")),
    ],
)
def test_a_bad_retry_policy_is_refused(retry, expected):
    assert expected in problems_of(read(retry=retry))


def test_retry_is_part_of_the_approved_sha256():
    plain = schema.validate_definition(definition(read()), read_tools=["fake_flaky"])
    retried = schema.validate_definition(definition(read(retry=RETRY)), read_tools=["fake_flaky"])
    assert schema.definition_sha256(plain) != schema.definition_sha256(retried)


def test_retry_adds_no_effect_to_the_allowlist():
    from flows import approval

    plain = schema.validate_definition(definition(read()), read_tools=["fake_flaky"])
    retried = schema.validate_definition(definition(read(retry=RETRY)), read_tools=["fake_flaky"])
    assert approval.effect_allowlist(plain) == approval.effect_allowlist(retried)


# --- reads --------------------------------------------------------------


@pytest.mark.parametrize("code", sorted(engine.RETRYABLE_READ_CODES))
def test_a_transient_read_is_retried_with_one_row_per_attempt(
    owner, workspace, fake_reads, clock, code
):
    fake = fake_reads("fake_flaky")
    fail_first(fake, 2, registry.ReadToolError(code))
    run = run_flow(
        owner,
        workspace,
        read(retry={"attempts": 3, "backoff_seconds": 2}),
        {"id": "n", "kind": "notify", "text": "ok"},
    )
    assert (run.status, run.error_code) == (FlowRun.Status.SUCCEEDED, "")
    assert len(fake.calls) == 3
    assert rows(run, "a") == [
        (1, "failed", "read_unavailable"),
        (2, "failed", "read_unavailable"),
        (3, "succeeded", ""),
    ]
    # Every attempt is an executed step: 3 reads + 1 notify.
    assert run.step_count == 4
    # Attempt 2 waits 2 s, attempt 3 waits 4 s (jitter 0).
    assert clock["slept"] == [2.0, 4.0]


def test_attempts_is_the_total_number_of_tries(owner, workspace, fake_reads, clock):
    fake = fake_reads("fake_flaky")
    fake.error = registry.ReadToolError("timeout")
    run = run_flow(owner, workspace, read(retry={"attempts": 2, "backoff_seconds": 1}))
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "read_unavailable")
    assert len(fake.calls) == 2
    assert rows(run) == [(1, "failed", "read_unavailable"), (2, "failed", "read_unavailable")]


def test_without_a_policy_a_transient_read_fails_once_with_its_kept_code(
    owner, workspace, fake_reads, clock
):
    fake = fake_reads("fake_flaky")
    fake.error = registry.ReadToolError("transport_error")
    run = run_flow(owner, workspace, read())
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "read_unavailable")
    assert len(fake.calls) == 1 and clock["slept"] == []


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (registry.ReadToolError("rate_limited"), "read_refused"),
        (registry.ReadToolError("out_of_scope"), "read_refused"),
        (registry.ReadToolError("not_available"), "read_refused"),
        (registry.ReadToolError("tool_error"), "read_refused"),
        (RuntimeError("boom"), "read_failed"),
    ],
)
def test_a_non_retryable_read_fails_at_once(owner, workspace, fake_reads, clock, error, code):
    fake = fake_reads("fake_flaky")
    fake.error = error
    run = run_flow(owner, workspace, read(retry={"attempts": 3, "backoff_seconds": 1}))
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, code)
    assert len(fake.calls) == 1 and clock["slept"] == []
    assert rows(run) == [(1, "failed", code)]


def test_a_template_error_is_not_retried(owner, workspace, fake_reads, clock, monkeypatch):
    from flows import templates

    def broken(*args, **kwargs):
        raise templates.TemplateError("bad")

    fake = fake_reads("fake_flaky")
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="T",
        definition=definition(read(retry={"attempts": 3, "backoff_seconds": 1})),
    )
    monkeypatch.setattr(engine.templates, "render", broken)
    run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "template_error")
    assert fake.calls == [] and clock["slept"] == []


def test_the_backoff_is_capped_per_attempt(owner, workspace, fake_reads, clock, settings):
    settings.FLOWS_RETRY_MAX_DELAY_S = 30
    fake = fake_reads("fake_flaky")
    fail_first(fake, 2, registry.ReadToolError("timeout"))
    clock["jitter"] = 0.2
    run = run_flow(owner, workspace, read(retry={"attempts": 3, "backoff_seconds": 30}))
    assert run.status == FlowRun.Status.SUCCEEDED
    # 36 s and 72 s are both cut to 30 s; slices are at most 5 s.
    assert sum(clock["slept"]) == pytest.approx(60.0)
    assert max(clock["slept"]) <= engine.RETRY_SLEEP_SLICE_S


def test_jitter_stays_within_twenty_percent(owner, workspace, fake_reads, monkeypatch, clock):
    seen = []

    def jitter(low, high):
        seen.append((low, high))
        return high

    monkeypatch.setattr(engine, "_jitter", jitter)
    fake = fake_reads("fake_flaky")
    fail_first(fake, 1, registry.ReadToolError("timeout"))
    run = run_flow(owner, workspace, read(retry={"attempts": 2, "backoff_seconds": 10}))
    assert run.status == FlowRun.Status.SUCCEEDED
    assert seen == [(-0.2, 0.2)]
    assert sum(clock["slept"]) == pytest.approx(12.0)


def test_the_run_sleep_cap_stops_retries(owner, workspace, fake_reads, clock, settings):
    settings.FLOWS_RETRY_MAX_TOTAL_S = 40
    fake = fake_reads("fake_flaky")
    fake.error = registry.ReadToolError("timeout")
    run = run_flow(owner, workspace, read(retry={"attempts": 3, "backoff_seconds": 20}))
    # Attempt 2 waits 20 s; attempt 3 would wait 40 s more (60 > 40).
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "read_unavailable")
    assert len(fake.calls) == 2 and sum(clock["slept"]) == pytest.approx(20.0)


def test_the_sleep_cap_is_per_run_not_per_iteration(owner, workspace, fake_reads, clock, settings):
    settings.FLOWS_RETRY_MAX_TOTAL_S = 40
    fake = fake_reads("fake_flaky")
    fake.error = registry.ReadToolError("proxy_unavailable")
    run = run_flow(
        owner,
        workspace,
        {"id": "xs", "kind": "transform", "set": {"xs": [1, 2]}},
        {
            "id": "each",
            "kind": "foreach",
            "items": "{{ steps.xs.xs }}",
            "steps": [read("inner", retry={"attempts": 2, "backoff_seconds": 25})],
        },
    )
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "read_unavailable")
    assert rows(run, "each[0].inner") == [
        (1, "failed", "read_unavailable"),
        (2, "failed", "read_unavailable"),
    ]
    assert sum(clock["slept"]) == pytest.approx(25.0)


def test_a_read_inside_foreach_retries(owner, workspace, fake_reads, clock):
    fake = fake_reads("fake_flaky")
    fail_first(fake, 1, registry.ReadToolError("timeout"))
    run = run_flow(
        owner,
        workspace,
        {"id": "xs", "kind": "transform", "set": {"xs": [1, 2]}},
        {
            "id": "each",
            "kind": "foreach",
            "items": "{{ steps.xs.xs }}",
            "steps": [read("inner", retry={"attempts": 2, "backoff_seconds": 1})],
        },
    )
    assert run.status == FlowRun.Status.SUCCEEDED, run.error_code
    assert rows(run, "each[0].inner") == [(1, "failed", "read_unavailable"), (2, "succeeded", "")]
    assert rows(run, "each[1].inner") == [(1, "succeeded", "")]


def test_the_deadline_stops_retries(owner, workspace, fake_reads, clock, settings):
    settings.FLOWS_RUN_TIMEOUT_S = 10
    fake = fake_reads("fake_flaky")
    fake.error = registry.ReadToolError("timeout")
    run = run_flow(owner, workspace, read(retry={"attempts": 3, "backoff_seconds": 15}))
    # A 15 s wait would end past the 10 s deadline: not attempted.
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "read_unavailable")
    assert len(fake.calls) == 1 and clock["slept"] == []


def test_the_executed_step_budget_counts_attempts(owner, workspace, fake_reads, clock, settings):
    settings.FLOWS_MAX_EXECUTED_STEPS = 2
    fake = fake_reads("fake_flaky")
    fake.error = registry.ReadToolError("timeout")
    run = run_flow(owner, workspace, read(retry={"attempts": 3, "backoff_seconds": 1}))
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "limit_exceeded")
    assert len(fake.calls) == 2


def test_cancel_during_the_backoff_ends_the_run_cancelled(owner, workspace, fake_reads, clock):
    fake = fake_reads("fake_flaky")
    fake.error = registry.ReadToolError("timeout")

    def cancel():
        FlowRun.objects.filter(status=FlowRun.Status.RUNNING).update(
            status=FlowRun.Status.CANCELLED
        )

    clock["on_sleep"] = cancel
    run = run_flow(owner, workspace, read(retry={"attempts": 3, "backoff_seconds": 12}))
    assert run.status == FlowRun.Status.CANCELLED
    # The first 5 s slice ran; the cancel was seen before the next slice.
    assert clock["slept"] == [5.0]
    assert len(fake.calls) == 1


def test_the_audit_records_the_retry_count(owner, workspace, fake_reads, clock):
    fake = fake_reads("fake_flaky")
    fail_first(fake, 2, registry.ReadToolError("timeout"))
    run = run_flow(owner, workspace, read(retry={"attempts": 3, "backoff_seconds": 1}))
    row = AuditLog.objects.get(action="flow.run_finished", resource_id=str(run.pk))
    assert row.metadata["retries"] == 2
    assert row.metadata["recorded_steps"] == 3


# --- approval steps are never retried ----------------------------------


@pytest.fixture
def gated_send():
    executed = []
    spec = registry.ToolSpec(
        name="fake_send",
        gated=True,
        create_execution=lambda request: executed.append(request.payload) or "exec-1",
        dispatch=lambda execution_id: None,
    )
    registry.register_tool(spec)
    yield executed
    registry.unregister_tool("fake_send")


def test_transient_reads_around_an_approval_step_never_rerun_it(
    owner, workspace, fake_reads, clock, gated_send, monkeypatch, django_capture_on_commit_callbacks
):
    import approvals.services as approval_services

    created = []
    original = approval_services.create_request

    def counting(**kwargs):
        created.append(kwargs["tool_name"])
        return original(**kwargs)

    monkeypatch.setattr(approval_services, "create_request", counting)
    before = fake_reads("fake_before")
    after = fake_reads("fake_after")
    fail_first(before, 1, registry.ReadToolError("timeout"))
    fail_first(after, 2, registry.ReadToolError("transport_error"))
    retry = {"attempts": 3, "backoff_seconds": 1}
    run = run_flow(
        owner,
        workspace,
        read("b", tool="fake_before", retry=retry),
        {"id": "card", "kind": "approval", "tool": "fake_send", "args": {"body": "x"}},
        read("c", tool="fake_after", retry=retry),
    )
    assert run.status == FlowRun.Status.WAITING
    card = ApprovalRequest.objects.get(pk=run.waiting_request_id)
    with django_capture_on_commit_callbacks(execute=True):
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    assert run.status == FlowRun.Status.SUCCEEDED, run.error_code
    assert created == ["fake_send"]
    assert ApprovalRequest.objects.filter(origin="flow").count() == 1
    assert gated_send == [{"body": "x"}]
    assert FlowStepRun.objects.filter(run=run, kind="approval").count() == 1
    assert rows(run, "b") == [(1, "failed", "read_unavailable"), (2, "succeeded", "")]
    assert rows(run, "c") == [
        (1, "failed", "read_unavailable"),
        (2, "failed", "read_unavailable"),
        (3, "succeeded", ""),
    ]


def test_the_sleep_cap_holds_across_an_approval_pause(
    owner, workspace, fake_reads, clock, gated_send, settings, django_capture_on_commit_callbacks
):
    settings.FLOWS_RETRY_MAX_TOTAL_S = 40
    before = fake_reads("fake_before")
    after = fake_reads("fake_after")
    fail_first(before, 1, registry.ReadToolError("timeout"))
    after.error = registry.ReadToolError("timeout")
    retry = {"attempts": 2, "backoff_seconds": 25}
    run = run_flow(
        owner,
        workspace,
        read("b", tool="fake_before", retry=retry),
        {"id": "card", "kind": "approval", "tool": "fake_send", "args": {"body": "x"}},
        read("c", tool="fake_after", retry=retry),
    )
    assert run.state["retry_slept"] == pytest.approx(25.0)
    card = ApprovalRequest.objects.get(pk=run.waiting_request_id)
    with django_capture_on_commit_callbacks(execute=True):
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    # 25 s before the pause + 25 s after would pass 40 s: no second try.
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "read_unavailable")
    assert len(after.calls) == 1


def test_a_retryable_failure_of_a_non_retry_kind_runs_once(owner, workspace, monkeypatch, clock):
    """Even if a `retry` key reached an approval step (the schema refuses
    it) and the step failed `retryable`, the engine would not retry it."""
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="S",
        definition=definition({"id": "n", "kind": "notify", "text": "x"}),
    )
    run = FlowRun.objects.create(
        workspace=workspace,
        flow=flow,
        version=flow.versions.get(),
        trigger_kind="manual",
        requested_by=owner,
        status=FlowRun.Status.RUNNING,
    )
    calls = []

    def step_approval(self, step, context, path, extra):
        calls.append(path)
        raise engine.StepFailed("card_refused", retryable=True)

    monkeypatch.setattr(engine.Engine, "step_approval", step_approval)
    eng = engine.Engine(run)
    step = {
        "id": "c",
        "kind": "approval",
        "tool": "x",
        "retry": {"attempts": 3, "backoff_seconds": 1},
    }
    context = {"input": {}, "steps": {}, "now": ""}
    with pytest.raises(engine.StepFailed):
        eng.run_step(step, context, "c")
    assert calls == ["c"] and clock["slept"] == []


def _function_source(name):
    return textwrap.dedent(inspect.getsource(getattr(engine.Engine, name)))


def test_structurally_only_read_and_llm_raise_retryable_failures():
    assert engine.RETRY_STEP_KINDS == schema.RETRY_STEP_KINDS == frozenset({"read", "llm"})
    tree = ast.parse(textwrap.dedent(inspect.getsource(engine)))
    raisers = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.keyword) and inner.arg == "retryable":
                if not (isinstance(inner.value, ast.Constant) and inner.value.value is False):
                    raisers.add(node.name)
    # `StepFailed.__init__` stores it; only the two step kinds set it.
    assert raisers - {"__init__"} == {"step_read", "step_llm"}
    # The retry loop takes the policy only for the retry kinds.
    assert "RETRY_STEP_KINDS" in _function_source("run_step")
    for name in ("step_approval", "step_notify", "step_transform", "step_foreach"):
        source = _function_source(name)
        for marker in ('"retry"', "_backoff", "_retry_delay", "retryable"):
            assert marker not in source, (name, marker)


# --- llm steps ----------------------------------------------------------


@pytest.fixture
def seeded_prompt(db):
    migration = import_module("ai_core.migrations.0014_flows_llm_prompt_and_budget")
    migration.create_prompt_and_budget(django_apps, None)


@pytest.fixture
def provider(settings, seeded_prompt):
    settings.AI_FAKE_PROVIDER = True
    return ModelProvider.objects.create(
        name="fake-local",
        provider_type=ModelProvider.ProviderType.FAKE,
        model_id="fake-1",
        priority=0,
        personal_data_allowed=True,
    )


LLM = {
    "id": "s",
    "kind": "llm",
    "instruction": "Özetle.",
    "retry": {"attempts": 3, "backoff_seconds": 1},
}


def test_an_llm_retry_writes_one_model_usage_row_per_attempt(
    owner, workspace, provider, clock, monkeypatch, settings
):
    # One provider try per gateway call, so a step attempt is one row.
    settings.AI_MAX_RETRIES = 0
    calls = {"n": 0}
    original = fake_adapter.FakeAdapter.complete

    def complete(self, messages, params, *, purpose=""):
        calls["n"] += 1
        if purpose == "flows.llm" and calls["n"] == 1:
            raise AdapterError("timeout", retryable=True)
        return original(self, messages, params, purpose=purpose)

    monkeypatch.setattr(fake_adapter.FakeAdapter, "complete", complete)
    run = run_flow(owner, workspace, LLM)
    assert run.status == FlowRun.Status.SUCCEEDED, run.error_code
    assert rows(run) == [(1, "failed", "llm_unavailable"), (2, "succeeded", "")]
    usage = ModelUsage.objects.filter(purpose="flows.llm").order_by("created_at")
    assert usage.count() == calls["n"] == 2
    assert [row.success for row in usage] == [False, True]


def test_a_missing_prompt_fails_once_without_a_retry(owner, workspace, provider, clock):
    PromptTemplate.objects.filter(name=engine.LLM_PROMPT_NAME).delete()
    run = run_flow(owner, workspace, LLM)
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "llm_unavailable")
    assert rows(run) == [(1, "failed", "llm_unavailable")] and clock["slept"] == []
    assert not ModelUsage.objects.filter(purpose="flows.llm").exists()


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (GatewayError("rate_limit", retryable=True), "llm_unavailable"),
        (GatewayError("auth_error", retryable=False), "llm_unavailable"),
        (BudgetExceeded("flows", "daily"), "budget_exceeded"),
    ],
)
def test_a_non_transient_gateway_failure_is_not_retried(
    owner, workspace, provider, clock, monkeypatch, error, code
):
    calls = []

    def complete(self, *args, **kwargs):
        calls.append(1)
        raise error

    monkeypatch.setattr(engine.InferenceGateway, "complete", complete)
    run = run_flow(owner, workspace, LLM)
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, code)
    assert len(calls) == 1 and clock["slept"] == []


def test_a_transient_gateway_failure_is_retried_up_to_attempts(
    owner, workspace, provider, clock, monkeypatch
):
    calls = []

    def complete(self, *args, **kwargs):
        calls.append(1)
        raise GatewayError("provider_error", retryable=True)

    monkeypatch.setattr(engine.InferenceGateway, "complete", complete)
    run = run_flow(owner, workspace, LLM)
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "llm_unavailable")
    assert len(calls) == 3 and clock["slept"] == [1.0, 2.0]
