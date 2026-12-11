"""Phase 21 D7 (ADR-025 decision 4): `poll_rate_limited`, a deferred poll
outcome -- not a failure (no failure count, no doubling, no reset) -- and
the claim's deferral to `last_polled_at + FLOWS_POLL_RATE_LIMIT_BACKOFF_
MINUTES`; and `poll_shape` for a result with no reduced structure that was
not truncated. Fake read tools only; the real GitHub and HTTP-bridge rate
limits are in `ops/tests/test_github_polls_e2e.py`."""

from datetime import timedelta

import pytest
from django.utils import timezone

from audit.models import AuditLog
from core.channels import CHANNEL_WEB
from flows import polling, services, tasks
from flows.models import Flow, FlowPollState, FlowRun
from tools import registry

pytestmark = pytest.mark.django_db

ITEMS = registry.PollItems(list_path="items", key="id", max_items=5)


def LIMITED():  # noqa: N802 -- reads like the constant it stands for
    """The provider's own rate limit (a classified text, an HTTP 429)."""
    return registry.ReadToolError("rate_limited", upstream=True)


def approved(owner, workspace, *steps):
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="P",
        definition={
            "schema": 1,
            "trigger": {"kind": "poll", "tool": "fake_feed", "args": {}, "every_minutes": 5},
            "steps": list(steps) or [{"id": "n", "kind": "notify", "text": "x"}],
        },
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


@pytest.fixture
def feed(fake_reads):
    fake = fake_reads("fake_feed", poll_items=ITEMS)
    fake.result = registry.ReadResult(text="x", structured={"items": [{"id": "a"}]})
    return fake


@pytest.fixture
def dispatched(monkeypatch):
    sent = []
    monkeypatch.setattr(tasks.poll_flow, "delay", lambda flow_id: sent.append(flow_id))
    return sent


def test_a_rate_limited_read_is_deferred_not_failed(owner, workspace, feed, settings):
    settings.FLOWS_POLL_FAILURE_BACKOFF = 1
    flow = approved(owner, workspace)
    assert polling.poll(flow.pk) == "baseline"
    FlowPollState.objects.filter(flow=flow).update(failures=2)
    feed.error = LIMITED()
    assert polling.poll(flow.pk) == "poll_rate_limited"
    assert polling.poll(flow.pk) == "poll_rate_limited"
    state = FlowPollState.objects.get(flow=flow)
    # Neither counted nor reset: the doubling backoff is not fed.
    assert (state.last_outcome, state.failures) == ("poll_rate_limited", 2)
    assert "poll_rate_limited" in polling.DEFERRED_OUTCOMES
    assert "poll_rate_limited" not in polling.FAILURE_OUTCOMES | polling.SUCCESS_OUTCOMES
    assert (
        AuditLog.objects.filter(action="flow.poll", metadata__outcome="poll_rate_limited").count()
        == 1
    )
    feed.error = None
    assert polling.poll(flow.pk) == "no_new"
    assert FlowPollState.objects.get(flow=flow).failures == 0


def test_a_rate_limited_first_poll_records_an_unbaselined_deferral(
    owner, workspace, feed, dispatched, settings
):
    settings.FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES = 60
    flow = approved(owner, workspace)
    feed.error = LIMITED()
    polled_at = timezone.now() - timedelta(minutes=10)
    assert polling.poll(flow.pk, now=polled_at) == "poll_rate_limited"
    state = FlowPollState.objects.get(flow=flow)
    assert (state.source_sha256, state.seen, state.baselined_at) == ("", [], None)
    assert (state.last_outcome, state.last_polled_at, state.failures) == (
        "poll_rate_limited",
        polled_at,
        0,
    )
    assert polling.last_stateless_failure(flow) == ""  # not a failure code
    # The claim defers it like any other rate-limited poll ...
    now = timezone.now()
    until = polled_at + timedelta(minutes=60)
    Flow.objects.filter(pk=flow.pk).update(next_run_at=now - timedelta(seconds=1))
    assert polling.run_due_polls(now) == 0
    flow.refresh_from_db()
    assert flow.next_run_at == until
    assert dispatched == []
    assert polling.run_due_polls(until) == 1
    # ... and the next good read baselines (no run, nothing fired).
    feed.error = None
    assert polling.poll(flow.pk) == "baseline"
    state.refresh_from_db()
    assert state.source_sha256 and state.baselined_at is not None
    assert not FlowRun.objects.filter(flow=flow).exists()


def test_a_local_limiter_keeps_the_phase_20_outcome(owner, workspace, feed, dispatched):
    """Friday's own per-minute/per-hour limiter (no `upstream`) is not the
    provider asking to wait: `read_refused`, a failure, no 60-minute wait."""
    flow = approved(owner, workspace)
    assert polling.poll(flow.pk) == "baseline"
    feed.error = registry.ReadToolError("rate_limited")
    now = timezone.now()
    assert polling.poll(flow.pk, now=now) == "read_refused"
    state = FlowPollState.objects.get(flow=flow)
    assert (state.last_outcome, state.failures) == ("read_refused", 1)
    Flow.objects.filter(pk=flow.pk).update(next_run_at=now - timedelta(seconds=1))
    assert polling.run_due_polls(now) == 1
    flow.refresh_from_db()
    assert flow.next_run_at == now + timedelta(minutes=5)


def test_a_local_limiter_on_a_first_poll_leaves_no_state(owner, workspace, feed):
    flow = approved(owner, workspace)
    feed.error = registry.ReadToolError("rate_limited")
    assert polling.poll(flow.pk) == "read_refused"
    assert not FlowPollState.objects.exists()


def test_the_claim_defers_a_fresh_rate_limit_once_until_the_backoff_ends(
    owner, workspace, feed, dispatched, settings
):
    settings.FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES = 60
    flow = approved(owner, workspace)
    polling.poll(flow.pk)
    feed.error = LIMITED()
    polled_at = timezone.now() - timedelta(minutes=10)
    assert polling.poll(flow.pk, now=polled_at) == "poll_rate_limited"
    until = polled_at + timedelta(minutes=60)
    now = timezone.now()
    Flow.objects.filter(pk=flow.pk).update(next_run_at=now - timedelta(seconds=1))
    assert polling.run_due_polls(now) == 0
    assert dispatched == []
    flow.refresh_from_db()
    assert flow.next_run_at == until
    # Not re-claimed on later ticks before `until`.
    for minutes in (1, 5, 49):
        assert polling.run_due_polls(now + timedelta(minutes=minutes)) == 0
    assert dispatched == []
    # At `until` the claim proceeds as usual (it never waits twice).
    assert polling.run_due_polls(until) == 1
    assert dispatched == [str(flow.pk)]
    flow.refresh_from_db()
    assert flow.next_run_at == until + timedelta(minutes=5)


def test_a_stale_rate_limit_polls_on_the_next_claim(owner, workspace, feed, dispatched):
    flow = approved(owner, workspace)
    polling.poll(flow.pk)
    feed.error = LIMITED()
    now = timezone.now()
    polling.poll(flow.pk, now=now - timedelta(hours=2))
    Flow.objects.filter(pk=flow.pk).update(next_run_at=now - timedelta(seconds=1))
    assert polling.run_due_polls(now) == 1
    flow.refresh_from_db()
    assert flow.next_run_at == now + timedelta(minutes=5)
    # ... and is not re-claimed every tick.
    assert polling.run_due_polls(now + timedelta(minutes=1)) == 0
    assert dispatched == [str(flow.pk)]


def test_the_failure_backoff_is_untouched_by_a_rate_limit(owner, workspace, feed, dispatched):
    flow = approved(owner, workspace)
    polling.poll(flow.pk)
    now = timezone.now()
    FlowPollState.objects.filter(flow=flow).update(
        failures=12, last_outcome="read_refused", last_polled_at=now
    )
    Flow.objects.filter(pk=flow.pk).update(next_run_at=now - timedelta(seconds=1))
    assert polling.run_due_polls(now) == 1
    flow.refresh_from_db()
    assert flow.next_run_at == now + polling.poll_interval({"every_minutes": 5}, 12)


def test_a_read_step_rate_limit_ends_read_refused_and_is_never_retried(
    owner, workspace, feed, fake_reads, settings
):
    settings.FLOWS_RETRY_MAX_DELAY_S = 0
    limited = fake_reads("fake_limited")
    limited.error = LIMITED()
    flow = approved(
        owner,
        workspace,
        {
            "id": "r",
            "kind": "read",
            "tool": "fake_limited",
            "args": {"x": "y"},
            "retry": {"attempts": 3, "backoff_seconds": 1},
        },
    )
    polling.poll(flow.pk)
    feed.result = registry.ReadResult(text="x", structured={"items": [{"id": "b"}, {"id": "a"}]})
    assert polling.poll(flow.pk) == "started"
    (run,) = FlowRun.objects.filter(flow=flow)
    assert (run.status, run.error_code) == ("failed", "read_refused")
    assert len(limited.calls) == 1


@pytest.mark.parametrize(
    ("read", "code"),
    [
        (registry.ReadResult(text="", structured=None), "poll_shape"),
        (registry.ReadResult(text="x" * 10, structured=None, truncated=True), "poll_truncated"),
        (registry.ReadResult(text="x", structured={"items": []}, truncated=True), "poll_truncated"),
    ],
)
def test_no_structure_is_a_shape_problem_unless_the_read_was_cut(read, code):
    assert polling.extract_items(read, ITEMS) == (None, code)
    assert polling.extract_items(None, ITEMS) == (None, "poll_shape")
