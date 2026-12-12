"""Phase 7 branch 2a (brief D5, D6, ADR-026 decisions 5-6): build, change and
classify calls through the InferenceGateway with a mocked adapter; invalid
outputs; the receipt; the task's compare-and-set, the lost-call sweep and
late results; unattended denial; prompts, budget and the seed command."""

import copy
import json
from decimal import Decimal
from io import StringIO
from unittest import mock

import pytest
from django.core.management import call_command

from ai_core.adapters.base import AdapterError
from ai_core.gateway import InferenceGateway
from ai_core.models import AIBudget, ModelUsage, PromptTemplate
from apps.modules.workshop import builder, seed, services, tasks
from apps.modules.workshop.models import WorkshopBuild, WorkshopCall, WorkshopVersion
from apps.modules.workshop.tests.builder_helpers import (
    adapter,
    adapters,
    built,
    cloud,
    gateway_env_fixture,  # noqa: F401 -- the `gateway_env` fixture
    ok,
    patch_text,
    request,
    spec_text,
)
from apps.modules.workshop.tests.conftest import clock_spec, part
from audit.models import AuditLog
from core.channels import CHANNEL_WEB
from core.context import request_id_var
from core.unattended import UnattendedDenied, unattended_run
from tools import registry

pytestmark = pytest.mark.django_db


@pytest.fixture
def cheap(gateway_env):
    return cloud("cheap", priority=10)


# --- build, change, request id, context report ------------------------------------


def test_a_build_call_creates_the_build_and_version_one(owner, workspace, cheap):
    call = request(owner, workspace, request_id="req-build-1")
    assert call.status == WorkshopCall.Status.PENDING and call.kind == "build"
    assert not ModelUsage.objects.exists()
    fake = adapter(ok(spec_text()))
    with adapters({"cheap": fake}):
        token = request_id_var.set("some-worker-id")
        try:
            done = builder.run_call(call.pk)
        finally:
            request_id_var.reset(token)
    assert done.status == WorkshopCall.Status.SUCCEEDED
    build = WorkshopBuild.objects.get(pk=call.build_id)
    assert build.current_version.number == 1 and build.current_version.origin == "build"
    assert build.title == "Saat mekanizması"
    [usage] = ModelUsage.objects.all()
    prompt = PromptTemplate.objects.get(name="friday_workshop_build").active_version
    assert usage.is_final and usage.purpose == "workshop.build"
    assert usage.workspace_id == workspace.pk and usage.user_id == owner.pk
    assert usage.prompt_version_id == prompt.pk and usage.request_id == "req-build-1"
    assert usage.context_report["workshop"] == {
        "build": str(build.pk),
        "call": str(call.pk),
        "op": "build",
    }
    assert usage.context_report["budget_session"] == f"workshop:{build.pk}"
    call.refresh_from_db()
    assert call.call_id == usage.call_id and call.prompt_version_id == prompt.pk
    assert call.result_version_id == build.current_version_id
    # The prompt's own output cap reached the adapter.
    params = fake.complete.call_args.args[1]
    assert params["max_tokens"] == 24000 and params["temperature"] == 0.2
    assert request_id_var.get() is None
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {"workshop.build_created", "workshop.version_created", "workshop.call_finished"} <= (
        actions
    )


def test_a_change_creates_version_two_from_patch_ops(owner, workspace, cheap):
    build = built(owner, workspace)
    call = request(owner, workspace, text="bir yelkovan mili ekle", mode="change", build=build)
    assert call.base_version_id == build.current_version_id
    fake = adapter(ok(patch_text()))
    with adapters({"cheap": fake}):
        done = builder.run_call(call.pk)
    assert done.status == "succeeded"
    build.refresh_from_db()
    version = build.current_version
    assert (version.number, version.origin, version.parent.number) == (2, "change", 1)
    assert [p["id"] for p in version.spec["parts"]][-1] == "minute_shaft"
    assert version.instruction == "bir yelkovan mili ekle"
    messages = fake.complete.call_args.args[0]
    assert "<current_spec>" in messages[1]["content"]
    assert fake.complete.call_args.args[1]["max_tokens"] == 8000
    assert ModelUsage.objects.filter(purpose="workshop.change").count() == 1


def test_a_local_build_is_personal_data_and_local_only(owner, workspace, cheap):
    call = request(owner, workspace, provider_class="local")
    gateway = mock.Mock()
    gateway.complete.return_value = mock.Mock(text=spec_text())
    builder.run_call(call.pk, gateway=gateway)
    kwargs = gateway.complete.call_args.kwargs
    assert kwargs["personal_data"] is True and kwargs["local_only"] is True
    assert kwargs["budget_session"] == f"workshop:{call.build_id}"


INVALID_BUILDS = {
    "parse": "Here is your model: {",
    "too_large": "x" * 100_000,
    "schema": json.dumps({**clock_spec(), "colour": "red"}),
    "range": json.dumps(
        {**clock_spec(), "parts": [part("base_plate", params={"x": 0, "y": 1, "z": 1})]}
    ),
    "id": json.dumps({**clock_spec(), "parts": [part("Base")]}),
    "parent": json.dumps({**clock_spec(), "parts": [part("a", parent="ghost")]}),
    "cycle": json.dumps({**clock_spec(), "parts": [part("a", parent="b"), part("b", parent="a")]}),
    "depth": json.dumps(
        {
            **clock_spec(),
            "parts": [part("p0")] + [part(f"p{i}", parent=f"p{i - 1}") for i in range(1, 10)],
        }
    ),
    "label": json.dumps({**clock_spec(), "title": " bad"}),
    "profile": json.dumps(
        {
            **clock_spec(),
            "parts": [
                part(
                    "bow",
                    kind="extrusion",
                    params={"profile": [[0, 0], [10, 10], [10, 0], [0, 10]], "depth": 2},
                )
            ],
        }
    ),
    "triangles": json.dumps(
        {
            **clock_spec(),
            "parts": [
                part(
                    f"g{i}",
                    kind="gear",
                    params={"teeth": 200, "module": 1, "thickness": 2, "bore_radius": 5},
                )
                for i in range(7)
            ],
        }
    ),
}


@pytest.mark.parametrize("reason", sorted(INVALID_BUILDS))
def test_an_invalid_build_output_stores_nothing(owner, workspace, cheap, reason):
    call = request(owner, workspace)
    with adapters({"cheap": adapter(ok(INVALID_BUILDS[reason]))}):
        done = builder.run_call(call.pk)
    assert (done.status, done.error_code, done.error_reason) == (
        "invalid_output",
        "workshop_invalid_output",
        reason,
    )
    build = WorkshopBuild.objects.get(pk=call.build_id)
    assert build.current_version_id is None and not WorkshopVersion.objects.exists()
    # The call still costs and is on the receipt.
    assert builder.receipt(build)["calls"][0]["call"] == str(call.pk)


def test_an_invalid_patch_leaves_the_build_unchanged(owner, workspace, cheap):
    build = built(owner, workspace)
    before = build.current_version_id
    bad = patch_text(ops=[{"op": "remove", "id": "base_plate", "cascade": False}])
    for text, code, reason in (
        (bad, "workshop_invalid_output", "patch"),
        (patch_text(ops=[]), "workshop_no_change", ""),
    ):
        call = request(owner, workspace, text="sil", mode="change", build=build)
        with adapters({"cheap": adapter(ok(text))}):
            done = builder.run_call(call.pk)
        assert (done.error_code, done.error_reason) == (code, reason)
        assert done.result_version_id is None
        build.refresh_from_db()
        assert build.current_version_id == before


def test_a_moved_base_is_stale(owner, workspace, cheap):
    build = built(owner, workspace)
    build = services.create_change_version(
        build=build,
        base_version=build.current_version,
        patch=json.loads(patch_text(ops=[], title="Masa saati")),
    ).build
    call = request(owner, workspace, text="büyüt", mode="change", build=build)
    services.revert(build=build, number=1, actor=owner, channel=CHANNEL_WEB)
    with adapters({"cheap": adapter(ok(patch_text()))}):
        done = builder.run_call(call.pk)
    assert (done.status, done.error_code) == ("failed", "workshop_stale_base")


# --- classify ------------------------------------------------------------------------


def test_auto_with_an_open_build_classifies_then_changes(owner, workspace, cheap):
    build = built(owner, workspace)
    call = request(owner, workspace, text="dişliyi büyüt", mode="auto", build=build)
    assert call.kind == "classify"
    with (
        adapters({"cheap": adapter(ok('{"intent": "change"}'))}),
        mock.patch.object(builder, "dispatch") as dispatch,
        mock.patch("django.db.transaction.on_commit", side_effect=lambda fn: fn()),
    ):
        done = builder.run_call(call.pk)
    assert (done.status, done.classified_as) == ("succeeded", "change")
    follow = WorkshopCall.objects.get(routed_by=call)
    dispatch.assert_called_once_with(follow.pk)
    assert (follow.kind, follow.build_id, follow.base_version_id) == (
        "change",
        build.pk,
        build.current_version_id,
    )
    with adapters({"cheap": adapter(ok(patch_text()))}):
        builder.run_call(follow.pk)
    build.refresh_from_db()
    assert build.current_version.number == 2
    classify_row = ModelUsage.objects.get(purpose="workshop.classify")
    assert classify_row.context_report["workshop"]["build"] is None
    calls = {line["kind"] for line in builder.receipt(build)["calls"]}
    assert calls == {"build", "classify", "change"}


def test_auto_classified_new_starts_a_new_build(owner, workspace, cheap):
    old = built(owner, workspace)
    call = request(owner, workspace, text="bir kutu yap", mode="auto", build=old)
    with adapters({"cheap": adapter(ok('```json\n{"intent": "new"}\n```'))}):
        builder.run_call(call.pk)
    call.refresh_from_db()
    assert call.classified_as == "new" and call.build_id != old.pk
    follow = WorkshopCall.objects.get(routed_by=call)
    assert (follow.kind, follow.build_id, follow.base_version_id) == ("build", call.build_id, None)
    new_receipt = builder.receipt(call.build)
    assert [line["kind"] for line in new_receipt["calls"]] == ["classify"]
    assert "classify" not in {line["kind"] for line in builder.receipt(old)["calls"]}


@pytest.mark.parametrize("text", ['{"intent": "both"}', "change", '{"intent": "new", "x": 1}'])
def test_a_classify_failure_asks_the_owner(owner, workspace, cheap, text):
    build = built(owner, workspace)
    call = request(owner, workspace, text="?", mode="auto", build=build)
    with adapters({"cheap": adapter(ok(text))}):
        done = builder.run_call(call.pk)
    assert (done.status, done.error_code) == ("invalid_output", "workshop_classify_failed")
    assert not WorkshopCall.objects.filter(routed_by=call).exists()


def test_no_classify_for_an_explicit_mode_or_without_an_open_build(owner, workspace, cheap):
    assert request(owner, workspace, mode="auto").kind == "build"
    WorkshopCall.objects.all().delete()
    build = built(owner, workspace)
    assert request(owner, workspace, mode="change", build=build).kind == "change"
    WorkshopCall.objects.filter(status="pending").delete()
    new = request(owner, workspace, mode="new", build=build)
    assert new.kind == "build" and new.build_id != build.pk
    # An unfinished open build is retried in place.
    WorkshopCall.objects.filter(status="pending").delete()
    retry = request(owner, workspace, mode="auto", build=new.build)
    assert (retry.kind, retry.build_id) == ("build", new.build_id)
    with pytest.raises(services.WorkshopError):
        request(owner, workspace, mode="change", build=new.build)


# --- the receipt -----------------------------------------------------------------------


def test_the_receipt_sums_every_attempt_row(owner, workspace, gateway_env):
    cloud("first", priority=1)
    cloud("second", priority=2)
    call = request(owner, workspace)
    retry = AdapterError("rate_limit", retryable=True)
    with adapters({"first": adapter(retry, ok(spec_text(), cost="0.02")), "second": adapter()}):
        builder.run_call(call.pk)
    build = WorkshopBuild.objects.get(pk=call.build_id)
    receipt = builder.receipt(build)
    rows = ModelUsage.objects.all()
    assert rows.count() == 2
    assert receipt["total_usd"] == str(sum(row.estimated_cost for row in rows))
    [line] = receipt["calls"]
    assert line["attempts"] == 2 and len(line["lines"]) == 1
    # A fallback across two providers appears as two lines.
    change = request(owner, workspace, text="büyüt", mode="change", build=build)
    fatal = AdapterError("provider_error", retryable=False)
    with adapters({"first": adapter(fatal), "second": adapter(ok(patch_text()))}):
        builder.run_call(change.pk)
    receipt = builder.receipt(build)
    [change_line] = [c for c in receipt["calls"] if c["kind"] == "change"]
    assert [line["provider"] for line in change_line["lines"]] == ["first", "second"]
    assert receipt["total_usd"] == str(sum(row.estimated_cost for row in ModelUsage.objects.all()))
    assert Decimal(receipt["caps"]["effective_daily_usd"]) == 3


def test_the_receipt_includes_lost_calls_and_never_another_workspace(
    owner, workspace, cheap, member, member_workspace
):
    build = built(owner, workspace)
    # A lost call that never stored its call_id: matched by context_report.
    ModelUsage.objects.create(
        workspace=workspace,
        purpose="workshop.change",
        estimated_cost="0.05",
        context_report={"workshop": {"build": str(build.pk), "call": "x", "op": "change"}},
    )
    ModelUsage.objects.create(
        workspace=member_workspace,
        purpose="workshop.change",
        estimated_cost="9",
        context_report={"workshop": {"build": str(build.pk), "call": "x", "op": "change"}},
    )
    receipt = builder.receipt(build)
    total = sum(r.estimated_cost for r in ModelUsage.objects.filter(workspace=workspace))
    assert receipt["total_usd"] == str(total) and len(receipt["calls"]) == 2


def _receipt_queries(build):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(connection) as captured:
        builder.receipt(build)
    return len(captured.captured_queries)


def test_the_receipt_query_count_does_not_grow_with_calls(owner, workspace, cheap):
    """Provider and prompt template are joined, not fetched per group."""
    build = built(owner, workspace)
    _receipt_queries(build)  # warm the per-process caches first
    one_call = _receipt_queries(build)
    for text in ("bir mil ekle", "bir mil daha ekle"):
        change = request(owner, workspace, text=text, mode="change", build=build)
        with adapters({"cheap": adapter(ok(patch_text(ops=[]), cost="0.01"))}):
            builder.run_call(change.pk)
        build.refresh_from_db()
    assert len(builder.receipt(build)["calls"]) == 3
    assert _receipt_queries(build) == one_call


def test_the_receipt_latency_is_the_sum_of_attempts(owner, workspace, gateway_env):
    cloud("first", priority=1)
    cloud("second", priority=2)
    call = request(owner, workspace)
    fatal = AdapterError("provider_error", retryable=False)
    with adapters({"first": adapter(fatal), "second": adapter(ok(spec_text()))}):
        builder.run_call(call.pk)
    rows = list(ModelUsage.objects.order_by("created_at"))
    for index, row in enumerate(rows):
        ModelUsage.objects.filter(pk=row.pk).update(latency_ms=100 * (index + 1))
    build = WorkshopBuild.objects.get(pk=call.build_id)
    [group] = builder.receipt(build)["calls"]
    assert len(rows) == 2
    assert group["latency_ms"] == 300
    assert [line["latency_ms"] for line in group["lines"]] == [100, 200]


# --- the task: CAS, lost calls, late results ----------------------------------------


def test_the_task_runs_a_call_once(owner, workspace, cheap):
    call = request(owner, workspace)
    fake = adapter(ok(spec_text()))
    with adapters({"cheap": fake}):
        assert tasks.run_call(str(call.pk)) == {"status": "succeeded"}
        assert tasks.run_call(str(call.pk)) == {"status": None}
    assert fake.complete.call_count == 1
    assert tasks.run_call.acks_late is False
    assert tasks.run_call.soft_time_limit == 240 and tasks.run_call.time_limit == 270


def test_a_late_result_after_the_sweep_is_discarded(owner, workspace, cheap):
    call = request(owner, workspace)

    def slow(messages, params, **kwargs):
        WorkshopCall.objects.filter(pk=call.pk).update(
            started_at=call.created_at.replace(year=2000)
        )
        assert builder.sweep_calls() == (0, 1)
        return ok(spec_text())

    fake = adapter()
    fake.complete.side_effect = slow
    with adapters({"cheap": fake}):
        assert builder.run_call(call.pk) is None
    call.refresh_from_db()
    assert (call.status, call.error_code) == ("failed", "workshop_call_lost")
    assert not WorkshopVersion.objects.exists()
    receipt = builder.receipt(call.build)
    assert receipt["calls"][0]["attempts"] == 1 and receipt["total_usd"] != "0"


def test_the_sweep_never_reruns_a_started_call(owner, workspace, cheap):
    from datetime import timedelta

    from django.utils import timezone

    call = request(owner, workspace)
    old = timezone.now() - timedelta(seconds=90)
    WorkshopCall.objects.filter(pk=call.pk).update(created_at=old, updated_at=old)
    with mock.patch.object(builder, "dispatch") as dispatch:
        assert builder.sweep_calls() == (1, 0)
        assert builder.sweep_calls() == (0, 0)  # re-published once only
    dispatch.assert_called_once_with(call.pk)
    WorkshopCall.objects.filter(pk=call.pk).update(
        status="running", started_at=timezone.now() - timedelta(seconds=10)
    )
    with mock.patch.object(builder, "dispatch") as dispatch:
        assert builder.sweep_calls() == (0, 0)
        WorkshopCall.objects.filter(pk=call.pk).update(
            started_at=timezone.now() - timedelta(seconds=301)
        )
        assert builder.sweep_calls() == (0, 1)
    dispatch.assert_not_called()
    call.refresh_from_db()
    assert call.error_code == "workshop_call_lost"
    with adapters({"cheap": adapter(ok(spec_text()))}):
        assert builder.run_call(call.pk) is None
    assert not ModelUsage.objects.exists()


def test_a_never_started_call_past_the_timeout_is_lost(owner, workspace, cheap):
    from datetime import timedelta

    from django.utils import timezone

    call = request(owner, workspace)
    old = timezone.now() - timedelta(seconds=400)
    WorkshopCall.objects.filter(pk=call.pk).update(created_at=old, updated_at=old)
    with mock.patch.object(builder, "dispatch") as dispatch:
        assert builder.sweep_calls() == (0, 1)
    dispatch.assert_not_called()


def test_the_task_rechecks_the_owner_and_the_caps(owner, workspace, cheap):
    call = request(owner, workspace)
    owner.is_owner = False
    owner.save()
    with adapters({"cheap": adapter()}):
        done = builder.run_call(call.pk)
    assert (done.status, done.error_code) == ("refused", "owner_required")
    assert not ModelUsage.objects.exists()


def test_build_and_change_versions_are_only_created_by_the_checked_caller(owner, workspace, cheap):
    """Branch 1 follow-up: `create_build_version`/`create_change_version` do
    no owner or unattended check themselves; `request_call` and the task do
    both before the gateway (and so before either helper runs)."""
    call = request(owner, workspace)
    with unattended_run("run-1", allowed_purposes=frozenset(), on_denied=lambda d: None):
        with adapters({"cheap": adapter(ok(spec_text()))}):
            done = builder.run_call(call.pk)
    assert (done.status, done.error_code) == ("refused", "workshop_unattended_denied")
    assert not WorkshopVersion.objects.exists() and not ModelUsage.objects.exists()
    with pytest.raises(services.WorkshopPermissionDenied):
        builder.request_call(actor=owner, workspace=workspace, channel="cli", text="x", mode="new")


# --- unattended, tools ---------------------------------------------------------------


def test_unattended_is_refused_by_the_service_and_the_gateway(owner, workspace, cheap):
    denials = []
    flows_purposes = frozenset({"flows.llm", "flows.draft"})
    with unattended_run("run-2", allowed_purposes=flows_purposes, on_denied=denials.append):
        with pytest.raises(builder.WorkshopUnattendedDenied):
            request(owner, workspace)
        for purpose in builder.PURPOSE.values():
            with pytest.raises(UnattendedDenied):
                InferenceGateway().complete(
                    purpose, [{"role": "user", "content": "x"}], actor=owner, workspace=workspace
                )
    assert len(denials) == 4
    assert not ModelUsage.objects.exists() and not WorkshopCall.objects.exists()


def test_no_tool_reaches_the_workshop():
    names = registry.list_tool_names() + registry.list_read_tool_names()
    assert not [name for name in names if "workshop" in name]


# --- prompts, budget, seed -----------------------------------------------------------


def test_the_prompts_carry_their_output_caps():
    expected = {
        "friday_workshop_classify": ("workshop.classify", 64),
        "friday_workshop_change": ("workshop.change", 8000),
        "friday_workshop_build": ("workshop.build", 24000),
        "friday_workshop_build_from_image": ("workshop.build_from_image", 24000),
    }
    for name, (purpose, cap) in expected.items():
        template = PromptTemplate.objects.get(name=name)
        assert template.purpose == purpose
        version = template.active_version
        assert version.version == 1 and version.model_params["max_tokens"] == cap
        assert version.content == seed.prompt_text(name)
    budget = AIBudget.objects.get(name="workshop")
    assert sorted(budget.purposes) == sorted(seed.PURPOSES)
    assert (budget.session_limit_usd, budget.daily_limit_usd, budget.monthly_limit_usd) == (
        1.5,
        3,
        15,
    )


def test_the_migration_table_equals_the_seed_table():
    import importlib

    migration = importlib.import_module("apps.modules.workshop.migrations.0002_prompts_and_budget")
    # Phase 7b D9: 0005 adds the fourth prompt and appends its purpose.
    picture = importlib.import_module("apps.modules.workshop.migrations.0005_build_from_image")
    assert {**migration.PROMPTS, **picture.PROMPTS} == seed.PROMPTS
    assert [*migration.PURPOSES, picture.PURPOSE] == list(seed.PURPOSES)
    for name in picture.PROMPTS:
        assert seed.CHANGELOGS[name] == "Initial version (Phase 7b branch 3)."


def test_the_prompt_examples_are_valid_specs():
    text = seed.prompt_text("friday_workshop_build")
    examples = [
        line for line in text.splitlines() if line.startswith('{"schema"') and "PART" not in line
    ]
    assert len(examples) == 2
    for example in examples:
        services.validated(json.loads(example))


def test_workshop_seed_recreates_and_never_edits():
    budget = AIBudget.objects.get(name="workshop")
    budget.daily_limit_usd = 1
    budget.save()
    PromptTemplate.objects.filter(name="friday_workshop_classify").delete()
    out = StringIO()
    call_command("workshop_seed", stdout=out)
    assert "friday_workshop_classify" in out.getvalue()
    assert PromptTemplate.objects.get(name="friday_workshop_classify").active_version
    assert AIBudget.objects.get(name="workshop").daily_limit_usd == 1
    AIBudget.objects.filter(name="workshop").delete()
    call_command("workshop_seed", stdout=StringIO())
    assert AIBudget.objects.get(name="workshop").session_limit_usd == 1.5
    out = StringIO()
    call_command("workshop_seed", stdout=out)
    assert out.getvalue().strip() == "nothing to create"


def test_every_branch_2a_code_is_registered():
    from core.error_codes import MODULE_PACK_ERROR_CODES

    codes = {
        cls.code
        for cls in vars(builder).values()
        if isinstance(cls, type) and issubclass(cls, services.WorkshopError)
    }
    assert codes - {"invalid", "permission_denied"} <= MODULE_PACK_ERROR_CODES
    assert {
        "workshop_classify_failed",
        "workshop_build_cap",
        "workshop_call_over_cap",
        "workshop_daily_cap",
        "workshop_budget_exceeded",
        "workshop_prompt_too_long",
        "workshop_unattended_denied",
        "workshop_provider_unavailable",
        "workshop_provider_error",
        "workshop_call_lost",
    } <= codes


def test_the_prompt_copy_of_a_spec_escapes_and_the_stored_spec_is_unchanged():
    spec = clock_spec()
    spec["parts"][0]["label"]["text"] = "a<b>&c"
    before = copy.deepcopy(spec)
    text = builder.spec_for_prompt(spec)
    assert "<" not in text and ">" not in text and "&" not in text
    assert json.loads(text) == spec == before
