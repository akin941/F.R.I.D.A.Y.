"""Phase 18 D3: the experience collector. An idle, owner-made, not private
web conversation with >= 2 tool/read/delegate turns becomes one bounded
`ExperienceSource`: the owner's own words (scrubbed), Friday-made steps,
the skills used -- never an assistant reply, tool output or a delegate's
summary. Private, personal-data, other-channel, voice-only, company and
busy conversations are never recorded; marking a conversation private
forgets its source."""

import uuid
from datetime import timedelta

import pytest
from django.db.models import F
from django.utils import timezone

from accounts.services import register_user
from ai_core.models import ModelUsage
from assistant import experience
from assistant.models import Conversation, Message, PendingFollowUp
from assistant.services import mark_conversation_private
from assistant.tasks import collect_experience
from skills.models import ExperienceSource
from skills.tests.helpers import PASSWORD, make_firm, make_owner, personal_of

pytestmark = pytest.mark.django_db

REPLY_SECRET = "ASSISTANT-REPLY-TEXT"
READ_SECRET = "CONNECTOR-OUTPUT-TEXT"
SUMMARY_SECRET = "DELEGATE-SUMMARY-TEXT"
SHA = "a" * 64


@pytest.fixture
def owner():
    return make_owner()


@pytest.fixture
def workspace(owner):
    return personal_of(owner)


def _conversation(workspace, owner, **fields):
    return Conversation.objects.create(workspace=workspace, created_by=owner, **fields)


def _user(conversation, owner, content, *, intent="", tool=None, **fields):
    payload = {"intent": intent, "tool_name": tool} if intent else {}
    return Message.objects.create(
        workspace=conversation.workspace,
        conversation=conversation,
        role=Message.Role.USER,
        content=content,
        created_by=owner,
        intent=intent,
        intent_payload=payload,
        **fields,
    )


def _reply(conversation, *, reads=(), skills=(), match="selected"):
    usage = ModelUsage.objects.create(
        purpose="chat",
        workspace=conversation.workspace,
        context_report={
            "skills": [{"name": n, "version": 1, "sha256": SHA} for n in skills],
            "skills_match": {"outcome": match, "called": True},
            "connector_reads": list(reads),
        },
    )
    return Message.objects.create(
        workspace=conversation.workspace,
        conversation=conversation,
        role=Message.Role.ASSISTANT,
        content=f"{REPLY_SECRET} {READ_SECRET}",
        model_usage=usage,
        connector_reads=list(reads),
    )


READ = {
    "tool": "calendar_events",
    "source": "google",
    "data_class": "personal",
    "size": 120,
    "truncated": False,
}


def _age(conversation, minutes=45):
    """Move the conversation's messages back in time, keeping their order:
    the newest ends `minutes` ago."""
    rows = Message.objects.filter(conversation=conversation)
    newest = rows.order_by("-created_at").values_list("created_at", flat=True).first()
    shift = (timezone.now() - timedelta(minutes=minutes)) - newest
    rows.update(created_at=F("created_at") + shift)


def multi_step(workspace, owner, *, texts=None, age=45, **fields):
    conversation = _conversation(workspace, owner, **fields)
    texts = texts or ("Takvimimi oku.", "Görevlerimi listele.")
    _user(conversation, owner, texts[0], intent="connector_read", tool="calendar_events")
    _reply(conversation, reads=[READ], skills=["haftalik-rapor"])
    _user(conversation, owner, texts[1], intent="tool_request", tool="task_list")
    _reply(conversation)
    if age:
        _age(conversation, age)
    return conversation


def test_a_finished_multi_step_conversation_is_recorded_bounded(owner, workspace):
    conversation = multi_step(workspace, owner)
    source_message = _user(conversation, owner, "Bir de araştır.")
    PendingFollowUp.objects.create(
        workspace=workspace,
        conversation=conversation,
        source_message=source_message,
        created_by=owner,
        channel="web",
        tool_name="agent_delegate",
        tool_label="Araştırma",
        data_class="firm",
        handle_id=str(uuid.uuid4()),
        status=PendingFollowUp.Status.DONE,
    )
    followup = _reply(conversation)
    followup.content = SUMMARY_SECRET
    followup.save(update_fields=["content"])
    _age(conversation)

    assert collect_experience() == {"looked": 1, "recorded": 1, "skipped": 0, "failed": 0}
    source = ExperienceSource.objects.get()
    assert source.workspace_id == workspace.pk
    assert source.conversation_ref == conversation.pk
    assert source.owner_text == "Takvimimi oku.\n\nGörevlerimi listele.\n\nBir de araştır."
    assert source.turn_count == 3
    assert source.steps == [
        {"turn": 0, "intent": "connector_read", "tool": "calendar_events"},
        {
            "turn": 0,
            "intent": "connector_read",
            "tool": "calendar_events",
            "source": "google",
            "truncated": False,
        },
        {"turn": 1, "intent": "tool_request", "tool": "task_list"},
        {"turn": 2, "delegate": True, "delegate_status": "done"},
    ]
    assert source.skills_used == [
        {"name": "haftalik-rapor", "version": 1, "sha256": SHA, "match": "selected"}
    ]
    stored = repr(ExperienceSource.objects.values("owner_text", "steps", "skills_used").get())
    for secret in (REPLY_SECRET, READ_SECRET, SUMMARY_SECRET):
        assert secret not in stored
    conversation.refresh_from_db()
    assert conversation.experience_recorded_at is not None
    # Recorded once: the next pass does not look at it again.
    assert collect_experience()["looked"] == 0


def test_owner_text_is_scrubbed(owner, workspace):
    multi_step(workspace, owner, texts=("Raporu ali.veli@example.com adresine yaz.", "Görevler."))
    experience.collect()
    assert "ali.veli@example.com" not in ExperienceSource.objects.get().owner_text


def test_a_busy_conversation_waits(owner, workspace):
    multi_step(workspace, owner, age=5)
    assert experience.collect()["looked"] == 0
    assert not ExperienceSource.objects.exists()


def test_one_tool_turn_is_not_enough_until_a_second_comes(owner, workspace):
    conversation = _conversation(workspace, owner)
    _user(conversation, owner, "Takvimimi oku.", intent="connector_read", tool="calendar_events")
    _reply(conversation, reads=[READ])
    _user(conversation, owner, "Teşekkürler.", intent="chat")
    _reply(conversation)
    _age(conversation)
    assert experience.collect() == {"looked": 1, "recorded": 0, "skipped": 1, "failed": 0}
    assert experience.collect()["looked"] == 0
    # The conversation goes on later with a second tool turn.
    _user(conversation, owner, "Görevlerimi listele.", intent="tool_request", tool="task_list")
    _reply(conversation)
    _age(conversation, 40)
    Conversation.objects.filter(pk=conversation.pk).update(
        experience_recorded_at=timezone.now() - timedelta(minutes=50)
    )
    assert experience.collect()["recorded"] == 1


@pytest.mark.parametrize(
    "fields",
    [{"private": True}, {"personal_data": True, "private": True}, {"opened_via": "node_voice"}],
)
def test_private_and_other_channel_conversations_are_never_recorded(owner, workspace, fields):
    multi_step(workspace, owner, **fields)
    experience.collect()
    assert not ExperienceSource.objects.exists()


def test_a_voice_only_conversation_is_not_recorded(owner, workspace):
    conversation = multi_step(workspace, owner)
    Message.objects.filter(conversation=conversation, role=Message.Role.USER).update(
        input_mode=Message.InputMode.VOICE
    )
    experience.collect()
    assert not ExperienceSource.objects.exists()


def test_another_users_messages_never_count(owner, workspace):
    stranger = register_user(email="s@test.dev", password=PASSWORD, name="S")
    conversation = multi_step(workspace, owner)
    _user(conversation, stranger, "YABANCI METNİ", intent="tool_request", tool="task_list")
    _age(conversation)
    experience.collect()
    assert "YABANCI" not in ExperienceSource.objects.get().owner_text


def test_a_company_workspace_is_never_recorded(owner):
    member = register_user(email="m@test.dev", password=PASSWORD, name="M")
    firm = make_firm(owner, member)
    multi_step(firm, owner)
    experience.collect()
    assert not ExperienceSource.objects.exists()


def test_a_conversation_not_made_by_the_owner_is_skipped(owner, workspace):
    member = register_user(email="m@test.dev", password=PASSWORD, name="M")
    conversation = multi_step(workspace, owner)
    Conversation.objects.filter(pk=conversation.pk).update(created_by=member)
    experience.collect()
    assert not ExperienceSource.objects.exists()


def test_marking_private_forgets_the_source(owner, workspace):
    conversation = multi_step(workspace, owner)
    experience.collect()
    assert ExperienceSource.objects.count() == 1
    mark_conversation_private(conversation=conversation, actor=owner)
    assert not ExperienceSource.objects.exists()


def test_a_conversation_that_turned_private_mid_pass_keeps_nothing(owner, workspace, monkeypatch):
    conversation = multi_step(workspace, owner)
    real = experience.build_record

    def privatize_then_build(conv, *, owner):
        record = real(conv, owner=owner)
        Conversation.objects.filter(pk=conv.pk).update(private=True)
        return record

    monkeypatch.setattr(experience, "build_record", privatize_then_build)
    experience.collect()
    assert not ExperienceSource.objects.exists()
    conversation.refresh_from_db()
    assert conversation.experience_recorded_at is None


def test_conversations_past_retention_are_not_recorded(owner, workspace, settings):
    multi_step(workspace, owner, age=(settings.SKILLS_EXPERIENCE_RETENTION_DAYS + 1) * 24 * 60)
    assert experience.collect()["looked"] == 0
