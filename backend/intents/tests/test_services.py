"""Phase 18 D6: the standing-intent lifecycle -- the one create door
(kinds, closed conditions, subjects through the owning app's `validate`,
labels, TTL, the active cap), owner-over-the-web in the personal workspace
only, "cron cannot create cron", cancel = trash, restore, expiry and the
retention purge."""

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from audit.models import AuditLog
from core.channels import CHANNEL_CLI, CHANNEL_WEB
from core.unattended import UnattendedDenied, unattended_run
from intents import services
from intents.models import StandingIntent
from intents.tasks import expire
from intents.tests.conftest import create, make_task

pytestmark = pytest.mark.django_db


def test_create_any_and_a_subject(owner, workspace, task):
    anything = create(workspace, owner)
    assert anything.status == StandingIntent.Status.ACTIVE
    assert anything.subject == "" and anything.label == "Görev tamamlanınca"
    hours = (anything.expires_at - anything.created_at).total_seconds() / 3600
    assert round(hours) == 168
    one = create(workspace, owner, subject=str(task.pk), label="Rapor bitince", ttl_hours=2)
    assert one.subject == str(task.pk) and one.subject_label == "Raporu bitir"
    assert one.label == "Rapor bitince"
    audit = AuditLog.objects.filter(action="intent.created").first()
    assert audit is not None and "Rapor" not in str(audit.metadata)


def test_the_default_label_names_the_condition_never_the_subject(owner, workspace):
    intent = create(workspace, owner, event_kind="approvals.decided", condition="decision=rejected")
    assert intent.label == "Onay kararı verilince (reddedildi)"


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"event_kind": "tasks.deleted"}, "kind_invalid"),
        ({"event_kind": "skills.approved"}, "kind_invalid"),
        ({"event_kind": "tasks.completed", "condition": "status=failed"}, "condition_invalid"),
        ({"event_kind": "flows.run_finished", "condition": "status=paused"}, "condition_invalid"),
        ({"label": "<b>bold</b>"}, "label_invalid"),
        ({"label": "bak https://evil.example"}, "label_invalid"),
        ({"label": "x" * 121}, "label_invalid"),
        ({"ttl_hours": 0}, "ttl_invalid"),
        ({"ttl_hours": 721}, "ttl_invalid"),
        ({"ttl_hours": 2.5}, "ttl_invalid"),
        ({"ttl_hours": True}, "ttl_invalid"),
    ],
)
def test_closed_rules(owner, workspace, fields, reason):
    with pytest.raises(services.IntentInvalid) as caught:
        create(workspace, owner, **fields)
    assert caught.value.reason == reason
    assert not StandingIntent.all_objects.exists()


def test_a_forged_subject_is_subject_invalid(owner, workspace, member, member_workspace):
    other_task = make_task(member_workspace, member, "Başkasının görevi")
    gone = make_task(workspace, owner, "Silinecek")
    gone.deleted_at = timezone.now()
    gone.save(update_fields=["deleted_at"])
    for subject in (str(other_task.pk), str(gone.pk), str(uuid.uuid4()), "not-an-id"):
        with pytest.raises(services.IntentSubjectInvalid):
            create(workspace, owner, subject=subject)
    # A node id is not a task id either.
    with pytest.raises(services.IntentSubjectInvalid):
        create(workspace, owner, event_kind="nodes.came_online", subject=str(other_task.pk))
    assert not StandingIntent.all_objects.exists()


def test_only_the_owner_over_the_web_in_the_personal_workspace(owner, workspace, member, firm):
    with pytest.raises(services.IntentPermissionDenied):
        services.create_intent(
            workspace=workspace, actor=owner, channel=CHANNEL_CLI, event_kind="tasks.completed"
        )
    with pytest.raises(services.IntentPermissionDenied):
        services.create_intent(
            workspace=workspace, actor=member, channel=CHANNEL_WEB, event_kind="tasks.completed"
        )
    with pytest.raises(services.IntentPermissionDenied) as caught:
        create(firm, owner)
    assert caught.value.reason == "personal_only"
    assert not StandingIntent.all_objects.exists()


def test_cron_cannot_create_cron(owner, workspace):
    with pytest.raises(UnattendedDenied):
        with unattended_run("run-1", allowed_purposes=frozenset(), on_denied=lambda d: None):
            create(workspace, owner)
    intent = create(workspace, owner)
    with pytest.raises(UnattendedDenied):
        with unattended_run("run-2", allowed_purposes=frozenset(), on_denied=lambda d: None):
            intent.label = "değişti"
            intent.save()
    assert not StandingIntent.objects.filter(label="değişti").exists()


def test_the_active_cap(owner, workspace, settings):
    settings.INTENTS_MAX_ACTIVE = 2
    create(workspace, owner)
    second = create(workspace, owner)
    with pytest.raises(services.IntentLimit):
        create(workspace, owner)
    # A cancelled (trashed) one frees its slot.
    services.cancel_intent(intent=second, actor=owner, channel=CHANNEL_WEB)
    create(workspace, owner)
    assert StandingIntent.objects.filter(status="active").count() == 2


def test_update_label_and_ttl(owner, workspace):
    intent = create(workspace, owner)
    updated = services.update_intent(
        intent=intent, actor=owner, channel=CHANNEL_WEB, label="Yeni ad", ttl_hours=1
    )
    assert updated.label == "Yeni ad"
    assert updated.expires_at <= timezone.now() + timedelta(hours=1)
    with pytest.raises(services.IntentInvalid):
        services.update_intent(intent=intent, actor=owner, channel=CHANNEL_WEB, label="<x>")


def test_cancel_is_a_reversible_trash(owner, workspace):
    intent = create(workspace, owner)
    services.cancel_intent(intent=intent, actor=owner, channel=CHANNEL_WEB)
    row = StandingIntent.all_objects.get(pk=intent.pk)
    assert row.status == "cancelled" and row.deleted_at is not None
    assert not StandingIntent.objects.filter(pk=intent.pk).exists()
    with pytest.raises(services.IntentInvalidTransition):
        services.cancel_intent(intent=row, actor=owner, channel=CHANNEL_WEB)
    restored = services.restore_intent(intent=row, actor=owner, channel=CHANNEL_WEB)
    assert restored.status == "active" and restored.deleted_at is None
    with pytest.raises(services.IntentInvalidTransition):
        services.restore_intent(intent=restored, actor=owner, channel=CHANNEL_WEB)


def test_a_cancelled_intent_past_its_ttl_restores_as_expired(owner, workspace):
    intent = create(workspace, owner)
    services.cancel_intent(intent=intent, actor=owner, channel=CHANNEL_WEB)
    StandingIntent.all_objects.filter(pk=intent.pk).update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    row = StandingIntent.all_objects.get(pk=intent.pk)
    assert services.restore_intent(intent=row, actor=owner, channel=CHANNEL_WEB).status == "expired"


def test_the_beat_expires_without_a_notice_and_purges_old_trash(owner, workspace, settings):
    from proactive.models import ProactiveNotice

    stale = create(workspace, owner)
    fresh = create(workspace, owner)
    StandingIntent.objects.filter(pk=stale.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    old_trash = create(workspace, owner)
    services.cancel_intent(intent=old_trash, actor=owner, channel=CHANNEL_WEB)
    StandingIntent.all_objects.filter(pk=old_trash.pk).update(
        deleted_at=timezone.now() - timedelta(days=settings.TRASH_RETENTION_DAYS + 1)
    )
    new_trash = create(workspace, owner)
    services.cancel_intent(intent=new_trash, actor=owner, channel=CHANNEL_WEB)
    assert expire() == {"expired": 1, "purged": 1}
    assert StandingIntent.objects.get(pk=stale.pk).status == "expired"
    assert StandingIntent.objects.get(pk=fresh.pk).status == "active"
    assert not StandingIntent.all_objects.filter(pk=old_trash.pk).exists()
    assert StandingIntent.all_objects.filter(pk=new_trash.pk).exists()
    assert AuditLog.objects.filter(action="intent.purged").count() == 1
    assert not ProactiveNotice.objects.exists()


def test_the_model_refuses_to_purge_inside_a_run(owner, workspace):
    intent = create(workspace, owner)
    services.cancel_intent(intent=intent, actor=owner, channel=CHANNEL_WEB)
    row = StandingIntent.all_objects.get(pk=intent.pk)
    with pytest.raises(UnattendedDenied):
        with unattended_run("run-3", allowed_purposes=frozenset(), on_denied=lambda d: None):
            services.purge_trashed_intent(row, reason="retention")
    assert StandingIntent.all_objects.filter(pk=intent.pk).exists()
