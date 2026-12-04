"""Phase 14 branch 3 (ADR-019 decisions 5, 10): schedule and webhook
triggers, the beat, webhook signing/refusals, secrets, retention."""

import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditLog
from core.channels import CHANNEL_WEB
from flows import schedule, services
from flows.models import Flow, FlowRun

pytestmark = pytest.mark.django_db

# Tuesday 2026-11-24 10:00 Europe/Istanbul (07:00 UTC).
TUESDAY_10 = datetime(2026, 11, 24, 7, 0, tzinfo=UTC)


@pytest.fixture
def credential_key(settings):
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    return settings.FRIDAY_CREDENTIAL_KEY


def approved(owner, workspace, trigger, *steps):
    steps = steps or ({"id": "n", "kind": "notify", "text": "{{ input.title | default:tick }}"},)
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="T",
        definition={"schema": 1, "trigger": trigger, "steps": list(steps)},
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
    flow.refresh_from_db()
    return flow


# --- schedule math ---


def test_every_minutes():
    trigger = {"kind": "schedule", "every_minutes": 15}
    assert schedule.next_occurrence(trigger, TUESDAY_10) == TUESDAY_10 + timedelta(minutes=15)


def test_at_and_weekdays_in_local_time():
    daily = {"kind": "schedule", "at": "09:00"}
    nxt = schedule.next_occurrence(daily, TUESDAY_10)
    assert timezone.localtime(nxt).strftime("%a %H:%M") == "Wed 09:00"
    later_today = {"kind": "schedule", "at": "18:30"}
    assert (
        timezone.localtime(schedule.next_occurrence(later_today, TUESDAY_10)).strftime("%a %H:%M")
        == "Tue 18:30"
    )
    mondays = {"kind": "schedule", "at": "08:00", "weekdays": [0]}
    assert (
        timezone.localtime(schedule.next_occurrence(mondays, TUESDAY_10)).strftime("%a %d %H:%M")
        == "Mon 30 08:00"
    )


@pytest.mark.parametrize(
    ("trigger", "code"),
    [
        ({"kind": "schedule", "every_minutes": 1}, "out_of_range"),
        ({"kind": "schedule", "every_minutes": True}, "out_of_range"),
        ({"kind": "schedule", "at": "25:00"}, "bad_time"),
        ({"kind": "schedule", "at": "9:00"}, "bad_time"),
        ({"kind": "schedule", "at": "09:00", "weekdays": [7]}, "bad_weekdays"),
        ({"kind": "schedule", "at": "09:00", "weekdays": []}, "bad_weekdays"),
        ({"kind": "schedule", "cron": "* * * * *"}, "unknown_keys"),
        ({"kind": "webhook", "secret": "x"}, "unknown_keys"),
        ({"kind": "email"}, "unknown_trigger"),
    ],
)
def test_bad_triggers(owner, workspace, trigger, code):
    with pytest.raises(services.FlowsError) as exc:
        services.create_flow(
            actor=owner,
            workspace=workspace,
            channel=CHANNEL_WEB,
            name="B",
            definition={
                "schema": 1,
                "trigger": trigger,
                "steps": [{"id": "n", "kind": "notify", "text": "x"}],
            },
        )
    assert code in {c for _, c in exc.value.problems}


# --- the beat ---


def test_approval_sets_the_next_run_and_the_beat_starts_it_once(owner, workspace):
    flow = approved(owner, workspace, {"kind": "schedule", "every_minutes": 30})
    assert flow.next_run_at is not None
    assert services.run_due_schedules(now=flow.next_run_at - timedelta(seconds=1)) == 0
    due = flow.next_run_at
    assert services.run_due_schedules(now=due) == 1
    run = FlowRun.objects.get(flow=flow)
    assert (run.trigger_kind, run.status, run.messages) == ("schedule", "succeeded", ["tick"])
    flow.refresh_from_db()
    assert flow.next_run_at == due + timedelta(minutes=30)
    assert services.run_due_schedules(now=due) == 0


def test_missed_runs_are_not_caught_up(owner, workspace):
    flow = approved(owner, workspace, {"kind": "schedule", "every_minutes": 30})
    much_later = flow.next_run_at + timedelta(days=2)
    assert services.run_due_schedules(now=much_later) == 0
    flow.refresh_from_db()
    assert flow.next_run_at == much_later + timedelta(minutes=30)
    assert not FlowRun.objects.filter(flow=flow).exists()
    assert services.run_due_schedules(now=flow.next_run_at) == 1


def test_re_enabling_starts_from_the_next_occurrence(owner, workspace):
    flow = approved(owner, workspace, {"kind": "schedule", "every_minutes": 30})
    services.update_flow(flow, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    Flow.objects.filter(pk=flow.pk).update(next_run_at=timezone.now() - timedelta(hours=5))
    flow.refresh_from_db()
    services.update_flow(flow, actor=owner, channel=CHANNEL_WEB, fields={"enabled": True})
    flow.refresh_from_db()
    assert flow.next_run_at > timezone.now()
    assert services.run_due_schedules() == 0


def test_retiring_the_approved_version_clears_the_schedule(owner, workspace):
    flow = approved(owner, workspace, {"kind": "schedule", "every_minutes": 30})
    services.retire_version(flow.versions.get(), actor=owner, channel=CHANNEL_WEB)
    flow.refresh_from_db()
    assert flow.next_run_at is None


def test_a_waiting_run_is_never_pruned(owner, workspace):
    flow = approved(owner, workspace, {"kind": "manual"})
    run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    FlowRun.objects.filter(pk=run.pk).update(
        status=FlowRun.Status.WAITING, created_at=timezone.now() - timedelta(days=90)
    )
    assert services.prune_runs() == 0


def test_disabled_retired_and_manual_flows_never_start(owner, workspace):
    disabled = approved(owner, workspace, {"kind": "schedule", "every_minutes": 30})
    services.update_flow(disabled, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    retired = approved(owner, workspace, {"kind": "schedule", "every_minutes": 30})
    services.retire_version(retired.versions.get(), actor=owner, channel=CHANNEL_WEB)
    manual = approved(owner, workspace, {"kind": "manual"})
    assert manual.next_run_at is None
    assert services.run_due_schedules(now=timezone.now() + timedelta(days=1)) == 0
    assert not FlowRun.objects.exists()


# --- webhooks ---


def post_hook(flow, secret, body, *, timestamp=None, signature=None):
    raw = json.dumps(body).encode()
    ts = str(int(time.time()) if timestamp is None else timestamp)
    sig = signature if signature is not None else schedule.sign(secret, ts, raw)
    return APIClient().post(
        f"/api/v1/flows/hooks/{flow.pk}",
        data=raw,
        content_type="application/json",
        HTTP_X_FRIDAY_TIMESTAMP=ts,
        HTTP_X_FRIDAY_SIGNATURE=sig,
    )


@pytest.fixture
def hooked(owner, workspace, web_client, credential_key):
    flow = approved(owner, workspace, {"kind": "webhook"})
    response = web_client(owner).post(f"/api/v1/flows/{flow.pk}/webhook-secret")
    assert response.status_code == 201, response.content
    flow.refresh_from_db()
    return flow, response.json()["secret"]


def test_a_signed_webhook_starts_an_unattended_run(hooked):
    flow, secret = hooked
    response = post_hook(flow, secret, {"title": "Yeni PR"})
    assert response.status_code == 202, response.content
    run = FlowRun.objects.get(pk=response.json()["run"])
    assert (run.trigger_kind, run.status, run.messages) == ("webhook", "succeeded", ["Yeni PR"])
    assert run.input == {"title": "Yeni PR"}


def test_the_secret_is_stored_encrypted_and_never_returned(hooked, web_client, owner):
    flow, secret = hooked
    assert secret not in flow.webhook_secret
    detail = web_client(owner).get(f"/api/v1/flows/{flow.pk}").json()
    assert secret not in json.dumps(detail)
    assert flow.webhook_secret not in json.dumps(detail)
    assert detail["webhook_configured"] is True
    assert detail["webhook_secret_set_at"]
    assert detail["approved_version"]["trigger"] == {"kind": "webhook"}
    assert AuditLog.objects.filter(action="flow.webhook_secret_rotated").exists()


@pytest.mark.parametrize(
    "variant", ["bad_signature", "old_timestamp", "future_timestamp", "no_timestamp"]
)
def test_unsigned_or_stale_calls_are_401_and_start_nothing(hooked, variant):
    flow, secret = hooked
    now = int(time.time())
    kwargs = {
        "bad_signature": {"signature": "0" * 64},
        "old_timestamp": {"timestamp": now - 3600},
        "future_timestamp": {"timestamp": now + 3600},
        "no_timestamp": {"timestamp": "", "signature": "x"},
    }[variant]
    assert post_hook(flow, secret, {"a": 1}, **kwargs).status_code == 401
    assert not FlowRun.objects.exists()


def test_a_replayed_call_is_refused(hooked):
    flow, secret = hooked
    ts = int(time.time())
    assert post_hook(flow, secret, {"a": 1}, timestamp=ts).status_code == 202
    assert post_hook(flow, secret, {"a": 1}, timestamp=ts).status_code == 401
    assert FlowRun.objects.count() == 1


def test_unknown_flows_and_flows_without_a_secret_look_like_a_bad_signature(
    owner, workspace, credential_key
):
    import uuid

    flow = approved(owner, workspace, {"kind": "webhook"})
    assert post_hook(flow, "anything", {}).status_code == 401
    Flow.objects.filter(pk=flow.pk).update(webhook_secret="garbage")
    assert post_hook(flow, "anything", {}).status_code == 401
    flow.pk = uuid.uuid4()
    assert post_hook(flow, "anything", {}).status_code == 401


def test_a_changed_credential_key_makes_the_secret_unreadable(hooked, settings):
    flow, secret = hooked
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    assert post_hook(flow, secret, {"a": 1}).status_code == 401
    assert not FlowRun.objects.exists()


def test_malformed_headers_are_refused_not_500(hooked):
    flow, secret = hooked
    raw = b"{}"
    client = APIClient()
    url = f"/api/v1/flows/hooks/{flow.pk}"
    ts = str(int(time.time()))
    bad_sig = client.post(
        url,
        data=raw,
        content_type="application/json",
        HTTP_X_FRIDAY_TIMESTAMP=ts,
        HTTP_X_FRIDAY_SIGNATURE="\u00e9" * 64,
    )
    assert bad_sig.status_code == 401
    bad_length = client.post(
        url,
        data=raw,
        content_type="application/json",
        HTTP_X_FRIDAY_TIMESTAMP=ts,
        CONTENT_LENGTH="abc",
    )
    assert bad_length.status_code in (400, 401)


def test_a_secret_for_a_non_webhook_flow_starts_nothing(
    owner, workspace, web_client, credential_key
):
    flow = approved(owner, workspace, {"kind": "schedule", "every_minutes": 30})
    secret = web_client(owner).post(f"/api/v1/flows/{flow.pk}/webhook-secret").json()["secret"]
    assert post_hook(flow, secret, {}).status_code == 404  # signed, but not a webhook flow
    assert not FlowRun.objects.exists()


def test_body_limits_and_shape(hooked, settings):
    flow, secret = hooked
    assert post_hook(flow, secret, [1, 2]).status_code == 400
    settings.FLOWS_WEBHOOK_MAX_BYTES = 10
    assert post_hook(flow, secret, {"x": "y" * 100}).status_code == 413


def test_the_per_minute_rate(hooked, settings):
    flow, secret = hooked
    settings.FLOWS_WEBHOOK_PER_MINUTE = 2
    codes = [post_hook(flow, secret, {"i": i}).status_code for i in range(3)]
    assert codes == [202, 202, 429]


def test_without_a_credential_key_no_secret_can_be_made(owner, workspace, web_client, settings):
    settings.FRIDAY_CREDENTIAL_KEY = ""
    flow = approved(owner, workspace, {"kind": "webhook"})
    response = web_client(owner).post(f"/api/v1/flows/{flow.pk}/webhook-secret")
    assert response.status_code == 400


def test_secret_endpoints_are_owner_web_only(owner, workspace, member, web_client, credential_key):
    flow = approved(owner, workspace, {"kind": "webhook"})
    url = f"/api/v1/flows/{flow.pk}/webhook-secret"
    assert web_client(member).post(url).status_code == 403
    assert APIClient().post(url).status_code == 401
    client = web_client(owner)
    assert client.post(url).status_code == 201
    assert client.delete(url).status_code == 204
    flow.refresh_from_db()
    assert flow.webhook_secret == ""


def test_prune_drops_old_finished_runs_only(owner, workspace, settings):
    settings.FLOWS_RUN_RETENTION_DAYS = 30
    flow = approved(owner, workspace, {"kind": "manual"})
    old = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    fresh = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    FlowRun.objects.filter(pk=old.pk).update(finished_at=timezone.now() - timedelta(days=31))
    assert services.prune_runs() == 1
    assert list(FlowRun.objects.values_list("pk", flat=True)) == [fresh.pk]
