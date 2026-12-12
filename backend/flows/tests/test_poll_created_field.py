"""Phase 21 D7 (ADR-025 decision 5): `PollItems.created_field` -- its shape,
its `spec_fingerprint` material (only when set, so no Phase 20 poll version
drifts) and the poll's skew guard: an unseen item created before the
baseline minus `FLOWS_POLL_CREATED_SKEW_S` (a window slide) or with an
empty/unparseable creation time is marked seen without firing; undated
items are counted (`skipped_undated`) in the `flow.poll` audit row. Reads
without `created_field` keep the Phase 20 behaviour. Fake read tools only;
the GitHub reads themselves are exercised in
`ops/tests/test_github_polls_e2e.py`."""

import dataclasses
from datetime import timedelta

import pytest
from django.utils import timezone

from audit.models import AuditLog
from core.channels import CHANNEL_WEB
from flows import approval, polling, services
from flows.models import FlowPollState, FlowRun
from tools import registry

pytestmark = pytest.mark.django_db

DATED = registry.PollItems(list_path="items", key="id", max_items=5, created_field="created")
PLAIN = registry.PollItems(list_path="items", key="id", max_items=5)
NOTIFY = {"id": "n", "kind": "notify", "text": "{{ input.count }}"}


def trigger(tool="fake_dated"):
    return {"kind": "poll", "tool": tool, "args": {"feed": "x"}, "every_minutes": 5}


def approved(owner, workspace, tool="fake_dated", name="P"):
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name=name,
        definition={"schema": 1, "trigger": trigger(tool), "steps": [NOTIFY]},
    )
    version = flow.versions.get()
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


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def result(*items):
    return registry.ReadResult(
        text="x", structured={"items": [{"id": key, "created": created} for key, created in items]}
    )


@pytest.fixture
def dated(fake_reads):
    fake = fake_reads("fake_dated", poll_items=DATED)
    fake.result = result()
    return fake


def runs(flow):
    return list(FlowRun.objects.filter(flow=flow).order_by("created_at"))


def baseline_at(flow):
    return FlowPollState.objects.get(flow=flow).baselined_at


# --- shape and fingerprint -------------------------------------------------------


def test_created_field_is_optional_and_must_be_an_identifier(fake_reads):
    assert registry.PollItems("items", "id", 5).created_field == ""
    assert registry.poll_items_problems(DATED) == []
    for bad in ("created at", "1x", 3):
        problems = registry.poll_items_problems(dataclasses.replace(DATED, created_field=bad))
        assert problems == ["created_field must be empty or an identifier"]
    with pytest.raises(ValueError):
        fake_reads("fake_bad", poll_items=dataclasses.replace(DATED, created_field="a.b"))


def test_the_fingerprint_covers_created_field_only_when_set(fake_reads):
    plain = fake_reads("fake_plain_poll", poll_items=PLAIN)
    dated_spec = dataclasses.replace(plain.spec, poll_items=DATED)
    renamed = dataclasses.replace(
        plain.spec, poll_items=dataclasses.replace(DATED, created_field="opened")
    )
    unset = approval.spec_fingerprint(plain.spec, poll=True)
    assert approval.spec_fingerprint(dated_spec, poll=True) != unset
    assert approval.spec_fingerprint(renamed, poll=True) != approval.spec_fingerprint(
        dated_spec, poll=True
    )
    # A read step's fingerprint never covers poll_items at all.
    assert approval.spec_fingerprint(dated_spec) == approval.spec_fingerprint(plain.spec)


def test_phase_20_poll_fingerprints_are_unchanged():
    """The poll-trigger fingerprints of the Phase 20 sources (no
    `created_field`), as computed before Phase 21: no approved poll version
    drifts."""
    for name, pin in PHASE_20_POLL_PINS.items():
        spec = registry.get_read_tool(name)
        assert spec.poll_items.created_field == "", name
        assert approval.spec_fingerprint(spec, poll=True) == pin, name


# Computed with `integ/phase-13` 3ef0b928's `approval.spec_fingerprint(spec,
# poll=True)` (before this branch) over the same specs.
PHASE_20_POLL_PINS = {
    "feed_items": "7902529cf4c3246d5bd55f1672f5409037692bd275eb1ca4153f00a54764dfcd",
    "hn_front_page": "a3f2b69675e67118bfe4b9d3908d3114b579bad74cd4e27e29f5295281f713ed",
    "hn_search": "ad6a443f2cf0388c7b93413e5ad62192a7fcdc9fd554a2c33837c5cc20406397",
    "todoist_tasks": "a9fe7f954dff9b90fee89e602fabd51c2e02825b05a3d36d12d2ee29662cbc29",
    "mail_search": "b79f7d1bffd1c8a1f857cb927149cdfd31292a9612fc400b96c71fe5749e1dcb",
}


def test_the_github_lists_fingerprint_their_created_field():
    for name in ("github_issues", "github_pull_requests"):
        spec = registry.get_read_tool(name)
        assert spec.poll_items.created_field == "created_at"
        without = dataclasses.replace(
            spec, poll_items=dataclasses.replace(spec.poll_items, created_field="")
        )
        assert approval.spec_fingerprint(spec, poll=True) != approval.spec_fingerprint(
            without, poll=True
        )


# --- the skew guard -----------------------------------------------------------------


def test_an_item_created_before_the_baseline_never_fires(owner, workspace, dated):
    flow = approved(owner, workspace)
    dated.result = result(("a", iso(timezone.now() - timedelta(days=3))))
    assert polling.poll(flow.pk) == "baseline"
    base = baseline_at(flow)
    old = iso(base - timedelta(days=1))
    new = iso(base + timedelta(minutes=1))
    dated.result = result(("b", old), ("a", old))
    assert polling.poll(flow.pk) == "no_new"
    assert runs(flow) == []
    state = FlowPollState.objects.get(flow=flow)
    assert polling.item_digest(state.source_sha256, "b") in state.seen
    # Marked seen: even if it later looks new, it never fires.
    dated.result = result(("c", new), ("b", new))
    assert polling.poll(flow.pk) == "started"
    (run,) = runs(flow)
    assert [item["id"] for item in run.input["items"]] == ["c"]


def test_the_skew_window_lets_a_slightly_early_item_fire(owner, workspace, dated, settings):
    settings.FLOWS_POLL_CREATED_SKEW_S = 300
    flow = approved(owner, workspace)
    polling.poll(flow.pk)
    base = baseline_at(flow)
    dated.result = result(
        ("inside", iso(base - timedelta(seconds=200))),
        ("outside", iso(base - timedelta(seconds=400))),
    )
    assert polling.poll(flow.pk) == "started"
    assert [item["id"] for item in runs(flow)[0].input["items"]] == ["inside"]
    settings.FLOWS_POLL_CREATED_SKEW_S = 0
    dated.result = result(("late", iso(base - timedelta(seconds=10))))
    assert polling.poll(flow.pk) == "no_new"


@pytest.mark.parametrize(
    "created", ["", None, "garbage", "2026-12-11", "2026-12-11T10:00:00", 1765447200, "  "]
)
def test_an_undated_item_fails_closed_and_is_counted(owner, workspace, dated, created):
    flow = approved(owner, workspace)
    polling.poll(flow.pk)
    dated.result = result(("u", created))
    assert polling.poll(flow.pk) == "no_new"  # the outcome did not change ...
    assert runs(flow) == []
    # ... but the count makes the poll write its row (a count, no item text).
    row = AuditLog.objects.filter(action="flow.poll").latest("created_at")
    assert row.metadata == {
        "outcome": "no_new",
        "tool": "fake_dated",
        "items": 0,
        "skipped_undated": 1,
    }
    # Marked seen: it never fires later, and is not counted again.
    dated.result = result(("u", iso(timezone.now())))
    assert polling.poll(flow.pk) == "no_new"
    assert AuditLog.objects.filter(action="flow.poll", metadata__skipped_undated=1).count() == 1


def test_a_started_poll_reports_its_undated_count(owner, workspace, dated):
    flow = approved(owner, workspace)
    polling.poll(flow.pk)
    now = iso(timezone.now() + timedelta(minutes=1))
    dated.result = result(("n", now), ("u", ""), ("v", "bad"))
    assert polling.poll(flow.pk) == "started"
    (run,) = runs(flow)
    assert [item["id"] for item in run.input["items"]] == ["n"]
    row = AuditLog.objects.get(action="flow.poll", metadata__outcome="started")
    assert row.metadata["skipped_undated"] == 2 and row.metadata["run"] == str(run.pk)
    state = FlowPollState.objects.get(flow=flow)
    assert {polling.item_digest(state.source_sha256, k) for k in "nuv"} <= set(state.seen)


def test_a_refused_start_marks_nothing_seen_not_even_skipped_items(
    owner, workspace, dated, settings
):
    flow = approved(owner, workspace)
    polling.poll(flow.pk)
    seen = FlowPollState.objects.get(flow=flow).seen
    dated.result = result(("n", iso(timezone.now() + timedelta(minutes=1))), ("u", ""))
    settings.FLOWS_RUNS_PER_DAY = 0
    assert polling.poll(flow.pk) == "throttled"
    assert FlowPollState.objects.get(flow=flow).seen == seen


def test_reads_without_created_field_keep_the_phase_20_behaviour(owner, workspace, fake_reads):
    plain = fake_reads("fake_plain", poll_items=PLAIN)
    plain.result = result(("a", ""))
    flow = approved(owner, workspace, tool="fake_plain")
    assert polling.poll(flow.pk) == "baseline"
    # Undated, "old" -- irrelevant without created_field: a new key fires.
    plain.result = result(("b", ""), ("c", "1999-01-01T00:00:00Z"), ("a", ""))
    assert polling.poll(flow.pk) == "started"
    (run,) = runs(flow)
    assert [item["id"] for item in run.input["items"]] == ["b", "c"]
    row = AuditLog.objects.get(action="flow.poll", metadata__outcome="started")
    assert "skipped_undated" not in row.metadata
