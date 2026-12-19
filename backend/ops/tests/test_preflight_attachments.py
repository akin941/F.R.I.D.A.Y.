"""Phase 22 D12 (branches 1 and 2): storage, beat, models, locality and
effects -- read-only, no model call."""

import pytest

from accounts.services import register_user
from ai_core.models import ModelProvider, ModelUsage
from approvals.models import ApprovalRequest
from assistant.models import Conversation, Message, MessageAttachment, PendingFollowUp
from attachments.models import Attachment
from ops import preflight
from ops.preflight import FAIL, PASS, WARN
from tasks.models import Task

pytestmark = pytest.mark.django_db


def rows():
    return {r.name: (r.status, r.detail) for r in preflight.check_attachments()}


def test_every_row_passes_on_an_empty_store(settings):
    settings.AI_FAKE_PROVIDER = True
    ModelProvider.objects.create(
        name="fake-local",
        provider_type="fake",
        model_id="fake-1",
        personal_data_allowed=True,
        supports_vision=True,
    )
    assert {name: status for name, (status, _) in rows().items()} == {
        "attachment_storage": PASS,
        "attachment_beat": PASS,
        "attachment_models": PASS,
        "attachment_locality": PASS,
        "attachment_effects": PASS,
    }
    assert ("attachments", preflight.check_attachments) in preflight.CHECKS


@pytest.mark.parametrize(("megabytes", "status"), [(12, PASS), (13, WARN), (16, WARN)])
def test_storage_warns_at_80_percent(settings, megabytes, status):
    settings.ATTACHMENT_STORAGE_MAX_MB = 16
    user = register_user(email="o@test.dev", password="Str0ngDevPass!42", name="O")
    Attachment.objects.create(
        workspace=user.owned_workspaces.first(),
        created_by=user,
        kind="image",
        data=b"x" * (megabytes * 1024 * 1024),
        size=1,
    )
    assert rows()["attachment_storage"][0] == status


@pytest.mark.parametrize("missing", [name for name, _ in preflight.ATTACHMENT_BEAT_TASKS])
def test_a_missing_retention_task_fails(monkeypatch, missing):
    schedules, registered = preflight.beat_schedules()
    worker = {k: v for k, v in schedules["worker"].items() if v["task"] != missing}
    monkeypatch.setattr(
        preflight, "beat_schedules", lambda: ({**schedules, "worker": worker}, registered)
    )
    status, detail = rows()["attachment_beat"]
    assert status == FAIL and missing in detail


def test_missing_local_models_warn():
    status, detail = rows()["attachment_models"]
    assert status == WARN and "pictures" in detail and "documents" in detail


@pytest.mark.parametrize(
    ("purpose", "local_only", "locality", "status"),
    [
        ("chat.vision", True, "cloud", FAIL),
        ("chat.document", True, "cloud", FAIL),
        ("chat.vision", False, "cloud", PASS),
        ("chat.vision", True, "local", PASS),
        ("chat.vision", True, None, PASS),  # refused before any row was tried
    ],
)
def test_a_local_only_call_on_a_cloud_row_fails(purpose, local_only, locality, status):
    context_report = {"attachments": {"local_only": local_only}}
    if locality:
        context_report["locality"] = locality
    ModelUsage.objects.create(purpose=purpose, context_report=context_report)
    assert rows()["attachment_locality"][0] == status


@pytest.fixture
def sent():
    """One attachment message and one ordinary one, both without effects."""
    user = register_user(email="o@test.dev", password="Str0ngDevPass!42", name="O")
    workspace = user.owned_workspaces.first()
    conversation = Conversation.objects.create(workspace=workspace, created_by=user)
    common = {"workspace": workspace, "conversation": conversation, "role": "user"}
    ordinary = Message.objects.create(
        content="b", intent="task_draft", intent_payload={"a": 1}, route="r", **common
    )
    message = Message.objects.create(content="a", intent="chat", **common)
    MessageAttachment.objects.create(
        workspace=workspace, message=message, kind="image", ordinal=1, sha256="0" * 64
    )
    return message, ordinary


def _task(message):
    Task.objects.create(workspace=message.workspace, title="t", source_message=message)


def _card(message):
    ApprovalRequest.objects.create(
        workspace=message.workspace,
        tool_name="x",
        payload={"source_message_id": str(message.pk)},
        requested_by=message.workspace.owner,
    )


def _followup(message):
    PendingFollowUp.objects.create(
        workspace=message.workspace,
        conversation=message.conversation,
        source_message=message,
        created_by=message.workspace.owner,
        channel="web",
        tool_name="x",
        handle_id=str(message.pk),
    )


def _followup_reply(message):
    Message.objects.create(
        workspace=message.workspace,
        conversation=message.conversation,
        role="assistant",
        content="c",
        followup_of=message,
    )


def _set(**fields):
    return lambda message: Message.objects.filter(pk=message.pk).update(**fields)


@pytest.mark.parametrize(
    ("plant", "name"),
    [
        (_set(intent="task_draft"), "intent"),
        (_set(intent_payload={"a": 1}), "intent payload"),
        (_set(route="home"), "route"),
        (_task, "task"),
        (_card, "approval card"),
        (_followup, "follow-up"),
        (_followup_reply, "follow-up"),
    ],
)
def test_an_attachment_message_that_started_something_fails(sent, plant, name):
    message, ordinary = sent
    if plant in (_task, _card, _followup, _followup_reply):
        plant(ordinary)
    assert rows()["attachment_effects"] == (PASS, "1 attachment message(s), none started anything")
    plant(message)
    status, detail = rows()["attachment_effects"]
    assert status == FAIL and detail.endswith(f": {name} (1)")
