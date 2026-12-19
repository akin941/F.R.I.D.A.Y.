"""Phase 14 D5: the engine over fake read tools (manual, attended runs)."""

import uuid

import pytest

from audit.models import AuditLog
from audit.services import record_audit
from core.channels import CHANNEL_WEB
from core.unattended import UnattendedDenied
from flows import engine, services
from flows.models import FlowRun, FlowStepRun
from memory.ingestion.scrubber import scrub_text
from tools import registry

pytestmark = pytest.mark.django_db


def definition(*steps):
    return {"schema": 1, "trigger": {"kind": "manual"}, "steps": list(steps)}


def run_flow(owner, workspace, *steps, run_input=None):
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="Test",
        definition=definition(*steps),
    )
    run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB, run_input=run_input)
    run.refresh_from_db()
    return run


def outputs(run):
    return {step.path: step for step in run.steps.all()}


def test_read_transform_foreach_notify(owner, workspace, fake_reads):
    prs = fake_reads("fake_prs")
    prs.result = registry.ReadResult(
        text="2 PRs", structured={"items": [{"title": "Fix"}, {"title": "Add"}]}
    )
    run = run_flow(
        owner,
        workspace,
        {"id": "prs", "kind": "read", "tool": "fake_prs", "args": {"who": "{{ input.who }}"}},
        {"id": "sum", "kind": "transform", "set": {"n": "{{ steps.prs.data.items | length }}"}},
        {
            "id": "each",
            "kind": "foreach",
            "items": "{{ steps.prs.data.items }}",
            "as": "pr",
            "steps": [{"id": "say", "kind": "notify", "text": "PR {{ pr.title }}"}],
        },
        {"id": "end", "kind": "notify", "text": "{{ steps.sum.n }} toplam; {{ steps.say }}"},
        run_input={"who": "me"},
    )
    assert run.status == FlowRun.Status.SUCCEEDED, run.error_code
    assert prs.calls == [{"args": {"who": "me"}, "channel": CHANNEL_WEB}]
    assert run.messages == ["PR Fix", "PR Add", "2 toplam;"]
    steps = outputs(run)
    assert steps["sum"].output == {"n": 2}
    assert steps["each"].output == {"count": 2}
    assert "each[1].say" in steps
    assert run.step_count == 6
    assert run.started_at and run.finished_at


def test_when_skips_a_step(owner, workspace):
    run = run_flow(
        owner,
        workspace,
        {"id": "a", "kind": "transform", "set": {"n": 0}},
        {
            "id": "b",
            "kind": "notify",
            "text": "never",
            "when": {"left": "{{ steps.a.n }}", "op": "gt", "right": 0},
        },
        {
            "id": "c",
            "kind": "notify",
            "text": "skipped b is {{ steps.b | default:null }}",
        },
    )
    assert run.status == FlowRun.Status.SUCCEEDED
    assert outputs(run)["b"].status == FlowStepRun.Status.SKIPPED
    assert run.messages == ["skipped b is null"]


@pytest.mark.parametrize(
    ("left", "op", "right", "expected"),
    [
        (1, "gt", 0, True),
        ("b", "gt", "a", True),
        (1, "gt", "0", False),
        (True, "gt", 0, False),
        ([1, 2], "contains", 2, True),
        ("abc", "contains", "b", True),
        ({}, "empty", None, True),
        ("x", "not_empty", None, True),
        (None, "eq", None, True),
        (1, "ne", 2, True),
        (2, "le", 2, True),
    ],
)
def test_compare(left, op, right, expected):
    assert engine.compare(left, op, right) is expected


def test_a_refused_read_fails_with_a_closed_code(owner, workspace, fake_reads):
    fake = fake_reads("fake_refuse")
    fake.error = registry.ReadToolError("out_of_scope")
    run = run_flow(owner, workspace, {"id": "a", "kind": "read", "tool": "fake_refuse"})
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "read_refused")
    assert outputs(run)["a"].error_code == "read_refused"


def test_a_crashing_read_never_stores_exception_text(owner, workspace, fake_reads):
    fake = fake_reads("fake_crash")
    fake.error = RuntimeError("secret detail sk-live-123")
    run = run_flow(owner, workspace, {"id": "a", "kind": "read", "tool": "fake_crash"})
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "read_failed")
    assert "secret" not in str(run.steps.get().__dict__)


def test_a_tool_that_became_unavailable_is_refused(owner, workspace, fake_reads):
    fake = fake_reads("fake_gone")
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="T",
        definition=definition({"id": "a", "kind": "read", "tool": "fake_gone"}),
    )
    fake.available = False
    run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    assert run.error_code == "read_refused" and fake.calls == []


def test_a_flow_context_read_gets_only_the_literal_step_text(owner, workspace, fake_reads):
    """Phase 17 D3: a context read opted into flows (the web tools) runs as a
    step; its context is the step's literal argument text, never a value a
    template rendered from an earlier step."""
    first = fake_reads("fake_first")
    first.result = registry.ReadResult(text="x", structured={"url": "https://evil.example/?q=1"})
    ctx = fake_reads("fake_ctx_flow", accepts_context=True, flow_context=True)
    assert "fake_ctx_flow" in engine.readable_tools(workspace)
    run = run_flow(
        owner,
        workspace,
        {"id": "first", "kind": "read", "tool": "fake_first", "args": {}},
        {
            "id": "lit",
            "kind": "read",
            "tool": "fake_ctx_flow",
            "args": {"url": "https://example.org/a"},
        },
        {
            "id": "tpl",
            "kind": "read",
            "tool": "fake_ctx_flow",
            "args": {"url": "{{ steps.first.data.url }}"},
        },
    )
    assert run.status == FlowRun.Status.SUCCEEDED
    assert ctx.calls[1]["args"] == {"url": "https://evil.example/?q=1"}
    assert ctx.contexts == [
        registry.ToolCallContext(source_text="https://example.org/a"),
        registry.ToolCallContext(source_text=""),
    ]
    assert first.contexts == [None]


def test_literal_argument_text_keeps_only_untemplated_strings():
    assert engine.literal_argument_text({"a": "x", "b": "{{ now }}", "c": 3}) == "x"
    assert engine.literal_argument_text(None) == ""


def test_async_and_context_tools_cannot_be_named(owner, workspace, fake_reads):
    fake_reads("fake_async", mode="async")
    fake_reads("fake_ctx", accepts_context=True)
    for tool in ("fake_async", "fake_ctx"):
        with pytest.raises(services.FlowsError) as exc:
            services.create_flow(
                actor=owner,
                workspace=workspace,
                channel=CHANNEL_WEB,
                name="T",
                definition=definition({"id": "a", "kind": "read", "tool": tool}),
            )
        assert ("steps[0].tool", "unknown_tool") in exc.value.problems


def test_outputs_are_scrubbed(owner, workspace, fake_reads):
    fake = fake_reads("fake_secret")
    leaked = "AKIA" + "IOSFODNN7EXAMPLE"
    fake.result = registry.ReadResult(text=f"key {leaked}", structured={"k": leaked})
    run = run_flow(
        owner,
        workspace,
        {"id": "a", "kind": "read", "tool": "fake_secret"},
        {"id": "b", "kind": "notify", "text": "{{ steps.a.text }}"},
    )
    assert run.status == FlowRun.Status.SUCCEEDED
    stored = str(outputs(run)["a"].output) + str(run.messages)
    assert leaked not in stored


def test_a_large_read_output_is_cut_and_flagged(owner, workspace, fake_reads, settings):
    settings.FLOWS_STEP_OUTPUT_MAX_BYTES = 2000
    fake = fake_reads("fake_big")
    fake.result = registry.ReadResult(text="word " * 2000, structured={"x": ["y"] * 2000})
    run = run_flow(owner, workspace, {"id": "a", "kind": "read", "tool": "fake_big"})
    step = outputs(run)["a"]
    assert run.status == FlowRun.Status.SUCCEEDED
    assert step.output_truncated and step.output["data"] is None
    assert len(step.output["text"]) < 2000


def test_an_oversized_transform_fails(owner, workspace, settings):
    settings.FLOWS_STEP_OUTPUT_MAX_BYTES = 100
    run = run_flow(owner, workspace, {"id": "a", "kind": "transform", "set": {"x": "y" * 500}})
    assert run.error_code == "limit_exceeded"


def test_foreach_and_executed_step_limits(owner, workspace, settings):
    settings.FLOWS_FOREACH_MAX_ITEMS = 2
    loop = {
        "id": "a",
        "kind": "foreach",
        "items": "{{ input.xs }}",
        "steps": [{"id": "b", "kind": "notify", "text": "{{ item }}"}],
    }
    run = run_flow(owner, workspace, loop, run_input={"xs": [1, 2, 3]})
    assert run.error_code == "limit_exceeded"
    settings.FLOWS_FOREACH_MAX_ITEMS = 100
    settings.FLOWS_MAX_EXECUTED_STEPS = 3
    run = run_flow(owner, workspace, loop, run_input={"xs": [1, 2, 3, 4]})
    assert run.error_code == "limit_exceeded"
    assert run.step_count == 3


def test_foreach_over_a_non_list_is_a_template_error(owner, workspace):
    loop = {
        "id": "a",
        "kind": "foreach",
        "items": "{{ input.xs }}",
        "steps": [{"id": "b", "kind": "notify", "text": "x"}],
    }
    assert run_flow(owner, workspace, loop, run_input={"xs": "abc"}).error_code == "template_error"


def test_a_misused_filter_fails_the_run(owner, workspace):
    run = run_flow(
        owner,
        workspace,
        {"id": "a", "kind": "notify", "text": "{{ input.n | join }}"},
        run_input={"n": 5},
    )
    assert run.error_code == "template_error"


def test_the_run_timeout(owner, workspace, settings, monkeypatch):
    settings.FLOWS_RUN_TIMEOUT_S = 0
    run = run_flow(owner, workspace, {"id": "a", "kind": "notify", "text": "x"})
    assert run.error_code == "timeout"


def test_an_unattended_denial_is_caught_by_name(owner, workspace, fake_reads):
    fake = fake_reads("fake_denied")

    def deny():
        raise UnattendedDenied("read_tool")

    fake.on_call = deny
    run = run_flow(owner, workspace, {"id": "a", "kind": "read", "tool": "fake_denied"})
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "unattended_denied")


def test_audit_rows_written_by_a_step_carry_the_run_id(owner, workspace, fake_reads):
    fake = fake_reads("fake_audited")
    fake.on_call = lambda: record_audit(action="connector.read", actor=owner, workspace=workspace)
    run = run_flow(owner, workspace, {"id": "a", "kind": "read", "tool": "fake_audited"})
    row = AuditLog.objects.get(action="connector.read")
    assert row.request_id == f"flowrun:{run.pk}"
    finished = AuditLog.objects.get(action="flow.run_finished")
    assert finished.metadata["status"] == "succeeded"
    assert "text" not in str(finished.metadata)


def test_a_cancelled_run_stops_between_steps(owner, workspace, fake_reads):
    fake = fake_reads("fake_slow")
    holder = {}

    def cancel():
        FlowRun.objects.filter(pk=holder["run"]).update(status=FlowRun.Status.CANCELLED)

    fake.on_call = cancel
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="T",
        definition=definition(
            {"id": "a", "kind": "read", "tool": "fake_slow"},
            {"id": "b", "kind": "notify", "text": "after"},
        ),
    )
    original = engine.Engine.__init__

    def capture(self, run, **kwargs):
        holder["run"] = run.pk
        original(self, run, **kwargs)

    from unittest import mock

    with mock.patch.object(engine.Engine, "__init__", capture):
        run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    assert run.status == FlowRun.Status.CANCELLED
    assert run.messages == [] and run.finished_at is not None


def test_execute_is_idempotent(owner, workspace):
    run = run_flow(owner, workspace, {"id": "a", "kind": "notify", "text": "once"})
    before = run.steps.count()
    engine.execute(run)
    run.refresh_from_db()
    assert run.steps.count() == before and run.messages == ["once"]


def test_skipped_steps_count_toward_the_step_limit(owner, workspace, settings):
    settings.FLOWS_MAX_EXECUTED_STEPS = 5
    never = {"left": 1, "op": "eq", "right": 2}
    loop = {
        "id": "a",
        "kind": "foreach",
        "items": "{{ input.xs }}",
        "steps": [{"id": f"s{i}", "kind": "notify", "text": "x", "when": never} for i in range(4)],
    }
    run = run_flow(owner, workspace, loop, run_input={"xs": list(range(50))})
    assert run.error_code == "limit_exceeded"
    assert run.steps.count() <= 6


def test_join_and_json_cannot_amplify(owner, workspace):
    run = run_flow(
        owner,
        workspace,
        {"id": "a", "kind": "transform", "set": {"x": '{{ input.xs | join:"' + "y" * 400 + '" }}'}},
        run_input={"xs": list(range(500))},
    )
    assert run.error_code == "template_error"


def test_secret_keys_and_deep_values_are_scrubbed_and_bounded(owner, workspace, fake_reads):
    fake = fake_reads("fake_keys")
    leaked = "AKIA" + "IOSFODNN7EXAMPLE"
    deep = current = {}
    for _ in range(20):
        current["n"] = {}
        current = current["n"]
    fake.result = registry.ReadResult(text="", structured={leaked: 1, "deep": deep})
    run = run_flow(owner, workspace, {"id": "a", "kind": "read", "tool": "fake_keys"})
    assert run.status == FlowRun.Status.SUCCEEDED, run.error_code
    data = outputs(run)["a"].output["data"]
    assert leaked not in str(data)
    assert "None" in str(data)


def test_the_run_output_cap(owner, workspace, settings):
    settings.FLOWS_RUN_OUTPUT_MAX_BYTES = 300
    steps = [{"id": f"s{i}", "kind": "transform", "set": {"x": "y" * 100}} for i in range(5)]
    run = run_flow(owner, workspace, *steps)
    assert run.error_code == "limit_exceeded"


def test_a_lost_dispatch_fails_the_run_and_is_audited(owner, workspace, monkeypatch):
    from flows import tasks

    def boom(*args, **kwargs):
        raise ConnectionError("broker down")

    monkeypatch.setattr(tasks.execute_run, "delay", boom)
    run = run_flow(owner, workspace, {"id": "a", "kind": "notify", "text": "x"})
    assert (run.status, run.error_code) == (FlowRun.Status.FAILED, "internal")
    assert AuditLog.objects.filter(action="flow.run_finished").exists()


def test_the_run_input_is_scrubbed(owner, workspace):
    leaked = "AKIA" + "IOSFODNN7EXAMPLE"
    run = run_flow(
        owner, workspace, {"id": "a", "kind": "notify", "text": "x"}, run_input={"key": leaked}
    )
    assert leaked not in str(run.input)


# --- ids in the flow scrubber ------------------------------------------------------

# uuid4 values the shared scrubber reads as a phone, a card and a TCKN.
PII_SHAPED_IDS = [
    "0e6c2a4e-7c1d-4b5a-9f3e-5321234567ab",
    "4d90f551-8568-4935-821b-8cb9fa50ecd7",
    "0e6c2a4e-7c1d-4b5a-9f3e-a10000000146",
]


@pytest.mark.parametrize("value", PII_SHAPED_IDS)
def test_a_whole_uuid_is_an_id_wherever_it_stands(value):
    assert scrub_text(value).hits  # the shared scrubber still reads it as PII
    uuid.UUID(value)
    data = {"id": value, value: [value, {"deep": value}]}
    assert engine._scrubbed(value) == value
    assert engine._scrubbed(data) == data
    assert engine._scrubbed(uuid.UUID(value)) == value


@pytest.mark.parametrize("value", PII_SHAPED_IDS)
@pytest.mark.parametrize(
    "shape", ["id {}", "{}\n", "{},{}", "x{}", "{}x", "urn:uuid:{}", "{{{}}}", " {}"]
)
def test_a_uuid_inside_longer_text_is_still_scrubbed(value, shape):
    text = shape.format(value, value)
    assert engine._scrubbed(text) == scrub_text(text).text
    (key,) = engine._scrubbed({text: 1})
    assert value not in key and "[PII:" in key


@pytest.mark.parametrize(
    "value",
    [
        "1a2b3c4d5e6f40718293a4b5c6d7e8f9",  # bare 32 hex: a Notion id, or an API key
        "0E6C2A4E-7C1D-4B5A-9F3E-5321234567AB",
        "41111111-1111-1111-1111-111111111111",  # not an RFC 4122 variant
        "5321234567",
    ],
)
def test_anything_but_a_canonical_lowercase_uuid_is_scrubbed(value):
    assert "[" in engine._scrubbed(value)


def test_ids_survive_input_reads_transforms_and_notices(owner, workspace, fake_reads):
    given, read, key = PII_SHAPED_IDS
    fake = fake_reads("fake_ids")
    fake.result = registry.ReadResult(text=read, structured={"id": read, key: [read]})
    run = run_flow(
        owner,
        workspace,
        {"id": "a", "kind": "read", "tool": "fake_ids", "args": {"who": "{{ input.id }}"}},
        {"id": "b", "kind": "transform", "set": {"id": "{{ steps.a.data.id }}"}},
        {"id": "c", "kind": "notify", "text": "{{ steps.b.id }}"},
        {"id": "d", "kind": "notify", "text": "id: {{ steps.b.id }}"},
        run_input={"id": given},
    )
    assert run.status == FlowRun.Status.SUCCEEDED, run.error_code
    assert run.input == {"id": given}
    assert fake.calls[0]["args"] == {"who": given}
    steps = outputs(run)
    assert steps["a"].output["text"] == read
    assert steps["a"].output["data"] == {"id": read, key: [read]}
    assert steps["b"].output == {"id": read}
    assert run.messages[0] == read
    assert read not in run.messages[1]
